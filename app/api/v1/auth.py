# -*- coding: utf-8 -*-
# @Time    : 2026-10-21 16:46:46
# @Author  : yangyuexiong
# @File    : auth.py

import hashlib
from hmac import compare_digest

from fastapi import APIRouter, Depends, Request
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import ACCESS_TOKEN_SECONDS, BROWSER_ACCESS_TOKEN_SECONDS, REFRESH_DAYS
from app.core.security import get_current_admin, make_access_token, new_refresh_token, unauthorized, utc_now
from app.db.session import get_db_session
from app.models.admin import Admin
from app.models.auth_session import AuthSession
from app.schemas.auth import LoginIn, PasswordChangeIn, ProfileUpdateIn, RefreshIn, TokenOut, UserOut
from app.services.identity import (
    audit,
    check_login_limit,
    check_user_password,
    clear_login_limit,
    create_session,
    ensure_unique_identity,
    find_login_user,
    record_login_failure,
    revoke_sessions,
    set_user_password,
)


router = APIRouter(prefix="/auth", tags=["auth"])
BROWSER_REFRESH_COOKIE = "yp_browser_refresh"
BROWSER_COOKIE_PATH = "/api/v1/auth"


def require_browser_origin(request: Request) -> None:
    """浏览器 Cookie 入口只接受同源 POST 与应用专用请求头。"""
    origin = request.headers.get("origin", "")
    expected = f"{request.url.scheme}://{request.url.netloc}"
    if (
        request.headers.get("x-yp-browser") != "1"
        or origin.lower() != expected.lower()
        or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
    ):
        raise CustomException(status_code=403, custom_code=403, detail="浏览器会话请求来源无效")


