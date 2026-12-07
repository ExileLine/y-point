# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 12:51:48
# @Author  : yangyuexiong
# @File    : mcp_oauth.py

"""MCP 受保护资源的授权码交换和用户令牌管理。"""

import asyncio
import base64
import hashlib
import secrets
from dataclasses import replace
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from mcp.client.auth.utils import build_oauth_authorization_server_metadata_discovery_urls, get_client_metadata_scopes
from mcp.shared.auth import OAuthMetadata
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import McpAuthType, McpTransport
from app.models.base import shanghai_now
from app.models.mcp.mcp_connection import McpConnection, McpOAuthGrant
from app.services.tools.call_timeouts import McpTransportLimits
from app.services.mcp.mcp_access import connection_share, connection_valid, current_oauth_token
from app.services.mcp.mcp_connections import validate_mcp_url
from app.services.mcp.mcp_tools import McpOAuthRequired, mcp_http_client, discover_mcp_tools
from app.services.models.provider_credentials import decrypt_credentials, encrypt_credentials


def _invalid(detail: str) -> CustomException:
    """返回不含授权服务器响应或凭据的业务错误。"""
    return CustomException(status_code=409, custom_code=10005, detail=detail)


def _secure_url(value: str) -> bool:
    """只接受无凭据和片段的 HTTPS 地址。"""
    parts = urlsplit(value)
    return parts.scheme == "https" and bool(parts.hostname) and parts.username is None and not parts.fragment


def _grant(connection_id: int, user_id: int):
    """定位单一用户在指定连接中的授权记录。"""
    return (McpOAuthGrant.connection_id == connection_id, McpOAuthGrant.user_id == user_id)


async def oauth_connection(db: AsyncSession, connection_id: int, user_id: int, *, lock: bool = False) -> McpConnection:
    """连接所有者与被明确共享的用户可以分别授权。"""
    item = await db.get(McpConnection, connection_id, populate_existing=True, with_for_update=lock)
    if connection_valid(None, item) is not None or (item.owner_id != user_id and not await connection_share(db, item.id, user_id)):
        raise CustomException(status_code=404, custom_code=10002, detail="MCP 连接不存在或不可用")
    if item.config.get("auth_type") != McpAuthType.OAUTH:
        raise _invalid("MCP 连接未使用 OAuth")
    return item


async def oauth_token(db: AsyncSession, connection_id: int, version: int, user_id: int) -> str:
    """执行前强制当前用户持有有效授权。"""
    token = await current_oauth_token(db, connection_id, version, user_id)
    if not token:
        raise _invalid("请先在 MCP 连接中授权当前用户")
    return token


async def _request_metadata(issuer: str, resource: str, timeout: int, limits: McpTransportLimits) -> OAuthMetadata:
    """在资源声明的发行方上查找元数据并核对公共客户端的 PKCE 能力。"""
    for url in build_oauth_authorization_server_metadata_discovery_urls(issuer, resource):
        try:
            async with mcp_http_client({"transport": McpTransport.STREAMABLE_HTTP, "url": url}, None, timeout, limits=limits) as (client, endpoint, _):
                reply = await client.get(endpoint, headers={"Accept": "application/json"})
                reply.raise_for_status()
                metadata = OAuthMetadata.model_validate_json(reply.content)
            if (
                str(httpx.URL(str(metadata.issuer))) == str(httpx.URL(issuer))
                and "code" in metadata.response_types_supported
                and "S256" in (metadata.code_challenge_methods_supported or [])
                and "none" in (metadata.token_endpoint_auth_methods_supported or [])
                and (_secure_url(str(metadata.authorization_endpoint)) and _secure_url(str(metadata.token_endpoint)))
            ):
                await validate_mcp_url(str(metadata.authorization_endpoint))
                return metadata
        except (ValueError, httpx.HTTPError):
            continue
    raise _invalid("授权服务器须支持预注册公共客户端和 S256 PKCE")


