# -*- coding: utf-8 -*-
# @Time    : 2026-10-21 16:46:46
# @Author  : yangyuexiong
# @File    : identity.py

import hashlib
from datetime import timedelta
from hmac import compare_digest
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.password import hash_password, verify_password
from app.core.custom_exception import CustomException
from app.core.enums import AuditResourceType
from app.core.logging import current_client_ip, current_request_id
from app.core.security import REFRESH_DAYS, new_refresh_token, unauthorized, utc_now, validate_password
from app.models.identity.admin import Admin
from app.models.identity.audit_event import AuditEvent
from app.models.identity.auth_attempt import AuthAttempt
from app.models.identity.auth_session import AuthSession

DUMMY_PASSWORD_HASH = "$2b$12$DqZcP5bbvfoKrHtbTxAZCOwi6gjwt6AKR.VHY4lGTJR9bS.4WVuW6"
REFRESH_ROTATION_GRACE = timedelta(seconds=10)


def login_attempt_ids(identifier: str, client_ip: str) -> tuple[str, str]:
    """定位登录标识和来源地址的组合计数，以及来源地址总计数。"""
    account = hashlib.sha256(f"account-ip:{client_ip}:{identifier.lower()}".encode()).hexdigest()
    address = hashlib.sha256(f"ip:{client_ip}".encode()).hexdigest()
    return account, address


def audit(
    db: AsyncSession,
    action: str,
    actor_id: int | None = None,
    target_id: int | None = None,
    subject: str | None = None,
    *,
    resource_type: AuditResourceType | None = None,
    resource_id: str | None = None,
) -> None:
    """在当前事务中记录不包含明文凭据的审计事件。"""
    db.add(
        AuditEvent(
            action=action,
            actor_id=actor_id,
            target_id=target_id,
            subject_hash=hashlib.sha256(subject.encode()).hexdigest() if subject else None,
            ip=current_client_ip.get(),
            request_id=current_request_id.get(),
            resource_type=resource_type,
            resource_id=resource_id,
        ),
    )


async def find_login_user(db: AsyncSession, identifier: str) -> Admin | None:
    """按用户名或邮箱查找未删除用户。"""
    value = identifier.strip().lower()
    return (await db.scalars(select(Admin).where(or_(func.lower(Admin.username) == value, func.lower(Admin.mail) == value), Admin.is_deleted == 0))).first()


async def ensure_unique_identity(db: AsyncSession, *, username: str | None = None, mail: str | None = None, exclude_id: int | None = None) -> None:
    """检查用户名和邮箱未被其他有效用户使用。"""
    values = [value.lower() for value in (username, mail) if value]
    for value in values:
        query = select(Admin.id).where(or_(func.lower(Admin.username) == value, func.lower(Admin.mail) == value), Admin.is_deleted == 0)
        if exclude_id is not None:
            query = query.where(Admin.id != exclude_id)
        if (await db.scalar(query)) is not None:
            raise CustomException(status_code=409, custom_code=10003, detail="用户名或邮箱已被使用")


async def check_login_limit(db: AsyncSession, identifier: str, client_ip: str) -> None:
    """检查账号及来源地址是否处于登录限制期。"""
    now = utc_now()
    for attempt_id in login_attempt_ids(identifier, client_ip):
        attempt = await db.get(AuthAttempt, attempt_id)
        if attempt and attempt.locked_until and attempt.locked_until > now:
            raise CustomException(status_code=429, custom_code=429, detail="登录尝试过多，请稍后重试")


async def record_login_failure(db: AsyncSession, identifier: str, client_ip: str) -> None:
    """累计账号及来源地址的登录失败次数并记录审计事件。"""
    now = utc_now()
    table = AuthAttempt.__table__
    for attempt_id in login_attempt_ids(identifier, client_ip):
        values = {
            "id": attempt_id,
            "failures": 0,
            "window_started_at": now,
        }
        dialect = db.bind.dialect.name
        if dialect == "postgresql":
            statement = postgres_insert(table).values(**values).on_conflict_do_nothing(index_elements=[table.c.id])
        elif dialect == "mysql":
            statement = mysql_insert(table).values(**values).on_duplicate_key_update(failures=table.c.failures)
        else:
            statement = sqlite_insert(table).values(**values).on_conflict_do_nothing(index_elements=[table.c.id])
        await db.execute(statement)
        attempt = await db.get(AuthAttempt, attempt_id, with_for_update=True, populate_existing=True)
        if now - attempt.window_started_at >= timedelta(minutes=15):
            attempt.failures = 0
            attempt.window_started_at = now
            attempt.locked_until = None
        attempt.failures += 1
        if attempt.failures >= 5:
            attempt.locked_until = now + timedelta(minutes=15)
    audit(db, "auth.login_failed", subject=identifier.lower())
    await db.commit()


