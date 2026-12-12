# @Time    : 2026-12-10 16:05:00
# @Author  : yangyuexiong
# @File    : auth_service.py

import json
import secrets
from datetime import timedelta
from typing import Any

import shortuuid
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import LoginType
from app.core.security import API_KEY_PREFIX, Token, hash_token
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.auth.api_key import ApiKey
from app.models.base import shanghai_now
from app.schemas.auth import ApiKeyCreateIn, LoginIn


def _serialize_api_key(row: ApiKey) -> dict:
    """序列化 API Key 展示信息（绝不暴露明文与哈希）。"""
    return {
        "key_uid": row.key_uid,
        "name": row.name,
        "key_prefix": row.key_prefix,
        "scopes": row.scopes_json or [],
        "is_enabled": row.is_enabled,
        "expires_at": row.expires_at.strftime("%Y-%m-%d %H:%M:%S") if row.expires_at else None,
        "last_used_at": row.last_used_at.strftime("%Y-%m-%d %H:%M:%S") if row.last_used_at else None,
        "create_time": row.create_time.strftime("%Y-%m-%d %H:%M:%S") if row.create_time else None,
    }


async def login_admin(db: AsyncSession, payload: LoginIn) -> dict:
    """校验管理员账号密码并签发登录令牌。"""
    stmt = select(Admin).where(Admin.username == payload.username.strip(), Admin.is_deleted == 0)
    admin = (await db.execute(stmt)).scalars().first()
    if not admin:
        raise CustomException(status_code=401, detail="用户名或密码错误", custom_code=401)

    valid = await admin.verify_password(payload.password)
    if not valid:
        raise CustomException(status_code=401, detail="用户名或密码错误", custom_code=401)

    user_info = {
        "id": admin.id,
        "username": admin.username or "",
        "nickname": admin.nickname,
        "mail": admin.mail,
    }
    token_mgr = Token()
    key = f"admin:{admin.id}:"
    if admin.login_type == LoginType.single:
        await token_mgr.single_login(key, json.dumps(user_info, ensure_ascii=False))
    else:
        await token_mgr.many_login(key, json.dumps(user_info, ensure_ascii=False))

    return {
        "token": token_mgr.token,
        "user": user_info,
    }


async def logout_admin(raw_token: str | None) -> None:
    """注销当前登录令牌并同步清理索引集合。"""
    if not raw_token:
        return
    token_mgr = Token()
    await token_mgr.revoke_single_token(raw_token)


async def list_api_keys(
    db: AsyncSession,
    owner_id: int,
    *,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """分页查询当前管理员名下未删除的程序调用 API Key。"""
    stmt = select(ApiKey).where(ApiKey.owner_id == owner_id, ApiKey.is_deleted == 0)
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(or_(ApiKey.name.ilike(pat), ApiKey.key_prefix.ilike(pat)))
    stmt = stmt.order_by(ApiKey.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    return build_page_result([_serialize_api_key(r) for r in rows], total=total, page=safe_page, page_size=safe_size)


async def create_api_key(db: AsyncSession, owner_id: int, payload: ApiKeyCreateIn) -> dict:
    """生成程序调用 API Key（数据库仅存 SHA-256 哈希，明文仅此一次返回）。"""
    raw_key = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    expires_at = (shanghai_now(naive=True) + timedelta(days=payload.expires_in_days)) if payload.expires_in_days else None
    item = ApiKey(
        key_uid=f"key_{shortuuid.uuid()[:16]}",
        owner_id=owner_id,
        name=payload.name.strip(),
        key_prefix=f"{raw_key[:12]}...",
        key_hash=hash_token(raw_key),
        scopes_json=payload.scopes or ["*"],
        is_enabled=True,
        expires_at=expires_at,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    out = _serialize_api_key(item)
    out["api_key"] = raw_key
    return out


async def revoke_api_key(db: AsyncSession, owner_id: int, key_uid: str) -> None:
    """逻辑吊销指定的程序调用 API Key。"""
    item = (
        await db.execute(
            select(ApiKey).where(
                ApiKey.key_uid == key_uid,
                ApiKey.owner_id == owner_id,
                ApiKey.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="API Key 不存在", custom_code=10002)
    item.is_enabled = False
    item.is_deleted = 1
    await db.commit()