async def begin_oauth(db: AsyncSession, item: McpConnection, user_id: int) -> str:
    """核对资源、发行方和浏览器回调，生成十分钟有效的一次性授权请求。"""
    config = get_config()
    redirect = config.MCP_OAUTH_REDIRECT_URI
    if not _secure_url(redirect) or urlsplit(redirect).query:
        raise _invalid("请配置预注册的 MCP OAuth HTTPS 回调地址")
    connection = item.config
    resource, issuer, client_id = (connection[key] for key in ("url", "oauth_issuer", "oauth_client_id"))
    connection_id, version = item.id, item.version
    timeout = config.MCP_DISCOVERY_TIMEOUT_SECONDS
    limits = replace(McpTransportLimits.capture(config), response_bytes=64 * 1024)
    # 网络探测期间不持有数据库事务和连接锁。
    await db.commit()
    try:
        async with asyncio.timeout(timeout):
            try:
                await discover_mcp_tools({**connection, "auth_type": McpAuthType.NONE})
            except McpOAuthRequired as challenge:
                if httpx.URL(issuer) not in [httpx.URL(str(server)) for server in challenge.metadata.authorization_servers or []]:
                    raise _invalid("MCP 资源未声明配置的 OAuth 发行方") from None
                metadata = await _request_metadata(issuer, resource, timeout, limits)
                scope = get_client_metadata_scopes(challenge.scope, challenge.metadata)
            else:
                raise _invalid("远端 MCP 连接没有发出 OAuth 授权挑战")
    except (ValueError, httpx.HTTPError, TimeoutError, ExceptionGroup):
        raise _invalid("查询 MCP OAuth 授权配置失败") from None
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    pending = encrypt_credentials(verifier, {
        "token_endpoint": str(metadata.token_endpoint), "issuer": issuer, "redirect_uri": redirect,
        "resource": resource, "client_id": client_id,
    })
    current = await oauth_connection(db, connection_id, user_id, lock=True)
    if current.version != version:
        raise _invalid("连接版本已变化，请重新发起 OAuth 授权")
    grant = await db.scalar(select(McpOAuthGrant).where(*_grant(connection_id, user_id)).with_for_update())
    if grant is None:
        grant = McpOAuthGrant(connection_id=connection_id, user_id=user_id, connection_version=version)
        db.add(grant)
    if grant.connection_version != version:
        grant.token = grant.token_until = None
    grant.connection_version = version
    grant.state_hash = hashlib.sha256(state.encode()).hexdigest()
    grant.pending = pending
    grant.pending_until = shanghai_now(naive=True) + timedelta(minutes=10)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _invalid("已有并发授权请求，请重试") from None
    parts = urlsplit(str(metadata.authorization_endpoint))
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    params.update(
        response_type="code", client_id=client_id, redirect_uri=redirect, state=state,
        code_challenge=digest, code_challenge_method="S256", resource=resource,
    )
    if scope:
        params["scope"] = scope
    return urlunsplit(parts._replace(query=urlencode(params)))


async def finish_oauth(db: AsyncSession, item: McpConnection, user_id: int, code: str, state: str, issuer: str | None) -> None:
    """原子领取一次性授权请求，交换后再次检查版本及撤销状态。"""
    connection_id, version = item.id, item.version
    if issuer is not None and issuer != item.config["oauth_issuer"]:
        raise _invalid("OAuth 回调的发行方不匹配")
    digest = hashlib.sha256(state.encode()).hexdigest()
    check = (
        *_grant(connection_id, user_id), McpOAuthGrant.connection_version == version,
        McpOAuthGrant.state_hash == digest, McpOAuthGrant.pending_until > shanghai_now(naive=True),
    )
    pending = await db.scalar(select(McpOAuthGrant.pending).where(*check))
    if not pending:
        raise _invalid("OAuth 授权已过期或已使用，请重新发起")
    claimed = await db.execute(update(McpOAuthGrant).where(*check, McpOAuthGrant.pending == pending).values(pending=None))
    if claimed.rowcount != 1:
        raise _invalid("OAuth 授权已过期或已使用，请重新发起")
    await db.commit()
    verifier, context = decrypt_credentials(pending)
    if context["redirect_uri"] != get_config().MCP_OAUTH_REDIRECT_URI:
        raise _invalid("OAuth 回调配置已变化，请重新发起")
    config = get_config()
    timeout = config.MCP_DISCOVERY_TIMEOUT_SECONDS
    limits = replace(McpTransportLimits.capture(config), response_bytes=64 * 1024)
    try:
        async with asyncio.timeout(timeout):
            async with mcp_http_client(
                {"transport": McpTransport.STREAMABLE_HTTP, "url": context["token_endpoint"]}, None, timeout, limits=limits,
            ) as (client, endpoint, _):
                reply = await client.post(endpoint, headers={"Accept": "application/json"}, data={
                    "grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                    "client_id": context["client_id"], "redirect_uri": context["redirect_uri"], "resource": context["resource"],
                })
                reply.raise_for_status()
                data = reply.json()
            token, expires = data["access_token"], data.get("expires_in", 3600)
            if (
                data.get("token_type", "").lower() != "bearer"
                or not isinstance(token, str) or not token or len(token) > 8192
                or any(ord(char) < 33 or ord(char) > 126 for char in token)
                or type(expires) is not int or not 1 <= expires <= 365 * 86400
            ):
                raise ValueError("invalid token")
    except (ValueError, TypeError, KeyError, AttributeError, httpx.HTTPError, TimeoutError):
        raise _invalid("OAuth 令牌交换失败，请重新发起授权") from None
    current = await oauth_connection(db, connection_id, user_id, lock=True)
    if current.version != version:
        raise _invalid("连接版本已变化，请重新发起 OAuth 授权")
    result = await db.execute(update(McpOAuthGrant).where(*check, McpOAuthGrant.pending.is_(None)).values(
        state_hash=None, pending_until=None,
        token=encrypt_credentials(token, {}), token_until=shanghai_now(naive=True) + timedelta(seconds=expires),
    ))
    if result.rowcount != 1:
        raise _invalid("OAuth 授权已撤销或被新请求覆盖")
    await db.commit()


async def delete_oauth_grants(db: AsyncSession, connection_id: int, user_id: int | None = None) -> None:
    """清除单一用户或整个连接的密文及待处理请求。"""
    query = delete(McpOAuthGrant).where(McpOAuthGrant.connection_id == connection_id)
    if user_id is not None:
        query = query.where(McpOAuthGrant.user_id == user_id)
    await db.execute(query)
