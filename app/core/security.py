# -*- coding: utf-8 -*-
# @Time    : 2026-10-21 16:46:46
# @Author  : yangyuexiong
# @File    : security.py

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import UserRole
from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.db.session import get_db_session
from app.models.identity.admin import Admin
from app.models.identity.auth_session import AuthSession
from app.models.base import shanghai_now
from app.models.identity.personal_api_key import PersonalApiKey


ACCESS_TOKEN_SECONDS = 15 * 60
BROWSER_ACCESS_TOKEN_SECONDS = ACCESS_TOKEN_SECONDS
REFRESH_DAYS = 30
STREAM_TICKET_SECONDS = 5 * 60
STREAM_COOKIE_NAME = "yp_stream_ticket"
PERSONAL_API_KEY_PREFIX = "ypk_"
bearer_scheme = HTTPBearer(auto_error=False, scheme_name="BearerAuth")


def utc_now() -> datetime:
    """返回用于令牌和会话有效期比较的 UTC 时间。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def validate_password(password: str) -> None:
    """校验新密码的长度和字符组成。"""
    if (
        len(password) < 12
        or len(password.encode()) > 72
        or not any(c.isupper() for c in password)
        or not any(c.islower() for c in password)
        or not any(c.isdigit() for c in password)
    ):
        raise CustomException(status_code=400, custom_code=10005, detail="密码需为 12-72 位，且包含大小写字母和数字")


def new_refresh_token(*, prefix: str = "") -> tuple[str, str]:
    """生成刷新令牌原文及供数据库保存的摘要。"""
    token = prefix + secrets.token_urlsafe(48)
    return token, hashlib.sha256(token.encode()).hexdigest()


def make_access_token(admin: Admin, session_id: str, *, expires_in: int = ACCESS_TOKEN_SECONDS) -> str:
    """为指定用户和会话签发访问令牌。"""
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(admin.id),
            "sid": session_id,
            "ver": admin.token_version,
            "type": "access",
            "iat": now,
            "exp": now + timedelta(seconds=expires_in),
            "jti": str(uuid4()),
        },
        get_config().SECRET_KEY,
        algorithm="HS256",
    )


def make_stream_ticket(admin: Admin, session_id: str, run_id: str) -> str:
    """签发仅能订阅指定 Run 的短期 SSE Cookie 凭证。"""
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(admin.id),
            "sid": session_id,
            "ver": admin.token_version,
            "type": "stream",
            "rid": run_id,
            "iat": now,
            "exp": now + timedelta(seconds=STREAM_TICKET_SECONDS),
            "jti": str(uuid4()),
        },
        get_config().SECRET_KEY,
        algorithm="HS256",
    )


def unauthorized() -> CustomException:
    """构造统一格式的未授权业务异常。"""
    return CustomException(status_code=401, custom_code=401, detail="未授权或令牌已失效")


async def get_current_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db_session),
) -> Admin:
    """校验 Bearer 令牌、用户状态及数据库会话，并返回当前用户。"""
    if credentials is None:
        raise unauthorized()
    try:
        payload = jwt.decode(
            credentials.credentials,
            get_config().SECRET_KEY,
            algorithms=["HS256"],
            options={
                "require": ["sub", "sid", "ver", "type", "iat", "exp"],
            },
        )
        if payload["type"] != "access" or any(type(payload[key]) is not int for key in ("ver", "iat", "exp")):
            raise unauthorized()
        expires_at = min(payload["exp"], payload["iat"] + ACCESS_TOKEN_SECONDS)
        if expires_at <= datetime.now(timezone.utc).timestamp():
            raise unauthorized()
        admin_id = int(payload["sub"])
        session_id = payload["sid"]
        if not isinstance(session_id, str) or not session_id:
            raise unauthorized()
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        raise unauthorized() from None

    return await _verified_admin(request, db, admin_id, session_id, payload["ver"], expires_at)


async def _verified_admin(request: Request, db: AsyncSession, admin_id: int, session_id: str, token_version: int, expires_at: int) -> Admin:
    """核对用户、登录会话和令牌版本，并保存 SSE 续流所需状态。"""
    admin = await db.get(Admin, admin_id)
    auth_session = await db.get(AuthSession, session_id)
    if (
        admin is None
        or admin.status != 1
        or admin.is_deleted != 0
        or admin.token_version != token_version
        or auth_session is None
        or auth_session.admin_id != admin_id
        or auth_session.revoked_at is not None
        or auth_session.expires_at <= utc_now()
    ):
        raise unauthorized()
    request.state.auth_session_id = session_id
    request.state.auth_token_version = token_version
    request.state.auth_token_expires_at = expires_at
    return admin


async def get_stream_admin(
    request: Request,
    run_id: str,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db_session),
) -> Admin:
    """SSE 可使用原有 Bearer 或指定 Run 的短期 HttpOnly Cookie。"""
    if credentials is not None:
        return await get_execution_admin(request, credentials, db)
    ticket = request.cookies.get(STREAM_COOKIE_NAME)
    if not ticket:
        raise unauthorized()
    try:
        payload = jwt.decode(
            ticket,
            get_config().SECRET_KEY,
            algorithms=["HS256"],
            options={
                "require": ["sub", "sid", "ver", "type", "rid", "iat", "exp"],
            },
        )
        if payload["type"] != "stream" or payload["rid"] != run_id or type(payload["ver"]) is not int or (type(payload["exp"]) is not int):
            raise unauthorized()
        admin_id = int(payload["sub"])
        session_id = payload["sid"]
        if not isinstance(session_id, str) or not session_id:
            raise unauthorized()
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        raise unauthorized() from None
    return await _verified_admin(request, db, admin_id, session_id, payload["ver"], payload["exp"])


async def _verify_api_key(db: AsyncSession, key: PersonalApiKey | None) -> Admin:
    """使用账号状态及签发时的凭据版本校验个人 Key。"""
    if key is None or key.revoked_at is not None or key.expires_at <= shanghai_now(naive=True):
        raise unauthorized()
    admin = await db.get(Admin, key.owner_id)
    if admin is None or admin.status != 1 or admin.is_deleted or admin.token_version != key.token_version:
        raise unauthorized()
    return admin


async def get_execution_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db_session),
) -> Admin:
    """在执行接口上允许使用个人 Key，复用现有账号资源授权。"""
    token = credentials.credentials if credentials else ""
    if not token.startswith(PERSONAL_API_KEY_PREFIX):
        return await get_current_admin(request, credentials, db)
    if len(token) != len(PERSONAL_API_KEY_PREFIX) + 64 or not token.isascii():
        raise unauthorized()
    digest = hashlib.sha256(token.encode()).hexdigest()
    key = await db.scalar(select(PersonalApiKey).where(PersonalApiKey.digest == digest))
    admin = await _verify_api_key(db, key)
    request.state.personal_api_key_id = key.id
    remaining = (key.expires_at - shanghai_now(naive=True)).total_seconds()
    request.state.auth_token_expires_at = datetime.now(timezone.utc).timestamp() + remaining
    return admin


async def stream_session_active(request: Request, db: AsyncSession, admin_id: int) -> bool:
    """从新事务复核已建立的事件流会话。"""
    await db.rollback()
    state = request.state
    if datetime.now(timezone.utc).timestamp() >= state.auth_token_expires_at:
        return False
    try:
        if key_id := getattr(state, "personal_api_key_id", None):
            key = await db.get(PersonalApiKey, key_id, populate_existing=True)
            return (await _verify_api_key(db, key)).id == admin_id
        await _verified_admin(request, db, admin_id, state.auth_session_id, state.auth_token_version, state.auth_token_expires_at)
    except CustomException as exc:
        if exc.status_code != 401:
            raise
        return False
    return True


async def require_admin(admin: Admin = Depends(get_current_admin)) -> Admin:
    """检查当前用户是否具有管理员角色。"""
    if admin.role != UserRole.ADMIN:
        raise CustomException(status_code=403, custom_code=403, detail="需要管理员权限")
    return admin


def authorize_owner(admin: Admin, owner_id: int) -> None:
    """仅允许资源所有者或管理员访问指定资源。"""
    if admin.role != UserRole.ADMIN and admin.id != owner_id:
        raise CustomException(status_code=404, custom_code=10002, detail="资源不存在")


check_admin_existence = get_current_admin
