# @Time    : 2026-12-14 11:30:00
# @Author  : yangyuexiong
# @File    : permissions.py

"""多租户资源归属与平台管理员权限校验工具。"""

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.models.admin import Admin


def is_admin_disabled(user: Admin | None) -> bool:
    """判断账号是否处于禁用状态（通用 status 列：0=禁用，其余/默认 1=正常）。"""
    return user is not None and user.status is not None and int(user.status) == 0


def is_platform_admin(user: Admin | None) -> bool:
    """判断当前用户是否为平台超级管理员（user 为 None 表示系统内部调用）。"""
    if user is None:
        return True
    conf = get_config()
    allowed = {str(u).strip().lower() for u in (conf.SUPERADMIN_USERNAMES or ["admin"]) if str(u).strip()}
    if not allowed:
        allowed = {"admin"}
    return (user.username or "").strip().lower() in allowed


def require_platform_admin(user: Admin | None, *, action_desc: str = "该管理操作") -> None:
    """要求当前用户必须是平台超级管理员，否则返回 403。"""
    if not is_platform_admin(user):
        raise CustomException(status_code=403, detail=f"仅平台管理员可执行{action_desc}", custom_code=403)


def assert_owner_or_admin(
    user: Admin | None,
    owner_id: int | None,
    *,
    resource_name: str = "资源",
    allow_shared_none: bool = False,
) -> None:
    """校验当前用户为资源所有者或平台管理员（只读共享资源可开启 allow_shared_none）。"""
    if is_platform_admin(user):
        return
    if user is not None and owner_id is not None and int(owner_id) == int(user.id):
        return
    if allow_shared_none and owner_id is None:
        return
    raise CustomException(status_code=403, detail=f"无权操作该{resource_name}", custom_code=403)


def can_manage_resource(user: Admin | None, owner_id: int | None) -> bool:
    """判断当前用户是否对指定资源拥有编辑/删除等管理权限。"""
    if is_platform_admin(user):
        return True
    return user is not None and owner_id is not None and int(owner_id) == int(user.id)


def resolve_resource_owner_id(
    actor: Admin | None,
    default_owner_id: int,
    is_shared: bool | None,
) -> int | None:
    """按 is_shared 语义解析落库 owner_id（仅平台管理员允许设为 None 表示团队共享）。"""
    if is_shared:
        require_platform_admin(actor, action_desc="设置资源为团队共享")
        return None
    if actor is not None:
        return int(actor.id)
    return default_owner_id
