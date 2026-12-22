# @Time    : 2026-12-11 17:08:00
# @Author  : yangyuexiong
# @File    : attachment_service.py

import asyncio
import hashlib
import mimetypes
from pathlib import Path
from typing import Any

from fastapi import UploadFile
import shortuuid
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.models.base import shanghai_now
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.services.attachments.document_indexer import (
    cleanup_attachment_sidecars,
    parse_document_structured,
    read_attachment_index,
    write_attachment_sidecars,
)

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_UPLOAD_ROOT = _PROJECT_ROOT / "storage" / "uploads"

_MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB

_IMAGE_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

_TEXT_DOC_EXTS = {
    ".txt",
    ".md",
    ".markdown",
    ".json",
    ".csv",
    ".tsv",
    ".yaml",
    ".yml",
    ".xml",
    ".html",
    ".htm",
    ".log",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".sql",
    ".sh",
    ".go",
    ".rs",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".css",
    ".ini",
    ".toml",
    ".conf",
    ".env",
}
_DOC_EXTS = _TEXT_DOC_EXTS | {".pdf", ".docx", ".pptx", ".xlsx"}
_EXT_TO_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".json": "application/json",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".log": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".xml": "application/xml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".css": "text/css",
    ".js": "text/plain",
    ".jsx": "text/plain",
    ".ts": "text/plain",
    ".tsx": "text/plain",
}


def _safe_filename(raw_name: str | None, fallback: str) -> str:
    """清洗上传文件名，去除路径分隔符与控制字符。"""
    name = (raw_name or "").replace("\\", "/").split("/")[-1]
    name = name.replace("\r", "").replace("\n", "").replace("\x00", "").strip()
    return name[:200] if name else fallback


def _detect_kind_and_mime(filename: str, content_type: str | None) -> tuple[str, str, str]:
    """根据文件名与 Content-Type 判定附件类别（image/file）、规范化 MIME 与安全扩展名。"""
    ext = Path(filename).suffix.lower()
    raw_mime = (content_type or "").split(";", 1)[0].strip().lower()

    if raw_mime in _IMAGE_MIME_TO_EXT or ext in _IMAGE_EXTS:
        mime = raw_mime if raw_mime in _IMAGE_MIME_TO_EXT else (mimetypes.guess_type(filename)[0] or "image/png")
        if mime == "image/jpg":
            mime = "image/jpeg"
        safe_ext = _IMAGE_MIME_TO_EXT.get(mime) or (ext if ext in _IMAGE_EXTS else ".png")
        return "image", mime, safe_ext

    if ext in _DOC_EXTS:
        safe_mime = _EXT_TO_MIME.get(ext, "text/plain")
        return "file", safe_mime, ext

    if raw_mime.startswith("text/") or raw_mime in {
        "application/json",
        "application/pdf",
        "application/xml",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }:
        safe_mime = "text/plain" if raw_mime in {"text/html", "application/xhtml+xml", "text/javascript"} else (raw_mime or "text/plain")
        return "file", safe_mime, ".txt"

    raise CustomException(
        status_code=400,
        detail=(
            f"暂不支持该文件类型（{ext or raw_mime or '未知'}），目前支持常见图片（PNG/JPG/WebP/GIF）"
            "及文档/表格/幻灯片/代码（TXT/MD/JSON/CSV/TSV/HTML/PDF/DOCX/PPTX/XLSX/源码）"
        ),
        custom_code=10005,
    )


def extract_document_text(raw_bytes: bytes, filename: str, mime_type: str) -> tuple[str | None, str]:
    """解析文档正文并返回 (db_preview_text, parse_status)。"""
    parsed = parse_document_structured(raw_bytes, filename, mime_type)
    return parsed["db_preview_text"], str(parsed["parse_status"])