def browser_token_response(admin: Admin, session_id: str):
    """只返回短期访问令牌，禁止缓存浏览器认证响应。"""
    response = api_response(data=dict(
        access_token=make_access_token(admin, session_id, expires_in=BROWSER_ACCESS_TOKEN_SECONDS),
        session_id=session_id,
        expires_in=BROWSER_ACCESS_TOKEN_SECONDS,
        token_type="bearer",
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


async def browser_session(db: AsyncSession, request: Request) -> AuthSession | None:
    """通过 HttpOnly Cookie 复核当前浏览器的有效会话。"""
    session_id, sep, secret = request.cookies.get(BROWSER_REFRESH_COOKIE, "").partition(".")
    if not sep or not session_id or len(session_id) != 36 or not secret:
        return None
    session = await db.get(AuthSession, session_id)
    if session is None or session.revoked_at is not None or session.expires_at <= utc_now():
        return None
    digest = hashlib.sha256(secret.encode()).hexdigest()
    return session if compare_digest(session.refresh_hash, digest) else None


@router.post("/login", summary="用户登录")
async def login(body: LoginIn, request: Request, db: AsyncSession = Depends(get_db_session)):
    """校验密码，创建登录会话并返回访问与刷新令牌。"""
    browser = request.headers.get("x-yp-browser") is not None
    if browser:
        require_browser_origin(request)
    identifier = body.identifier.strip().lower()
    client_ip = request.client.host if request.client else "unknown"
    await check_login_limit(db, identifier, client_ip)
    admin = await find_login_user(db, identifier)
    if not admin or admin.status != 1 or not check_user_password(admin, body.password):
        await record_login_failure(db, identifier, client_ip)
        raise CustomException(status_code=401, custom_code=401, detail="用户名或密码错误")
    await clear_login_limit(db, identifier, client_ip)
    if browser and (prior := await browser_session(db, request)) is not None:
        prior.revoked_at = utc_now()
    admin.last_login_at = utc_now()
    session, refresh_token = await create_session(db, admin)
    audit(db, "auth.login", actor_id=admin.id, target_id=admin.id)
    await db.commit()
    if browser:
        response = browser_token_response(admin, session.id)
        response.set_cookie(
            BROWSER_REFRESH_COOKIE,
            refresh_token,
            max_age=REFRESH_DAYS * 86400,
            path=BROWSER_COOKIE_PATH,
            secure=request.url.scheme == "https",
            httponly=True,
            samesite="strict",
        )
        return response
    data = TokenOut(access_token=make_access_token(admin, session.id), refresh_token=refresh_token, expires_in=ACCESS_TOKEN_SECONDS)
    return api_response(data=data.model_dump())


@router.post("/browser/refresh", summary="恢复浏览器登录会话")
async def refresh_browser(request: Request, db: AsyncSession = Depends(get_db_session)):
    """用长期会话 Cookie 签发短期访问令牌，并允许多个标签页并发恢复。"""
    require_browser_origin(request)
    session = await browser_session(db, request)
    if session is None:
        raise unauthorized()
    admin = await db.get(Admin, session.admin_id)
    if admin is None or admin.status != 1 or admin.is_deleted != 0:
        raise unauthorized()
    return browser_token_response(admin, session.id)


@router.post("/browser/logout", summary="撤销浏览器登录会话")
async def logout_browser(request: Request, db: AsyncSession = Depends(get_db_session)):
    """撤销 Cookie 关联的当前会话，访问令牌已过期时也可退出。"""
    require_browser_origin(request)
    session = await browser_session(db, request)
    if session is not None:
        session.revoked_at = utc_now()
        audit(db, "auth.logout", actor_id=session.admin_id, target_id=session.admin_id)
        await db.commit()
    response = api_response(message="退出成功")
    response.delete_cookie(BROWSER_REFRESH_COOKIE, path=BROWSER_COOKIE_PATH, secure=request.url.scheme == "https", httponly=True, samesite="strict")
    return response


@router.post("/refresh", summary="刷新登录令牌")
async def refresh(body: RefreshIn, db: AsyncSession = Depends(get_db_session)):
    """原子轮换刷新令牌并签发新的访问令牌。"""
    session_id, sep, secret = body.refresh_token.partition(".")
    if not sep or not session_id or not secret:
        raise unauthorized()
    session = await db.get(AuthSession, session_id)
    if not session or session.revoked_at or session.expires_at <= utc_now():
        raise unauthorized()
    admin = await db.get(Admin, session.admin_id)
    if not admin or admin.status != 1 or admin.is_deleted != 0:
        raise unauthorized()
    presented_hash = hashlib.sha256(secret.encode()).hexdigest()
    new_secret, new_hash = new_refresh_token()
    result = await db.execute(
        update(AuthSession)
        .where(
            AuthSession.id == session_id,
            AuthSession.refresh_hash == presented_hash,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > utc_now(),
        )
        .values(refresh_hash=new_hash),
    )
    if result.rowcount != 1:
        await db.rollback()
        raise unauthorized()
    audit(db, "auth.refresh", actor_id=admin.id, target_id=admin.id)
    await db.commit()
    data = TokenOut(access_token=make_access_token(admin, session_id), refresh_token=f"{session_id}.{new_secret}", expires_in=ACCESS_TOKEN_SECONDS)
    return api_response(data=data.model_dump())


@router.post("/logout", summary="退出登录")
async def logout(request: Request, admin: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """撤销当前访问令牌所属的登录会话。"""
    await db.execute(update(AuthSession).where(AuthSession.id == request.state.auth_session_id, AuthSession.admin_id == admin.id).values(revoked_at=utc_now()))
    audit(db, "auth.logout", actor_id=admin.id, target_id=admin.id)
    await db.commit()
    return api_response(message="退出成功")


@router.get("/me", summary="获取当前用户信息")
async def me(admin: Admin = Depends(get_current_admin)):
    """返回当前登录用户的非敏感资料。"""
    return api_response(data=UserOut.model_validate(admin).model_dump(mode="json"), datetime_format=False)


@router.put("/me", summary="修改当前用户资料")
async def update_me(body: ProfileUpdateIn, admin: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """更新当前用户昵称或邮箱并记录审计事件。"""
    fields = body.model_fields_set
    if "mail" in fields:
        mail = str(body.mail).lower() if body.mail else None
        await ensure_unique_identity(db, mail=mail, exclude_id=admin.id)
        admin.mail = mail
    if "nickname" in fields:
        admin.nickname = body.nickname
    audit(db, "user.profile_updated", actor_id=admin.id, target_id=admin.id)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise CustomException(status_code=409, custom_code=10003, detail="用户名或邮箱已被使用") from None
    await db.refresh(admin)
    return api_response(data=UserOut.model_validate(admin).model_dump(mode="json"), datetime_format=False)


@router.post("/password", summary="修改当前用户密码")
async def change_password(body: PasswordChangeIn, admin: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """核对旧密码，更新密码并撤销该用户的全部会话。"""
    if not check_user_password(admin, body.current_password):
        raise CustomException(status_code=400, custom_code=10005, detail="当前密码错误")
    set_user_password(admin, body.new_password)
    await revoke_sessions(db, admin)
    audit(db, "auth.password_changed", actor_id=admin.id, target_id=admin.id)
    await db.commit()
    return api_response(message="密码修改成功")
