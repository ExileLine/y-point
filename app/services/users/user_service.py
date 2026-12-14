# @Time    : 2026-12-14 12:00:00
# @Author  : yangyuexiong
# @File    : user_service.py

"""平台管理员专属团队成员管理服务（复用 yp_admin 表，零数据库迁移）。"""

from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import LoginType
from app.core.permissions import is_admin_disabled, is_platform_admin, require_platform_admin
from app.core.security import Token
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.auth.api_key import ApiKey
from app.models.base import build_deleted_code
from app.schemas.users.user import UserCreateIn, UserResetPasswordIn, UserUpdateIn


def _clean_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _serialize_user(row: Admin) -> dict[str, Any]:
    """序列化团队成员信息（严格屏蔽 password 字段）。"""
    disabled = is_admin_disabled(row)
    return {
        "id": row.id,
        "username": row.username or "",
        "nickname": row.nickname,
        "mail": row.mail,
        "phone": row.phone,
        "department": row.department,
        "position": row.position,
        "login_type": str(row.login_type or LoginType.many),
        "is_enabled": not disabled,
        "status": 0 if disabled else 1,
        "is_admin": is_platform_admin(row),
        "remark": row.remark,
        "create_time": row.create_time.strftime("%Y-%m-%d %H:%M:%S") if row.create_time else None,
        "update_time": row.update_time.strftime("%Y-%m-%d %H:%M:%S") if row.update_time else None,
    }


def _validate_password_bytes(raw_password: str) -> None:
    if len(raw_password.encode("utf-8")) > 72:
        raise CustomException(status_code=400, detail="密码长度不能超过 72 字节", custom_code=10005)


