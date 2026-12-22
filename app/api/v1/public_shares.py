# @Time    : 2026-12-18 15:52:00
# @Author  : yangyuexiong
# @File    : public_shares.py

"""免登录公开只读分享路由（严格校验令牌、有效期、撤销状态与快照范围）。"""

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.db.session import get_db_session
from app.services.attachments import attachment_service
from app.services.runs.artifact_preview_service import build_artifact_download_response, build_artifact_preview
from app.services.sessions import share_service

router = APIRouter(prefix="/public/shares", tags=["公开只读分享"])

_ACTIVE_MIME_TYPES = {
    "text/html",
    "application/xhtml+xml",
    "image/svg+xml",
    "application/xml",
    "text/xml",
    "text/javascript",
    "application/javascript",
}
_ACTIVE_EXTS = {".html", ".htm", ".svg", ".xml", ".xhtml", ".js", ".mjs"}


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
    public_dl_url = f"/api/v1/public/shares/{share_token}/artifacts/{art.artifact_uid}/download"
    return api_response(data=build_artifact_preview(art, download_url_override=public_dl_url))


@router.get("/{share_token}/artifacts/{artifact_uid}/download", summary="免登录下载分享会话内的产物")
async def download_public_share_artifact(
    share_token: str,
    artifact_uid: str,
    db: AsyncSession = Depends(get_db_session),
):
    """校验分享令牌及快照范围后返回带安全头的产物原始内容。"""
    art = await share_service.get_public_share_artifact(db, share_token, artifact_uid)
    return build_artifact_download_response(art)


@router.get("/{share_token}/attachments/{attachment_uid}/content", summary="免登录查看分享会话内公开的附件")
async def get_public_share_attachment_content(
    share_token: str,
    attachment_uid: str,
    db: AsyncSession = Depends(get_db_session),
):
    """校验分享开关与快照范围后安全返回用户上传附件或图片。"""
    att = await share_service.get_public_share_attachment(db, share_token, attachment_uid)
    raw_bytes = attachment_service.read_attachment_bytes(att)
    clean_name = att.filename.replace("\r", "").replace("\n", "").replace('"', "").strip() or att.attachment_uid
    ascii_fallback = clean_name.encode("ascii", "ignore").decode("ascii").strip() or f"{att.attachment_uid}.bin"
    encoded_name = quote(clean_name, safe="")
    media_type = att.mime_type or "application/octet-stream"
    base_mime = media_type.split(";", 1)[0].strip().lower()
    is_active = base_mime in _ACTIVE_MIME_TYPES or Path(clean_name).suffix.lower() in _ACTIVE_EXTS
    disposition = "attachment" if is_active else "inline"
    return Response(
        content=raw_bytes,
        media_type=media_type,
        headers={
            "Content-Disposition": f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_name}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Cache-Control": "public, max-age=600",
        },
    )
