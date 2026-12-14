# @Time    : 2026-12-10 15:52:00
# @Author  : yangyuexiong
# @File    : security.py

import base64
import hashlib
import json
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, Header, Request
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.permissions import is_admin_disabled
from app.db import redis_client
from app.db.session import get_db_session
from app.models.admin import Admin
from app.models.auth.api_key import ApiKey
from app.models.base import shanghai_now

AUTH_TOKEN_KEY_PREFIX = "yp:auth:token:"
AUTH_USER_INDEX_PREFIX = "yp:auth:user_tokens:"
API_KEY_PREFIX = "yp_sk_"

# 本地开发未启用 Redis 时的进程内令牌存储，仅在 REDIS_ENABLED=False 且无外部连接池时使用。
_MEMORY_TOKENS: dict[str, tuple[str, float]] = {}
_MEMORY_TOKEN_INDEX: dict[str, set[str]] = {}


def _use_memory_token_store() -> bool:
    """判断当前是否应使用进程内令牌存储。"""
    return redis_client.redis_pool is None and not get_config().REDIS_ENABLED


def hash_token(raw_token: str) -> str:
    """对会话令牌或 API Key 计算 SHA-256 十六进制摘要，避免存储明文凭据。"""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def is_api_key_token(raw_token: str | None) -> bool:
    """判断传入凭据是否为程序调用 API Key。"""
    return bool(raw_token and raw_token.startswith(API_KEY_PREFIX))


def _build_fernet() -> Fernet:
    """按配置密钥派生 Fernet 实例用于敏感凭据加解密。"""
    conf = get_config()
    raw_secret = (conf.CREDENTIAL_ENCRYPTION_KEY or conf.SECRET_KEY or "change-me").encode("utf-8")
    digest = hashlib.sha256(raw_secret).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plaintext: str) -> str:
    """加密敏感凭据文本并返回密文字符串。"""
    if not plaintext:
        return ""
    return _build_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str | None) -> str:
    """解密敏感凭据密文；密文为空或损坏时返回空字符串。"""
    if not ciphertext:
        return ""
    try:
        return _build_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        logger.warning("凭据密文解密失败，请检查 CREDENTIAL_ENCRYPTION_KEY 配置")
        return ""


def mask_secret(plaintext: str | None) -> str:
    """生成不可逆的凭据脱敏掩码字符串。"""
    if not plaintext:
        return ""
    raw = plaintext.strip()
    if len(raw) <= 7:
        return "***"
    return f"{raw[:3]}****{raw[-4:]}"


