# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 10:46:40
# @Author  : yangyuexiong
# @File    : script_result_cache.py

"""指定私有只读脚本的短期加密结果缓存。"""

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
from app.core.enums import ScriptResultCacheOutcome, ToolEffect, ToolKind, Visibility
from app.db.redis_client import get_redis_pool
from app.models.admin import Admin
from app.models.agent_config import AgentConfig
from app.models.agent_run import AgentRun
from app.models.tool import AgentTool, UserTool, UserToolVersion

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
            return False
        return True


async def script_result_cache(db: AsyncSession, run: AgentRun, tool: UserTool, version: UserToolVersion, arguments: dict) -> ScriptResultCache | None:
    """在正式执行授权之后，按当前用户、Agent 绑定及脚本版本构造缓存键。"""
    config = get_config()
    if (
        not config.REDIS_ENABLED
        or not config.TOOL_RESULT_CACHE_TARGET
        or config.TOOL_RESULT_CACHE_TARGET != f"{tool.id}:{version.version}"
        or tool.current_version != version.version
        or tool.kind != ToolKind.SCRIPT
        or tool.skill_id is not None
        or tool.visibility != Visibility.PRIVATE
        or tool.owner_id != run.owner_id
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
            .join(Admin, Admin.id == AgentConfig.owner_id)
            .join(AgentTool, AgentTool.agent_id == AgentConfig.id)
            .where(
                AgentConfig.id == run.agent_id,
                AgentConfig.owner_id == run.owner_id,
                AgentConfig.enabled.is_(True),
                AgentConfig.status == 1,
                AgentConfig.is_deleted == 0,
                Admin.status == 1,
                Admin.is_deleted == 0,
                AgentTool.tool_id == tool.id,
                AgentTool.tool_version == version.version,
                AgentTool.status == 1,
                AgentTool.is_deleted == 0,
            )
        )
    ).one_or_none()
    if scope is None:
        return None
    ttl = config.TOOL_RESULT_CACHE_TTL_SECONDS
    scope_bytes = json.dumps(
        [
            run.owner_id,
            scope.update_time.isoformat(),
            run.agent_id,
            scope.version,
            tool.id,
            version.version,
            version.content_hash,
            version.environment_image,
            version.environment_key,
            ttl,
        ]
    ).encode()
    key = "yp:script-result:v1:" + hmac.digest(secret, scope_bytes + parameters, "sha256").hex()
    cipher = AESGCM(hmac.digest(secret, b"yp:script-result:v1:encryption", "sha256"))
    return ScriptResultCache(key, cipher, ttl, min(CACHE_MAX_BYTES, config.SCRIPT_RESULT_PREVIEW_BYTES))
