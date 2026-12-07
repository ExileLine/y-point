# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 16:55:55
# @Author  : yangyuexiong
# @File    : personal_api_keys.py

from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import PERSONAL_API_KEY_PREFIX, get_current_admin, new_refresh_token
from app.db.session import get_db_session
from app.models.identity.admin import Admin
from app.models.base import shanghai_now
from app.models.identity.personal_api_key import PersonalApiKey
from app.schemas.identity.personal_api_key import (
    PersonalApiKeyCreate,
    PersonalApiKeyIssued,
    PersonalApiKeyIssuedResponse,
    PersonalApiKeyListResponse,
    PersonalApiKeyOut,
    PersonalApiKeyPage,
)
from app.services.identity.identity import audit

router = APIRouter(prefix="/auth/api-keys", tags=["个人 API Key"])


@router.post("", summary="签发个人 API Key", status_code=201, response_model=PersonalApiKeyIssuedResponse)
async def issue_key(body: PersonalApiKeyCreate, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅接收登录令牌，签发用于会话与 Run 的机器凭据。"""
    secret, digest = new_refresh_token(prefix=PERSONAL_API_KEY_PREFIX)
    key = PersonalApiKey(
        id=str(uuid4()),
        owner_id=actor.id,
        name=body.name,
        digest=digest,
        token_version=actor.token_version,
        expires_at=shanghai_now(naive=True) + timedelta(days=body.expires_in_days),
    )
    db.add(key)
    audit(db, "auth.api_key_issued", actor_id=actor.id, resource_id=key.id)
    await db.flush()
    result = PersonalApiKeyIssued(key=secret, **PersonalApiKeyOut.model_validate(key).model_dump())
    await db.commit()
    response = api_response(http_code=201, code=201, data=result.model_dump(mode="json"), datetime_format=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("", summary="列出本人签发的个人 API Key", response_model=PersonalApiKeyListResponse)
async def list_keys(
    page: int = Query(default=1, ge=1, le=10000, description="页码"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """分页读取同一账号的 Key 元数据。"""
    query = select(PersonalApiKey).where(PersonalApiKey.owner_id == actor.id).order_by(PersonalApiKey.create_time.desc(), PersonalApiKey.id.desc())
    keys = await db.scalars(query.offset((page - 1) * 50).limit(51))
    items = keys.all()
    data = PersonalApiKeyPage(items=[PersonalApiKeyOut.model_validate(key) for key in items[:50]], has_more=len(items) > 50)
    response = api_response(data=data.model_dump(mode="json"), datetime_format=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.delete("/{key_id}", summary="吊销本人的个人 API Key")
async def revoke_key(key_id: UUID, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """按所有权和当前状态幂等吊销 Key。"""
    scope = (PersonalApiKey.id == str(key_id), PersonalApiKey.owner_id == actor.id)
    changed = await db.execute(update(PersonalApiKey).where(*scope, PersonalApiKey.revoked_at.is_(None)).values(revoked_at=shanghai_now(naive=True)))
    if changed.rowcount:
        audit(db, "auth.api_key_revoked", actor_id=actor.id, resource_id=str(key_id))
        await db.commit()
    elif await db.scalar(select(PersonalApiKey.id).where(*scope)) is None:
        raise CustomException(status_code=404, custom_code=10002, detail="API Key 不存在")
    return api_response()