class Token:
    """登录令牌管理器：支持 Redis（命名空间哈希键 + 滑动续期 + 索引清理）与本地内存双模式。"""

    def __init__(self) -> None:
        """初始化令牌及默认 7 天有效期（可通过 AUTH_TOKEN_TTL_SECONDS 配置）。"""
        self.token: str | None = None
        self.timeout = int(get_config().AUTH_TOKEN_TTL_SECONDS)

    async def gen_token(self) -> str:
        """生成高熵随机登录令牌。"""
        token = secrets.token_urlsafe(32)
        self.token = token
        return token

    @staticmethod
    def _token_storage_key(raw_token: str) -> str:
        """构造带命名空间的哈希存储键，避免在 Redis 中暴露明文令牌。"""
        return f"{AUTH_TOKEN_KEY_PREFIX}{hash_token(raw_token)}"

    @staticmethod
    def _token_index_key(key: str) -> str:
        """构建按用户键维护活跃令牌哈希键集合的索引键。"""
        return f"{AUTH_USER_INDEX_PREFIX}{key}__tokens"

    @staticmethod
    def _strip_internal_fields(data: dict) -> dict:
        """剥离内部元数据字段，返回纯净的用户信息字典。"""
        return {k: v for k, v in data.items() if not str(k).startswith("_")}

    @staticmethod
    async def get_user_info(token: str):
        """按令牌哈希读取用户信息并自动滑动续期，失效或不存在返回 False。"""
        storage_key = Token._token_storage_key(token)
        ttl = int(get_config().AUTH_TOKEN_TTL_SECONDS)

        if _use_memory_token_store():
            record = _MEMORY_TOKENS.get(storage_key)
            if not record:
                return False
            payload, expire_at = record
            if time.time() > expire_at:
                _MEMORY_TOKENS.pop(storage_key, None)
                return False
            _MEMORY_TOKENS[storage_key] = (payload, time.time() + ttl)
            return Token._strip_internal_fields(json.loads(payload))

        query_user_info = await redis_client.get_value(storage_key)
        if not query_user_info:
            return False
        parsed = json.loads(query_user_info)
        index_key = parsed.get("_index_key")
        try:
            pool = await redis_client.get_redis_pool()
            await pool.expire(storage_key, ttl)
            if index_key:
                await pool.expire(index_key, ttl)
        except Exception:
            pass
        return Token._strip_internal_fields(parsed)

    async def revoke_tokens(self, key: str) -> int:
        """撤销指定用户的全部旧令牌。"""
        index_key = self._token_index_key(key)
        if _use_memory_token_store():
            old_keys = list(_MEMORY_TOKEN_INDEX.pop(index_key, set()))
            for storage_key in old_keys:
                _MEMORY_TOKENS.pop(storage_key, None)
            return len(old_keys)

        pool = await redis_client.get_redis_pool()
        old_keys = [k for k in await pool.smembers(index_key) if k]
        if not old_keys:
            return 0
        logger.debug(f"revoke tokens: index={index_key} count={len(old_keys)}")
        await pool.delete(*old_keys, index_key)
        return len(old_keys)

    async def revoke_single_token(self, token: str) -> None:
        """注销单个指定令牌，并同步清理用户令牌索引集合中的残留成员。"""
        storage_key = self._token_storage_key(token)
        if _use_memory_token_store():
            _MEMORY_TOKENS.pop(storage_key, None)
            for members in _MEMORY_TOKEN_INDEX.values():
                members.discard(storage_key)
            return

        pool = await redis_client.get_redis_pool()
        index_key: str | None = None
        raw = await redis_client.get_value(storage_key)
        if raw:
            try:
                index_key = json.loads(raw).get("_index_key")
            except Exception:
                index_key = None
        await redis_client.delete_value(storage_key)
        if index_key and hasattr(pool, "srem"):
            await pool.srem(index_key, storage_key)

    async def _store_token(self, key: str, user_info_json_str: str) -> str:
        """生成新令牌并以 SHA-256 哈希键写入用户信息与活跃集合索引。"""
        token = await self.gen_token()
        storage_key = self._token_storage_key(token)
        index_key = self._token_index_key(key)

        try:
            payload_obj = json.loads(user_info_json_str)
            if isinstance(payload_obj, dict):
                payload_obj = {**payload_obj, "_index_key": index_key}
                stored_json = json.dumps(payload_obj, ensure_ascii=False)
            else:
                stored_json = user_info_json_str
        except Exception:
            stored_json = user_info_json_str

        if _use_memory_token_store():
            _MEMORY_TOKENS[storage_key] = (stored_json, time.time() + self.timeout)
            _MEMORY_TOKEN_INDEX.setdefault(index_key, set()).add(storage_key)
            return token

        pool = await redis_client.get_redis_pool()
        await redis_client.set_key_value(storage_key, stored_json, self.timeout)
        await pool.sadd(index_key, storage_key)
        await pool.expire(index_key, self.timeout)
        return token

    async def single_login(self, key: str, user_info_json_str: str) -> None:
        """撤销同一用户的旧令牌后登记本次登录。"""
        await self.revoke_tokens(key)
        await self._store_token(key, user_info_json_str)

    async def many_login(self, key: str, user_info_json_str: str) -> None:
        """登记允许多端并存的登录令牌。"""
        await self._store_token(key, user_info_json_str)


def _parse_bearer(authorization: str | None) -> str | None:
    """从 Authorization 请求头解析 Bearer 凭据。"""
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    if authorization.strip():
        return authorization.strip()
    return None


