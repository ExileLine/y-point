# @Time    : 2026-12-10 16:05:00
# @Author  : yangyuexiong
# @File    : auth_service.py

from collections import defaultdict, deque
import json
import secrets
import time
from datetime import timedelta
from typing import Any

import shortuuid
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import LoginType
from app.core.permissions import is_admin_disabled, is_platform_admin
from app.core.security import API_KEY_PREFIX, Token, hash_token
from app.db import redis_client
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.auth.api_key import ApiKey
from app.models.base import shanghai_now
from app.schemas.auth import ApiKeyCreateIn, ChangePasswordIn, LoginIn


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


_LOGIN_FAIL_BUCKETS: dict[str, deque[float]] = defaultdict(deque)
_REDIS_LOGIN_RL_PREFIX = "yp:auth:login_rl:"


def reset_login_rate_limit_for_tests() -> None:
    """重置进程内登录限流窗口（供自动化测试隔离使用）。"""
    _LOGIN_FAIL_BUCKETS.clear()


def _prune_bucket(bucket: deque[float], now: float, window_sec: float) -> None:
    cutoff = now - window_sec
    while bucket and bucket[0] < cutoff:
        bucket.popleft()


async def _check_login_rate_limit(client_ip: str, username: str) -> None:
    """校验按 (IP, 用户名) 与 IP 维度的登录失败频率上限，防暴力破解。"""
    conf = get_config()
    max_attempts = max(1, int(conf.LOGIN_RATE_LIMIT_MAX_ATTEMPTS or 10))
    window_sec = max(10, int(conf.LOGIN_RATE_LIMIT_WINDOW_SECONDS or 300))
    ip_norm = (client_ip or "unknown").strip()
    user_norm = (username or "").strip().lower()
    pair_key = f"{ip_norm}:{user_norm}"
    ip_key = f"ip:{ip_norm}"

    pool = redis_client.redis_pool
    if pool is not None:
        try:
            pair_cnt = int(await pool.get(f"{_REDIS_LOGIN_RL_PREFIX}{pair_key}") or 0)
            ip_cnt = int(await pool.get(f"{_REDIS_LOGIN_RL_PREFIX}{ip_key}") or 0)
            if pair_cnt >= max_attempts or ip_cnt >= max_attempts * 3:
                raise CustomException(status_code=429, detail="登录失败次数过多，请稍后再试", custom_code=429)
            return
        except CustomException:
            raise
        except Exception:
            pass

    now = time.monotonic()
    pair_bucket = _LOGIN_FAIL_BUCKETS[pair_key]
    ip_bucket = _LOGIN_FAIL_BUCKETS[ip_key]
    _prune_bucket(pair_bucket, now, float(window_sec))
    _prune_bucket(ip_bucket, now, float(window_sec))
    if len(pair_bucket) >= max_attempts or len(ip_bucket) >= max_attempts * 3:
        raise CustomException(status_code=429, detail="登录失败次数过多，请稍后再试", custom_code=429)


async def _record_login_failure(client_ip: str, username: str) -> None:
    """记录一次登录失败。"""
    conf = get_config()
    window_sec = max(10, int(conf.LOGIN_RATE_LIMIT_WINDOW_SECONDS or 300))
    ip_norm = (client_ip or "unknown").strip()
    user_norm = (username or "").strip().lower()
    pair_key = f"{ip_norm}:{user_norm}"
    ip_key = f"ip:{ip_norm}"

    pool = redis_client.redis_pool
    if pool is not None:
        try:
            for k in (f"{_REDIS_LOGIN_RL_PREFIX}{pair_key}", f"{_REDIS_LOGIN_RL_PREFIX}{ip_key}"):
                cnt = int(await pool.incr(k))
                if cnt == 1:
                    await pool.expire(k, window_sec)
            return
        except Exception:
            pass

    now = time.monotonic()
    pair_bucket = _LOGIN_FAIL_BUCKETS[pair_key]
    ip_bucket = _LOGIN_FAIL_BUCKETS[ip_key]
    _prune_bucket(pair_bucket, now, float(window_sec))
    _prune_bucket(ip_bucket, now, float(window_sec))
    pair_bucket.append(now)
    ip_bucket.append(now)


async def _clear_login_failures(client_ip: str, username: str) -> None:
    """登录成功后清除该账号与客户端 IP 的失败计数。"""
    ip_norm = (client_ip or "unknown").strip()
    user_norm = (username or "").strip().lower()
    pair_key = f"{ip_norm}:{user_norm}"
    _LOGIN_FAIL_BUCKETS.pop(pair_key, None)

    pool = redis_client.redis_pool
    if pool is not None:
        try:
            await pool.delete(f"{_REDIS_LOGIN_RL_PREFIX}{pair_key}")
        except Exception:
            pass


async def login_admin(db: AsyncSession, payload: LoginIn, *, client_ip: str = "unknown") -> dict:
    """校验管理员账号密码并签发登录令牌（含失败频率限流保护）。"""
    username = payload.username.strip()
    await _check_login_rate_limit(client_ip, username)

    stmt = select(Admin).where(Admin.username == username, Admin.is_deleted == 0)
    admin = (await db.execute(stmt)).scalars().first()
    if not admin:
        await _record_login_failure(client_ip, username)
        raise CustomException(status_code=401, detail="用户名或密码错误", custom_code=401)

    valid = await admin.verify_password(payload.password)
    if not valid:
        await _record_login_failure(client_ip, username)
        raise CustomException(status_code=401, detail="用户名或密码错误", custom_code=401)

    if is_admin_disabled(admin):
        raise CustomException(status_code=403, detail="该账号已被禁用，请联系平台管理员", custom_code=403)

    await _clear_login_failures(client_ip, username)

    user_info = {
        "id": admin.id,
        "username": admin.username or "",
        "nickname": admin.nickname,
        "mail": admin.mail,
        "is_admin": is_platform_admin(admin),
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


async def change_my_password(db: AsyncSession, admin: Admin, payload: ChangePasswordIn) -> dict:
    """校验当前密码后修改本人密码，立即吊销全部旧令牌并签发新会话令牌。"""
    valid = await admin.verify_password(payload.current_password)
    if not valid:
        raise CustomException(status_code=400, detail="当前密码不正确", custom_code=10005)
    if payload.new_password == payload.current_password:
        raise CustomException(status_code=400, detail="新密码不能与当前密码相同", custom_code=10005)
    if len(payload.new_password.encode("utf-8")) > 72:
        raise CustomException(status_code=400, detail="密码长度不能超过 72 字节", custom_code=10005)

    try:
        await admin.set_password(payload.new_password)
    except ValueError as exc:
        raise CustomException(status_code=400, detail=str(exc), custom_code=10005) from exc
    await db.commit()

    user_info = {
        "id": admin.id,
        "username": admin.username or "",
        "nickname": admin.nickname,
        "mail": admin.mail,
        "is_admin": is_platform_admin(admin),
    }
    token_mgr = Token()
    key = f"admin:{admin.id}:"
    await token_mgr.revoke_tokens(key)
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