async def list_users(
    db: AsyncSession,
    *,
    q: str | None = None,
    is_enabled: bool | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询未删除用户列表（仅限平台管理员）。"""
    require_platform_admin(actor, action_desc="查看用户列表")
    stmt = select(Admin).where(Admin.is_deleted == 0)
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                Admin.username.ilike(pat),
                Admin.nickname.ilike(pat),
                Admin.mail.ilike(pat),
                Admin.department.ilike(pat),
                Admin.position.ilike(pat),
            )
        )
    if is_enabled is False:
        stmt = stmt.where(Admin.status == 0)
    elif is_enabled is True:
        stmt = stmt.where(or_(Admin.status.is_(None), Admin.status != 0))
    stmt = stmt.order_by(Admin.id.asc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    return build_page_result([_serialize_user(r) for r in rows], total=total, page=safe_page, page_size=safe_size)


async def create_user(db: AsyncSession, payload: UserCreateIn, *, actor: Admin) -> dict[str, Any]:
    """创建新团队成员账号（仅限平台管理员）。"""
    require_platform_admin(actor, action_desc="创建用户")
    username = payload.username.strip()
    _validate_password_bytes(payload.password)

    dup = (
        await db.execute(
            select(Admin).where(
                func.lower(Admin.username) == username.lower(),
                Admin.is_deleted == 0,
            )
        )
    ).scalars().first()
    if dup:
        raise CustomException(status_code=400, detail=f"用户名 {username} 已存在", custom_code=10003)

    item = Admin(
        username=username,
        password="",
        nickname=_clean_optional_str(payload.nickname) or username,
        mail=_clean_optional_str(payload.mail),
        phone=_clean_optional_str(payload.phone),
        department=_clean_optional_str(payload.department),
        position=_clean_optional_str(payload.position),
        login_type=payload.login_type.value,
        is_tourist=1,
        status=1,
        is_deleted=0,
        creator=(actor.username or "")[:32] or None,
        creator_id=actor.id,
        remark=_clean_optional_str(payload.remark),
    )
    try:
        await item.set_password(payload.password)
    except ValueError as exc:
        raise CustomException(status_code=400, detail=str(exc), custom_code=10005) from exc
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return _serialize_user(item)


async def update_user(db: AsyncSession, user_id: int, payload: UserUpdateIn, *, actor: Admin) -> dict[str, Any]:
    """编辑成员资料或启停状态；禁用时立即吊销会话令牌与 API Key。"""
    require_platform_admin(actor, action_desc="编辑用户")
    target = (await db.execute(select(Admin).where(Admin.id == user_id, Admin.is_deleted == 0))).scalars().first()
    if not target:
        raise CustomException(status_code=404, detail="用户不存在", custom_code=10002)

    data = payload.model_dump(exclude_unset=True)
    disabling = data.get("is_enabled") is False
    if disabling:
        if int(target.id) == int(actor.id):
            raise CustomException(status_code=400, detail="不能禁用当前登录账号", custom_code=10005)
        if is_platform_admin(target):
            raise CustomException(status_code=400, detail="不能禁用平台超级管理员账号", custom_code=10005)

    for field in ("nickname", "mail", "phone", "department", "position", "remark"):
        if field in data:
            setattr(target, field, _clean_optional_str(data[field]))
    if "login_type" in data and data["login_type"] is not None:
        val = data["login_type"]
        target.login_type = val.value if hasattr(val, "value") else str(val)

    if "is_enabled" in data and data["is_enabled"] is not None:
        if data["is_enabled"]:
            target.status = 1
        else:
            target.status = 0
            await db.execute(
                update(ApiKey)
                .where(ApiKey.owner_id == target.id, ApiKey.is_deleted == 0)
                .values(is_enabled=False)
            )

    target.modifier = (actor.username or "")[:32] or None
    target.modifier_id = actor.id
    await db.commit()
    await db.refresh(target)

    if disabling:
        await Token().revoke_tokens(f"admin:{target.id}:")

    return _serialize_user(target)


async def reset_user_password(db: AsyncSession, user_id: int, payload: UserResetPasswordIn, *, actor: Admin) -> dict[str, Any]:
    """重置指定成员密码，并立即吊销其全部既有活跃会话令牌。"""
    require_platform_admin(actor, action_desc="重置用户密码")
    _validate_password_bytes(payload.new_password)

    target = (await db.execute(select(Admin).where(Admin.id == user_id, Admin.is_deleted == 0))).scalars().first()
    if not target:
        raise CustomException(status_code=404, detail="用户不存在", custom_code=10002)

    try:
        await target.set_password(payload.new_password)
    except ValueError as exc:
        raise CustomException(status_code=400, detail=str(exc), custom_code=10005) from exc
    target.modifier = (actor.username or "")[:32] or None
    target.modifier_id = actor.id
    await db.commit()
    await db.refresh(target)

    await Token().revoke_tokens(f"admin:{target.id}:")
    return _serialize_user(target)


async def delete_user(db: AsyncSession, user_id: int, *, actor: Admin) -> None:
    """逻辑删除成员账号（释放原用户名、停用并删除 API Key、即时吊销全部会话令牌）。"""
    require_platform_admin(actor, action_desc="删除用户")
    target = (await db.execute(select(Admin).where(Admin.id == user_id, Admin.is_deleted == 0))).scalars().first()
    if not target:
        raise CustomException(status_code=404, detail="用户不存在", custom_code=10002)
    if int(target.id) == int(actor.id):
        raise CustomException(status_code=400, detail="不能删除当前登录账号", custom_code=10005)
    if is_platform_admin(target):
        raise CustomException(status_code=400, detail="不能删除平台超级管理员账号", custom_code=10005)

    target.username = build_deleted_code(target.username, target.id, max_len=128)
    target.is_deleted = 1
    target.status = 0
    target.modifier = (actor.username or "")[:32] or None
    target.modifier_id = actor.id

    await db.execute(
        update(ApiKey)
        .where(ApiKey.owner_id == target.id, ApiKey.is_deleted == 0)
        .values(is_enabled=False, is_deleted=1)
    )
    await db.commit()
    await Token().revoke_tokens(f"admin:{target.id}:")
