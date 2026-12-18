# @Time    : 2026-12-18 15:52:00
# @Author  : yangyuexiong
# @File    : public_shares.py

"""免登录公开只读分享路由（严格校验令牌、有效期、撤销状态与快照范围）。"""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.db.session import get_db_session
from app.services.runs.artifact_preview_service import build_artifact_download_response, build_artifact_preview
from app.services.sessions import share_service

router = APIRouter(prefix="/public/shares", tags=["公开只读分享"])


@router.get("/{share_token}", summary="免登录查看只读分享会话")
async def get_public_share(
    share_token: str,
    db: AsyncSession = Depends(get_db_session),
):
    """按分享令牌返回脱敏后的只读会话内容、消息列表与关联产物清单。"""
    return api_response(data=await share_service.get_public_share_detail(db, share_token))


@router.get("/{share_token}/artifacts/{artifact_uid}/preview", summary="免登录预览分享会话内的产物")
async def preview_public_share_artifact(
    share_token: str,
    artifact_uid: str,
    db: AsyncSession = Depends(get_db_session),
):
    """校验分享令牌及快照范围后返回产物在线结构化预览数据。"""
    art = await share_service.get_public_share_artifact(db, share_token, artifact_uid)
    return api_response(data=build_artifact_preview(art))


@router.get("/{share_token}/artifacts/{artifact_uid}/download", summary="免登录下载分享会话内的产物")
async def download_public_share_artifact(
    share_token: str,
    artifact_uid: str,
    db: AsyncSession = Depends(get_db_session),
):
    """校验分享令牌及快照范围后返回带安全头的产物原始内容。"""
    art = await share_service.get_public_share_artifact(db, share_token, artifact_uid)
    return build_artifact_download_response(art)
