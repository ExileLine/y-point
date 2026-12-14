# @Time    : 2026-12-11 17:10:00
# @Author  : yangyuexiong
# @File    : attachments.py

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.services.attachments import attachment_service, document_indexer

router = APIRouter(prefix="/attachments", tags=["附件与多模态"])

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


class AttachmentOcrIn(BaseModel):
    """触发 PDF 扫描页视觉 OCR 识别入参。"""

    start_page: int = Field(default=1, ge=1, description="起始页码（从 1 开始）")
    end_page: int = Field(default=5, ge=1, description="结束页码（单次最多 10 页）")


@router.post("", summary="上传对话附件或图片")
async def upload_attachment(
    file: UploadFile = File(..., description="上传的文件或图片"),
    session_uid: str | None = Form(default=None, description="可选所属会话 UID"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """上传对话附件或图片，自动完成文档文本解析并返回元数据。"""
    data = await attachment_service.upload_attachment(db, owner_id=admin.id, file=file, session_uid=session_uid)
    return api_response(http_code=201, code=201, data=data, message="上传成功")


@router.get("/{attachment_uid}/content", summary="授权查看或下载附件内容")
async def get_attachment_content(
    attachment_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """校验归属权限后返回附件或图片原始内容（兼容中文文件名与浏览器内联预览）。"""
    att = await attachment_service.get_attachment_for_user(db, admin.id, attachment_uid)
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
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.get("/{attachment_uid}/outline", summary="获取文档附件目录索引与解析状态")
async def get_attachment_outline(
    attachment_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回文档附件的章节/分段目录索引、页数、扫描页列表与解析状态。"""
    att = await attachment_service.get_attachment_for_user(db, admin.id, attachment_uid)
    data = document_indexer.get_attachment_outline(att)
    return api_response(data=data)


@router.post("/{attachment_uid}/ocr", summary="对扫描 PDF 指定页码执行视觉 OCR 识别")
async def trigger_attachment_ocr(
    attachment_uid: str,
    payload: AttachmentOcrIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将扫描 PDF 指定页码渲染为图像并通过平台视觉模型执行 OCR，合并写回索引。"""
    att = await attachment_service.get_attachment_for_user(db, admin.id, attachment_uid)
    ocr_res = await document_indexer.ocr_pdf_attachment_pages(
        db,
        att,
        start_page=payload.start_page,
        end_page=payload.end_page,
        max_pages=10,
    )
    return api_response(
        data={
            **ocr_res,
            "attachment": attachment_service.serialize_attachment(att),
            "outline": document_indexer.get_attachment_outline(att),
        },
        message="OCR 识别完成",
    )


@router.delete("/{attachment_uid}", summary="删除已上传附件")
async def delete_attachment(
    attachment_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除指定附件并清理磁盘源文件。"""
    await attachment_service.delete_attachment(db, admin.id, attachment_uid)
    return api_response(code=204)
