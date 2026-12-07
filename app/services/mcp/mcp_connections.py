# -*- coding: utf-8 -*-
# @Time    : 2026-11-19 09:12:01
# @Author  : yangyuexiong
# @File    : mcp_connections.py

"""连接配置发布、凭据保护和执行前授权，多个 Tool 复用同一策略。"""

import re
from urllib.parse import urlsplit
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.runs.run_manager import request_cancel
from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import McpAuthType, McpTransport, RunState, UserRole, Visibility
from app.models.identity.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.mcp.mcp_connection import McpConnection
from app.models.tools.tool import RunTool, UserToolVersion
from app.services.mcp.mcp_access import connection_valid
from app.services.mcp.outbound_http import resolve_http_addresses, resolve_http_endpoint
from app.services.models.provider_credentials import decrypt_credentials, encrypt_credentials
from app.services.mcp.mcp_auth import auth_config, http_credentials, mcp_approved_ips


def stdio_profiles() -> dict[str, dict]:
    """检查管理员提供的固定镜像和命令，不允许用户指定镜像或宿主机程序。"""
    profiles = get_config().MCP_STDIO_PROFILES
    for name, profile in profiles.items():
        image = profile.get("image", "")
        command = profile.get("command")
        args = profile.get("args", [])
        keys = profile.get("env_keys", [])
        if not isinstance(image, str) or not re.fullmatch(r"(?:sha256:|[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:)[0-9a-f]{64}", image):
            raise ValueError(f"stdio 配置 {name} 必须固定镜像 ID 或摘要")
        if (
            not isinstance(command, list)
            or not command
            or len(command) > 32
            or any(not isinstance(part, str) or not part or "\0" in part or len(part) > 512 for part in command)
        ):
            raise ValueError(f"stdio 配置 {name} 缺少有效的固定命令")
        if not isinstance(args, list) or len(args) > 32 or any(not isinstance(part, str) or "\0" in part or len(part) > 512 for part in args):
            raise ValueError("stdio 固定参数无效")
        if not isinstance(keys, list) or any(not isinstance(key, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", key) for key in keys):
            raise ValueError("stdio 环境变量白名单无效")
    return profiles


async def validate_mcp_url(url: str, *, registered_ips: list[str] | None = None) -> str:
    """调用共享出站策略，按管理员登记校验 MCP 的实际连接地址。"""
    endpoints = {
        url: mcp_approved_ips(url, registered_ips),
    }
    return await resolve_http_endpoint(url, endpoints, label="MCP")


def _connection_http_url(data: dict) -> str:
    """提取 HTTP 地址并拒绝同时提交的 stdio 字段。"""
    if not data.get("url") or data.get("stdio_profile") or data.get("args") or data.get("env"):
        raise ValueError("HTTP 连接需要 URL，不能填写 stdio 配置、参数或环境变量")
    return data["url"]


async def validate_connection_endpoint(data: dict, actor: Admin) -> list[str]:
    """管理员可登记当前解析的内网地址，部署配置有显式规则时优先应用。"""
    if data["transport"] != McpTransport.STREAMABLE_HTTP:
        return []
    url = _connection_http_url(data)
    if actor.role != UserRole.ADMIN or url in get_config().MCP_PRIVATE_ENDPOINTS:
        await validate_mcp_url(url)
        return []
    addresses = await resolve_http_addresses(url, label="MCP")
    return sorted(str(address) for address in addresses) if any(not address.is_global for address in addresses) else []


def connection_config(data: dict, previous: McpConnection | None = None) -> dict:
    """根据已经检查的出站地址及本地字段构造不含凭据的传输快照。"""

    if data["transport"] == McpTransport.STREAMABLE_HTTP:
        url = _connection_http_url(data)
        old_config = dict(previous.config) if previous and previous.config["transport"] == McpTransport.STREAMABLE_HTTP else {}
        stateful = data.get("stateful", old_config.get("stateful", True))
        session_config = {}
        if not stateful:
            session_config["stateful"] = False
        if (
            previous
            and previous.config["transport"] == McpTransport.STREAMABLE_HTTP
            and "auth_type" not in previous.config
            and not any(key in data for key in ("auth_type", "api_key", "api_key_header", "headers", "sensitive_headers"))
        ):
            return {
                "transport": McpTransport.STREAMABLE_HTTP,
                "url": url,
                **session_config,
            }
        if old_config and "auth_type" not in old_config:
            old_key, _ = decrypt_credentials(previous.encrypted_credentials)
            old_config["auth_type"] = "bearer" if old_key else "none"
        auth = auth_config(data, old_config)
        if auth["auth_type"] == McpAuthType.OAUTH:
            issuer = data.get("oauth_issuer", old_config.get("oauth_issuer")) or ""
            client_id = data.get("oauth_client_id", old_config.get("oauth_client_id")) or ""
            parts = urlsplit(issuer)
            if not url.startswith("https://") or data.get("share_credentials") or urlsplit(url).query:
                raise ValueError("OAuth 连接需要不含查询参数的 HTTPS 地址，令牌按用户授权")
            if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.query or parts.fragment:
                raise ValueError("OAuth 发行方须为不含凭据、查询或片段的 HTTPS 地址")
            if not client_id or any(ord(char) < 33 or ord(char) > 126 for char in client_id):
                raise ValueError("请填写预注册的 OAuth 公共客户端 ID")
            if auth["headers"] or data.get("sensitive_headers"):
                raise ValueError("OAuth 连接只能使用用户授权令牌")
            auth.update(oauth_issuer=issuer, oauth_client_id=client_id)
        return {
            "transport": McpTransport.STREAMABLE_HTTP,
            "url": url,
            **session_config,
            **auth,
        }
    if data.get("stateful") is False:
        raise ValueError("只有 HTTP 连接可配置为无状态")
    if any(data.get(key) for key in ("url", "bearer_token", "api_key", "auth_type", "api_key_header", "headers", "sensitive_headers")):
        raise ValueError("stdio 连接不能填写 HTTP 地址、鉴权或 Headers")
    profile = stdio_profiles().get(data.get("stdio_profile"))
    if profile is None:
        raise ValueError("stdio 启动配置不存在，请由管理员先配置固定镜像和命令")
    env = data.get("env", {})
    if not set(env) <= set(profile.get("env_keys", [])) or len(env) > 32:
        raise ValueError("stdio 环境变量不在管理员白名单内")
    if any(not isinstance(value, str) or "\n" in value or "\r" in value or "\0" in value or len(value) > 8192 for value in env.values()):
        raise ValueError("stdio 环境变量值无效或过长")
    if any("\0" in arg for arg in data.get("args", [])):
        raise ValueError("stdio 参数包含无效字符")
    return {
        "transport": McpTransport.STDIO,
        "stdio_profile": data["stdio_profile"],
        "image": profile["image"],
        "command": profile["command"],
        "args": [*profile.get("args", []), *data.get("args", [])],
        "user_args": data.get("args", []),
        "env_keys": profile.get("env_keys", []),
    }


def credentials_for(data: dict, config: dict, previous: McpConnection | None = None) -> str | None:
    """凭据只加密写入；同传输的空值保留，显式清除或替换会触发撤销。"""
    if config.get("auth_type") == McpAuthType.OAUTH:
        if data.get("api_key") or data.get("bearer_token"):
            raise ValueError("OAuth 连接只能使用用户授权令牌")
        return None
    if data["transport"] == McpTransport.STREAMABLE_HTTP:
        same_transport = previous and previous.config["transport"] == McpTransport.STREAMABLE_HTTP
        return http_credentials(data, config, previous.encrypted_credentials if same_transport else None, previous.config if same_transport else None)
    if data.get("clear_credentials"):
        if data.get("bearer_token") or data.get("env"):
            raise ValueError("清除凭据与替换凭据不能同时提交")
        return None
    if data.get("bearer_token") or data.get("env"):
        return encrypt_credentials(data.get("bearer_token"), data.get("env", {}))
    if previous and previous.config["transport"] == data["transport"]:
        return previous.encrypted_credentials
    return None


def connection_output(item: McpConnection) -> dict:
    """仅向所有者返回公开连接配置和凭据存在标记。"""
    token, secret_headers = decrypt_credentials(item.encrypted_credentials)
    http = item.config["transport"] == McpTransport.STREAMABLE_HTTP
    return {
        "id": item.id,
        "name": item.name,
        "version": item.version,
        "enabled": item.enabled,
        "approval_mode": item.approval_mode,
        "transport": item.config["transport"],
        "stateful": item.config.get("stateful", True),
        "auth_type": item.config.get("auth_type", "bearer" if http and token else "none"),
        "api_key_header": item.config.get("api_key_header"),
        "oauth_issuer": item.config.get("oauth_issuer"),
        "oauth_client_id": item.config.get("oauth_client_id"),
        "header_names": sorted((item.config.get("headers") or {}).keys()),
        "sensitive_header_names": sorted(secret_headers) if http else [],
        "has_auth_key": bool(token) if http else False,
        "config_revoked_through": item.config_revoked_through or 0,
        "url": item.config.get("url"),
        "stdio_profile": item.config.get("stdio_profile"),
        "args": item.config.get("user_args", []),
        "has_credentials": bool(item.encrypted_credentials),
        "share_credentials": item.share_credentials,
        "credentials_revoked_through": item.credentials_revoked_through,
    }


async def owned_connection(db: AsyncSession, connection_id: int, owner_id: int, *, lock: bool = False) -> McpConnection:
    """连接管理和发布仅接受自己的连接，跨用户按不存在处理。"""
    query = select(McpConnection).where(McpConnection.id == connection_id, McpConnection.owner_id == owner_id, McpConnection.is_deleted == 0)
    item = await db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)
    if item is None:
        raise CustomException(status_code=404, custom_code=10002, detail="MCP 连接不存在")
    return item


async def bind_connection(
    db: AsyncSession,
    fields: dict,
    owner_id: int,
    *,
    previous: UserToolVersion | None = None,
    credentials_revoked_through: int = 0,
) -> None:
    """发布时固定共享连接的配置及凭据，后续普通配置更新不改变旧版工具。"""
    item = await owned_connection(db, fields["mcp_connection_id"], owner_id)
    if connection_valid(None, item, owner_id=owner_id) is not None:
        raise CustomException(status_code=409, custom_code=10005, detail="MCP 连接已停用或不可用")
    if (
        previous is not None
        and previous.version <= credentials_revoked_through
        and previous.encrypted_credentials
        and previous.encrypted_credentials == item.encrypted_credentials
    ):
        raise CustomException(status_code=409, custom_code=10005, detail="工具凭据已撤销，请在连接管理中替换或清除凭据后发布")
    if fields.get("visibility") == Visibility.PUBLIC and item.encrypted_credentials and not item.share_credentials:
        raise CustomException(status_code=409, custom_code=10005, detail="公开工具前须允许共享连接凭据")
    fields.update(
        {
            "mcp_connection_version": item.version,
            "connection_approval_mode": item.approval_mode,
            "mcp_config": dict(item.config),
            "mcp_url": item.config.get("url"),
            "encrypted_credentials": item.encrypted_credentials,
            "share_credentials": item.share_credentials,
        }
    )


async def cancel_connection_runs(db: AsyncSession, item: McpConnection, *, others_only: bool = False, actor_id: int | None = None) -> None:
    """连接策略收紧时取消所有相关活动运行，包括等待审批的运行。"""

    matching_runs = (
        select(RunTool.run_id)
        .join(
            UserToolVersion,
            (UserToolVersion.tool_id == RunTool.tool_id) & (UserToolVersion.version == RunTool.tool_version),
        )
        .where(UserToolVersion.mcp_connection_id == item.id)
    )
    query = select(AgentRun).where(AgentRun.id.in_(matching_runs))
    if others_only:
        query = query.where(AgentRun.owner_id != item.owner_id)
    if actor_id is not None:
        query = query.where(AgentRun.owner_id == actor_id)
    for run in (await db.scalars(query)).all():
        if run.state not in (RunState.COMPLETED, RunState.FAILED, RunState.CANCELLED, RunState.TIMED_OUT):
            await request_cancel(db, run.id, run.owner_id)
