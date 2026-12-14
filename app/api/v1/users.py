# @Time    : 2026-12-14 12:00:00
# @Author  : yangyuexiong
# @File    : users.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import require_admin_session
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.users.user import UserCreateIn, UserResetPasswordIn, UserUpdateIn
from app.services.users import user_service

router = APIRouter(prefix="/users", tags=["用户管理"])


@router.get("", summary="分页查询团队成员列表")
async def get_users(
    q: str | None = Query(default=None, description="按用户名、昵称、邮箱、部门或职位搜索"),
    is_enabled: bool | None = Query(default=None, description="按启用状态筛选（true=正常，false=禁用）"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(require_admin_session),
    db: AsyncSession = Depends(get_db_session),
):
    """仅限平台管理员人工会话分页查询未删除用户列表。"""
    return api_response(
        data=await user_service.list_users(
            db,
            q=q,
            is_enabled=is_enabled,
            page=page,
            page_size=page_size,
            actor=admin,
        )
    )


@router.post("", summary="创建团队成员账号")
async def post_user(
    payload: UserCreateIn,
    admin: Admin = Depends(require_admin_session),
    db: AsyncSession = Depends(get_db_session),
):
    """仅限平台管理员人工会话新增团队成员账号。"""
    return api_response(http_code=201, code=201, data=await user_service.create_user(db, payload, actor=admin))


@router.put("/{user_id}", summary="更新团队成员资料或启停状态")
async def put_user(
    user_id: int,
    payload: UserUpdateIn,
    admin: Admin = Depends(require_admin_session),
    db: AsyncSession = Depends(get_db_session),
):
    """仅限平台管理员人工会话编辑成员信息或启用/禁用账号。"""
    return api_response(data=await user_service.update_user(db, user_id, payload, actor=admin))


@router.post("/{user_id}/reset-password", summary="重置团队成员密码")
async def post_reset_user_password(
    user_id: int,
    payload: UserResetPasswordIn,
    admin: Admin = Depends(require_admin_session),
    db: AsyncSession = Depends(get_db_session),
):
    """仅限平台管理员人工会话重置成员密码并即时踢出旧会话。"""
    return api_response(
        data=await user_service.reset_user_password(db, user_id, payload, actor=admin),
        message="密码已重置，该账号活跃会话已全部失效",
    )


@router.delete("/{user_id}", summary="删除团队成员账号")
async def delete_user(
    user_id: int,
    admin: Admin = Depends(require_admin_session),
    db: AsyncSession = Depends(get_db_session),
):
    """仅限平台管理员人工会话逻辑删除成员账号并吊销其令牌与 API Key。"""
    await user_service.delete_user(db, user_id, actor=admin)
    return api_response(code=204)
