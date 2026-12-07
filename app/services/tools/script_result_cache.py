# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 10:46:40
# @Author  : yangyuexiong
# @File    : script_result_cache.py

"""按实际用户、固定版本与凭据隔离的短期加密工具结果缓存。"""

import asyncio
import base64
import hmac
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.enums import McpAuthType, McpTransport, ScriptResultCacheOutcome, ToolEffect, ToolKind, Visibility
from app.db.redis_client import get_redis_pool
from app.models.identity.admin import Admin
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.skills.skill import RunSkill
from app.models.tools.tool import AgentTool, UserTool, UserToolVersion
from app.services.tools.tool_observability import record_cache_outcome

CACHE_IO_TIMEOUT_SECONDS = 0.075
CACHE_MAX_BYTES = 8192


@dataclass(frozen=True)
class ScriptResultCache:
    """保存本次操作的缓存键、密钥和有效期。"""

    key: str
    cipher: AESGCM
    ttl_seconds: int
    max_bytes: int

    async def read(self) -> tuple[ScriptResultCacheOutcome, str | None]:
        """获取并认证缓存结果，故障时由调用方回退到执行。"""
        try:
            async with asyncio.timeout(CACHE_IO_TIMEOUT_SECONDS):
                redis = await get_redis_pool()
                token = await redis.get(self.key)
            if token is None:
                return ScriptResultCacheOutcome.MISS, None
            if len(token) > 4 * ((self.max_bytes + 30) // 3):
                return ScriptResultCacheOutcome.UNAVAILABLE, None
            encrypted = base64.b64decode(token, validate=True)
            data = self.cipher.decrypt(encrypted[:12], encrypted[12:], self.key.encode())
            if len(data) <= self.max_bytes:
                return ScriptResultCacheOutcome.HIT, data.decode()
        except (RedisError, TimeoutError, RuntimeError, ValueError, InvalidTag):
            pass
        return ScriptResultCacheOutcome.UNAVAILABLE, None

    async def fill(self, result: str) -> bool | None:
        """仅为小结果填充空键，首个写入者确定到期时间。"""
        try:
            data = result.encode()
            if len(data) > self.max_bytes:
                return None
            nonce = os.urandom(12)
            encrypted = self.cipher.encrypt(nonce, data, self.key.encode())
            async with asyncio.timeout(CACHE_IO_TIMEOUT_SECONDS):
                redis = await get_redis_pool()
                await redis.set(self.key, base64.b64encode(nonce + encrypted), ex=self.ttl_seconds, nx=True)
        except (RedisError, TimeoutError, RuntimeError, ValueError):
            record_cache_outcome(ScriptResultCacheOutcome.UNAVAILABLE)
            return False
        return True


async def script_result_cache(db: AsyncSession, run: AgentRun, tool: UserTool, version: UserToolVersion, arguments: dict) -> ScriptResultCache | None:
    """在正式执行授权之后固定脚本所属版本及沙箱身份。"""
    if tool.kind != ToolKind.SCRIPT or version.cache_ttl_seconds is None:
        return None
    if tool.skill_id is None:
        if tool.visibility != Visibility.PRIVATE or tool.owner_id != run.owner_id or run.agent_id is None:
            return None
        binding_id = await db.scalar(
            select(AgentTool.id).join(AgentConfig, AgentConfig.id == AgentTool.agent_id).where(
                AgentTool.agent_id == run.agent_id,
                AgentConfig.owner_id == run.owner_id,
                AgentTool.tool_id == tool.id,
                AgentTool.tool_version == version.version,
                AgentTool.status == 1,
                AgentTool.is_deleted == 0,
            ),
        )
        if binding_id is None:
            return None
        skill_scope = None
    else:
        skill_version = await db.scalar(
            select(RunSkill.skill_version).where(
                RunSkill.run_id == run.id,
                RunSkill.skill_id == tool.skill_id,
                RunSkill.body_only.is_(False),
            ),
        )
        if skill_version is None:
            return None
        skill_scope = [tool.skill_id, skill_version, version.content_hash]
    return await _result_cache(db, run, tool, version, arguments, [skill_scope, version.environment_image, version.environment_key])


async def mcp_result_cache(
    db: AsyncSession,
    run: AgentRun,
    tool: UserTool,
    version: UserToolVersion,
    arguments: dict,
    credentials: str | None,
) -> ScriptResultCache | None:
    """按连接版本及用于实际调用的有效凭据隔离只读结果。"""
    config = version.mcp_config or {}
    if (
        tool.kind != ToolKind.MCP
        or version.cache_ttl_seconds is None
        or version.mcp_connection_id is None
        or version.mcp_connection_version is None
        or config.get("transport") != McpTransport.STREAMABLE_HTTP
        or config.get("stateful", True)
    ):
        return None
    credential_owner = run.owner_id if config.get("auth_type") == McpAuthType.OAUTH else tool.owner_id
    return await _result_cache(
        db,
        run,
        tool,
        version,
        arguments,
        [version.mcp_connection_id, version.mcp_connection_version, credential_owner, credentials],
    )


async def _result_cache(
    db: AsyncSession,
    run: AgentRun,
    tool: UserTool,
    version: UserToolVersion,
    arguments: dict,
    execution_scope: list,
) -> ScriptResultCache | None:
    """构造有界且不可直接解读的 Redis 键，用户与 Agent 共同隔离。"""
    config = get_config()
    ttl = version.cache_ttl_seconds
    if (
        not config.REDIS_ENABLED
        or ttl is None
        or tool.current_version != version.version
        or run.agent_id is None
        or version.effect != ToolEffect.READ
    ):
        return None
    try:
        secret = bytes.fromhex(config.TOOL_RESULT_CACHE_KEY.get_secret_value())
        if len(secret) != 32:
            return None
        parameters = json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        return None
    if len(parameters) > 64 * 1024:
        return None
    scope = (
        await db.execute(
            select(AgentConfig.version, Admin.update_time)
            .join(Admin, Admin.id == run.owner_id)
            .where(
                AgentConfig.id == run.agent_id,
                AgentConfig.enabled.is_(True),
                AgentConfig.status == 1,
                AgentConfig.is_deleted == 0,
                Admin.status == 1,
                Admin.is_deleted == 0,
            )
        )
    ).one_or_none()
    if scope is None:
        return None
    scope_bytes = json.dumps(
        [
            run.owner_id,
            scope.update_time.isoformat(),
            run.agent_id,
            scope.version,
            tool.id,
            tool.kind,
            version.version,
            version.content_hash,
            execution_scope,
            ttl,
        ],
    ).encode()
    key = "yp:script-result:v1:" + hmac.digest(secret, scope_bytes + parameters, "sha256").hex()
    cipher = AESGCM(hmac.digest(secret, b"yp:script-result:v1:encryption", "sha256"))
    preview_bytes = config.SCRIPT_RESULT_PREVIEW_BYTES if tool.kind == ToolKind.SCRIPT else config.MCP_RESULT_PREVIEW_BYTES
    return ScriptResultCache(key, cipher, ttl, min(CACHE_MAX_BYTES, preview_bytes))