def serialize_attachment(att: Attachment) -> dict[str, Any]:
    """序列化附件元数据供前端展示与消息 parts_json 复用。"""
    base: dict[str, Any] = {
        "attachment_uid": att.attachment_uid,
        "session_uid": att.session_uid,
        "message_uid": att.message_uid,
        "kind": att.kind,
        "filename": att.filename,
        "mime_type": att.mime_type,
        "size_bytes": att.size_bytes,
        "extracted_chars": att.extracted_chars,
        "parse_status": att.parse_status,
        "content_url": f"/api/v1/attachments/{att.attachment_uid}/content",
        "create_time": att.create_time.strftime("%Y-%m-%d %H:%M:%S") if att.create_time else None,
    }
    if att.kind == "file":
        idx = read_attachment_index(att)
        scanned_pages = list(idx.get("scanned_pages") or [])
        ocr_pages = list(idx.get("ocr_pages") or [])
        base.update(
            {
                "page_count": int(idx.get("page_count") or 0),
                "section_count": int(idx.get("section_count") or len(idx.get("sections") or [])),
                "is_long_document": bool(idx.get("is_long_document")),
                "is_scanned_pdf": bool(idx.get("is_scanned_pdf")),
                "scanned_page_count": len(scanned_pages),
                "ocr_page_count": len(ocr_pages),
                "truncated": bool(idx.get("truncated")),
            }
        )
    return base


def _resolve_disk_path(storage_rel_path: str) -> Path:
    """将相对存储路径安全解析为绝对磁盘路径，防止路径穿越。"""
    target = (_UPLOAD_ROOT / storage_rel_path).resolve()
    root = _UPLOAD_ROOT.resolve()
    if root not in target.parents and target != root:
        raise CustomException(status_code=400, detail="非法附件存储路径", custom_code=10005)
    return target


def _persist_and_parse_attachment_sync(
    disk_path: Path,
    raw_bytes: bytes,
    kind: str,
    filename: str,
    mime_type: str,
) -> tuple[str | None, int, str]:
    """在工作线程中执行附件落盘、重型文档结构化解析及 sidecar 索引写入，避免阻塞 asyncio 事件循环。"""
    disk_path.parent.mkdir(parents=True, exist_ok=True)
    disk_path.write_bytes(raw_bytes)
    if kind != "file":
        return None, 0, "image_ready"
    parsed = parse_document_structured(raw_bytes, filename, mime_type)
    extracted_text = parsed["db_preview_text"]
    total_chars = int(parsed["total_chars"] or 0)
    parse_status = str(parsed["parse_status"])
    write_attachment_sidecars(disk_path, str(parsed["full_text"] or ""), parsed["index"])
    return extracted_text, total_chars, parse_status


