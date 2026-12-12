# @Time    : 2026-12-10 16:18:00
# @Author  : yangyuexiong
# @File    : auth.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.enums import Environment
from app.core.response import api_response
from app.core.security import check_admin_existence, get_token_header, require_admin_session
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.auth import ApiKeyCreateIn, LoginIn
from app.services.auth.auth_service import (
    create_api_key,
    list_api_keys,
    login_admin,
    logout_admin,
    revoke_api_key,
)

router = APIRouter(prefix="/auth", tags=["认证"])


@router.post("/login", summary="管理员登录")
async def login(payload: LoginIn, db: AsyncSession = Depends(get_db_session)):
    """校验用户名和密码，签发访问令牌并同步写入 HttpOnly 会话 Cookie。"""
    data = await login_admin(db, payload)
    conf = get_config()
    resp = api_response(data=data)
    resp.set_cookie(
        key=conf.AUTH_COOKIE_NAME,
        value=data["token"],
        max_age=int(conf.AUTH_TOKEN_TTL_SECONDS),
        httponly=True,
        samesite="lax",
        secure=bool(conf.AUTH_COOKIE_SECURE or conf.ENV_NAME in {Environment.PRODUCTION, Environment.STAGING}),
        path="/",
    )
    return resp


@router.post("/logout", summary="退出登录")
async def logout(user_info: dict = Depends(get_token_header)):
    """注销当前访问令牌并清除 HttpOnly 会话 Cookie。"""
    await logout_admin(user_info.get("_token"))
    conf = get_config()
    resp = api_response(message="已退出登录")
    resp.delete_cookie(key=conf.AUTH_COOKIE_NAME, path="/")
    return resp


@router.get("/me", summary="获取当前登录用户信息")
async def get_me(admin: Admin = Depends(check_admin_existence)):
    """返回当前认证管理员的基本资料。"""
    return api_response(
        data={
            "id": admin.id,
            "username": admin.username or "",
            "nickname": admin.nickname,
            "mail": admin.mail,
        }
    )


@router.get("/api-keys", summary="分页查询程序调用 API Key 列表")
async def get_api_keys(
    q: str | None = Query(default=None, description="按密钥名称或前缀搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(require_admin_session),
    db: AsyncSession = Depends(get_db_session),
):
    """仅限人工会话分页查看当前名下程序调用 API Key（仅展示脱敏前缀）。"""
    return api_response(data=await list_api_keys(db, admin.id, q=q, page=page, page_size=page_size))


@router.post("/api-keys", summary="创建程序调用 API Key")
async def post_api_key(
    payload: ApiKeyCreateIn,
    admin: Admin = Depends(require_admin_session),
    db: AsyncSession = Depends(get_db_session),
):
    """仅限人工会话创建新的程序调用 API Key，明文仅本次返回。"""
    return api_response(http_code=201, code=201, data=await create_api_key(db, admin.id, payload))


@router.delete("/api-keys/{key_uid}", summary="吊销程序调用 API Key")
async def delete_api_key(
    key_uid: str,
    admin: Admin = Depends(require_admin_session),
    db: AsyncSession = Depends(get_db_session),
):
    """仅限人工会话吊销指定的程序调用 API Key。"""
    await revoke_api_key(db, admin.id, key_uid)
    return api_response(code=204)