def _extract_session_token(
    request: Request,
    authorization: str | None,
    token_header: str | None,
) -> str | None:
    """仅从请求头或 HttpOnly Cookie 提取人工登录会话令牌（不再接受 URL 查询参数 ?token=）。"""
    bearer = _parse_bearer(authorization)
    if bearer and not is_api_key_token(bearer):
        return bearer
    if token_header and token_header.strip() and not is_api_key_token(token_header.strip()):
        return token_header.strip()
    cookie_val = request.cookies.get(get_config().AUTH_COOKIE_NAME)
    if cookie_val and cookie_val.strip() and not is_api_key_token(cookie_val.strip()):
        return cookie_val.strip()
    return None


def _extract_api_key(authorization: str | None, x_api_key: str | None) -> str | None:
    """从 X-API-Key 请求头或 Authorization: Bearer yp_sk_... 提取程序调用密钥。"""
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    bearer = _parse_bearer(authorization)
    if is_api_key_token(bearer):
        return bearer
    return None


async def get_token_header(
    request: Request,
    authorization: str | None = Header(default=None),
    token: str | None = Header(default=None),
) -> dict:
    """校验人工登录会话令牌（拒绝 API Key 与 URL query token），返回用户信息字典。"""
    raw_token = _extract_session_token(request, authorization, token)
    if not raw_token:
        raise CustomException(status_code=401, detail="未授权，请先登录")
    user_info = await Token.get_user_info(raw_token)
    if not user_info:
        raise CustomException(status_code=401, detail="登录状态已失效，请重新登录")
    user_info["_token"] = raw_token
    user_info["_auth_type"] = "session"
    return user_info


async def require_admin_session(
    user_info: dict = Depends(get_token_header),
    db: AsyncSession = Depends(get_db_session),
) -> Admin:
    """严格要求人工登录会话（禁止程序 API Key 访问敏感账号/密钥管理接口）。"""
    try:
        admin_id = int(user_info.get("id"))
    except (TypeError, ValueError) as exc:
        raise CustomException(status_code=401, detail="无效的用户身份") from exc
    stmt = select(Admin).where(Admin.id == admin_id, Admin.is_deleted == 0)
    admin = (await db.execute(stmt)).scalars().first()
    if not admin:
        raise CustomException(status_code=404, detail=f"后台用户 {admin_id} 不存在", custom_code=10002)
    if is_admin_disabled(admin):
        raise CustomException(status_code=403, detail="当前账号已被禁用，请联系平台管理员", custom_code=403)
    return admin


async def check_admin_existence(
    request: Request,
    authorization: str | None = Header(default=None),
    token: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: AsyncSession = Depends(get_db_session),
) -> Admin:
    """统一业务接口鉴权：支持人工登录会话（Bearer / HttpOnly Cookie）与程序调用 API Key（X-API-Key / Bearer yp_sk_）。"""
    raw_api_key = _extract_api_key(authorization, x_api_key)
    if raw_api_key:
        hashed = hash_token(raw_api_key)
        key_row = (
            await db.execute(
                select(ApiKey).where(
                    ApiKey.key_hash == hashed,
                    ApiKey.is_enabled.is_(True),
                    ApiKey.is_deleted == 0,
                )
            )
        ).scalars().first()
        if not key_row:
            raise CustomException(status_code=401, detail="无效或已停用的 API Key")
        now = shanghai_now(naive=True)
        if key_row.expires_at and key_row.expires_at < now:
            raise CustomException(status_code=401, detail="API Key 已过期")

        admin = (await db.execute(select(Admin).where(Admin.id == key_row.owner_id, Admin.is_deleted == 0))).scalars().first()
        if not admin:
            raise CustomException(status_code=401, detail="API Key 所属用户不存在")
        if is_admin_disabled(admin):
            raise CustomException(status_code=403, detail="当前账号已被禁用，请联系平台管理员", custom_code=403)

        key_row.last_used_at = now
        await db.commit()
        request.state.auth_type = "api_key"
        request.state.api_key_uid = key_row.key_uid
        request.state.api_key_scopes = key_row.scopes_json or []
        return admin

    user_info = await get_token_header(request=request, authorization=authorization, token=token)
    admin = await require_admin_session(user_info=user_info, db=db)
    request.state.auth_type = "session"
    return admin