async def clear_login_limit(db: AsyncSession, identifier: str, client_ip: str) -> None:
    """登录成功后清除账号及来源地址的失败计数。"""
    ids = login_attempt_ids(identifier, client_ip)
    await db.execute(update(AuthAttempt).where(AuthAttempt.id.in_(ids)).values(failures=0, locked_until=None))


async def create_session(db: AsyncSession, admin: Admin) -> tuple[AuthSession, str]:
    """在当前事务中创建会话并返回一次性可见的刷新令牌。"""
    token, token_hash = new_refresh_token()
    session = AuthSession(id=str(uuid4()), admin_id=admin.id, refresh_hash=token_hash, expires_at=utc_now() + timedelta(days=REFRESH_DAYS))
    db.add(session)
    return session, f"{session.id}.{token}"


async def rotate_session(db: AsyncSession, refresh_token: str) -> tuple[Admin, AuthSession, str | None]:
    """轮换当前令牌，协调短时间内的并发刷新，并对确认失效的会话保留审计。"""
    session_id, sep, secret = refresh_token.partition(".")
    if not sep or len(session_id) != 36 or not secret:
        raise unauthorized()
    presented_hash = hashlib.sha256(secret.encode()).hexdigest()
    while True:
        now = utc_now()
        session = await db.get(AuthSession, session_id)
        if session is None or session.revoked_at is not None or session.expires_at <= now:
            raise unauthorized()
        admin = await db.get(Admin, session.admin_id)
        if admin is None or admin.status != 1 or admin.is_deleted != 0:
            raise unauthorized()
        in_grace = session.rotated_at is not None and now - session.rotated_at < REFRESH_ROTATION_GRACE
        current = compare_digest(session.refresh_hash, presented_hash)
        if in_grace and current:
            return admin, session, None
        if in_grace and session.previous_refresh_hash and compare_digest(session.previous_refresh_hash, presented_hash):
            raise CustomException(status_code=409, custom_code=409, detail="会话令牌刚刚轮换，请使用最近收到的刷新令牌重试")

        query = (
            update(AuthSession)
            .where(
                AuthSession.id == session_id,
                AuthSession.refresh_hash == session.refresh_hash,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
            )
            .execution_options(synchronize_session=False)
        )
        if current:
            new_secret, new_hash = new_refresh_token()
            result = await db.execute(query.values(refresh_hash=new_hash, previous_refresh_hash=presented_hash, rotated_at=now))
            if result.rowcount != 1:
                await db.rollback()
                continue
            audit(db, "auth.refresh", actor_id=admin.id, target_id=admin.id)
            await db.commit()
            return admin, session, f"{session_id}.{new_secret}"

        result = await db.execute(query.values(revoked_at=now))
        if result.rowcount != 1:
            await db.rollback()
            continue
        audit(db, "auth.refresh_reuse", target_id=admin.id, subject=session_id, resource_type=AuditResourceType.AUTH_SESSION, resource_id=session_id)
        await db.commit()
        raise unauthorized()


async def revoke_sessions(db: AsyncSession, admin: Admin) -> None:
    """递增令牌版本并撤销用户的所有活动会话。"""
    admin.token_version += 1
    await db.execute(update(AuthSession).where(AuthSession.admin_id == admin.id, AuthSession.revoked_at.is_(None)).values(revoked_at=utc_now()))


def set_user_password(admin: Admin, password: str) -> None:
    """校验原始密码并保存其哈希值。"""
    validate_password(password)
    admin.password = hash_password(password)


def check_user_password(admin: Admin | None, password: str) -> bool:
    """核对用户密码；无用户或无效哈希均返回失败。"""
    if len(password.encode()) > 72:
        return False
    try:
        matched = verify_password(password, admin.password if admin and admin.password else DUMMY_PASSWORD_HASH)
        return bool(admin and admin.password and matched)
    except (TypeError, ValueError):
        verify_password(password, DUMMY_PASSWORD_HASH)
        return False