async def upload_attachment(
    db: AsyncSession,
    *,
    owner_id: int,
    file: UploadFile,
    session_uid: str | None = None,
) -> dict[str, Any]:
    """校验并持久化上传的文件或图片，文档自动在线程池中非阻塞解析正文。"""
    raw_bytes = await file.read()
    if not raw_bytes:
        raise CustomException(status_code=400, detail="上传文件内容不能为空", custom_code=10001)

    att_uid = f"att_{shortuuid.uuid()[:16]}"
    filename = _safe_filename(file.filename, fallback=f"{att_uid}.bin")
    kind, mime_type, safe_ext = _detect_kind_and_mime(filename, file.content_type)

    max_file_bytes = max(15, int(get_config().ATTACHMENT_MAX_FILE_MB or 50)) * 1024 * 1024
    limit = _MAX_IMAGE_BYTES if kind == "image" else max_file_bytes
    if len(raw_bytes) > limit:
        mb = limit // (1024 * 1024)
        raise CustomException(status_code=400, detail=f"文件体积超过上限（最大 {mb} MB）", custom_code=10005)

    date_dir = shanghai_now(naive=True).strftime("%Y-%m-%d")
    rel_path = f"{date_dir}/{att_uid}{safe_ext}"
    disk_path = _resolve_disk_path(rel_path)

    extracted_text, total_chars, parse_status = await asyncio.to_thread(
        _persist_and_parse_attachment_sync,
        disk_path,
        raw_bytes,
        kind,
        filename,
        mime_type,
    )

    item = Attachment(
        attachment_uid=att_uid,
        owner_id=owner_id,
        session_uid=(session_uid or "").strip() or None,
        kind=kind,
        filename=filename,
        mime_type=mime_type,
        size_bytes=len(raw_bytes),
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
        storage_rel_path=rel_path,
        extracted_text=extracted_text,
        extracted_chars=total_chars,
        parse_status=parse_status,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return serialize_attachment(item)


async def get_attachment_for_user(db: AsyncSession, owner_id: int, attachment_uid: str) -> Attachment:
    """校验附件存在及用户归属权限。"""
    item = (
        await db.execute(
            select(Attachment).where(
                Attachment.attachment_uid == attachment_uid,
                Attachment.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="附件不存在", custom_code=10002)
    if item.owner_id != owner_id:
        raise CustomException(status_code=403, detail="无权访问该附件", custom_code=403)
    return item


def resolve_attachment_disk_path(att: Attachment) -> Path | None:
    """安全解析已持久化附件的本地磁盘路径；路径非法或文件不存在时返回 None。"""
    try:
        disk_path = _resolve_disk_path(att.storage_rel_path)
    except CustomException:
        return None
    return disk_path if disk_path.is_file() else None


def read_attachment_bytes(att: Attachment) -> bytes:
    """读取已持久化附件的原始二进制内容。"""
    disk_path = _resolve_disk_path(att.storage_rel_path)
    if not disk_path.exists():
        raise CustomException(status_code=404, detail="附件源文件不存在或已被清理", custom_code=10002)
    return disk_path.read_bytes()


async def delete_attachment(db: AsyncSession, owner_id: int, attachment_uid: str) -> None:
    """逻辑删除附件并尝试清理本地磁盘文件。"""
    item = await get_attachment_for_user(db, owner_id, attachment_uid)
    item.is_deleted = 1
    await db.commit()
    try:
        disk_path = _resolve_disk_path(item.storage_rel_path)
        if disk_path.exists():
            disk_path.unlink()
        cleanup_attachment_sidecars(disk_path)
    except Exception:
        pass


def _is_cancelled_supplement_parts(parts_json: Any) -> bool:
    """判断消息 parts_json 是否属于已被撤回或取消的动态补充上下文。"""
    if not isinstance(parts_json, list):
        return False
    return any(
        isinstance(part, dict)
        and part.get("type") == "context_supplement"
        and part.get("status") == "cancelled"
        for part in parts_json
    )


async def load_session_file_attachments(
    db: AsyncSession,
    session_uid: str,
    *,
    limit: int = 20,
) -> list[Attachment]:
    """加载指定会话下已正式发送及从父分支继承的文档类附件（自动过滤未发送草稿与已撤回补充附件）。"""
    clean_sess = (session_uid or "").strip()
    if not clean_sess:
        return []
    safe_limit = max(1, min(limit, 50))
    raw_pairs = (
        await db.execute(
            select(Attachment, SessionMessage.parts_json)
            .join(SessionMessage, SessionMessage.message_uid == Attachment.message_uid)
            .where(
                Attachment.session_uid == clean_sess,
                Attachment.kind == "file",
                Attachment.is_deleted == 0,
                Attachment.message_uid.is_not(None),
                SessionMessage.session_uid == clean_sess,
                SessionMessage.is_deleted == 0,
            )
            .order_by(Attachment.id.desc())
            .limit(safe_limit * 2)
        )
    ).all()
    result: list[Attachment] = []
    for att_row, msg_parts in raw_pairs:
        if _is_cancelled_supplement_parts(msg_parts):
            continue
        result.append(att_row)
        if len(result) >= safe_limit:
            break
    seen_uids = {a.attachment_uid for a in result}

    sess_row = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == clean_sess,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    forked_uids = [
        str(u).strip()
        for u in ((sess_row.metadata_json or {}).get("forked_attachment_uids") or [])
        if str(u).strip() and str(u).strip() not in seen_uids
    ] if sess_row else []
    if forked_uids and len(result) < safe_limit:
        extra_rows = (
            await db.execute(
                select(Attachment).where(
                    Attachment.attachment_uid.in_(forked_uids),
                    Attachment.owner_id == sess_row.user_id,
                    Attachment.kind == "file",
                    Attachment.is_deleted == 0,
                )
            )
        ).scalars().all()
        by_uid = {a.attachment_uid: a for a in extra_rows}
        for uid in forked_uids:
            if uid in by_uid and len(result) < safe_limit:
                result.append(by_uid[uid])
                seen_uids.add(uid)
    return result


async def load_attachments_for_user(
    db: AsyncSession,
    owner_id: int,
    attachment_uids: list[str],
) -> list[Attachment]:
    """按输入顺序批量加载并校验归属的附件列表。"""
    clean_uids = [str(u).strip() for u in (attachment_uids or []) if str(u).strip()]
    if not clean_uids:
        return []
    rows = (
        await db.execute(
            select(Attachment).where(
                Attachment.attachment_uid.in_(clean_uids),
                Attachment.owner_id == owner_id,
                Attachment.is_deleted == 0,
            )
        )
    ).scalars().all()
    by_uid = {r.attachment_uid: r for r in rows}
    return [by_uid[u] for u in clean_uids if u in by_uid]
