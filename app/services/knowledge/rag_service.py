# @Time    : 2026-12-11 17:26:00
# @Author  : yangyuexiong
# @File    : rag_service.py

import asyncio
from collections import Counter
import hashlib
import math
import os
import re
from typing import Any

from fastapi import UploadFile
import httpx
from loguru import logger
import shortuuid
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import KnowledgeBaseState, KnowledgeRetrievalMode, ModelProviderType
from app.core.permissions import assert_owner_or_admin
from app.core.security import decrypt_secret
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.knowledge.kb_chunk import KbChunk
from app.models.knowledge.kb_document import KbDocument
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.llm.model_config import ModelConfig
from app.models.llm.model_provider import ModelProvider
from app.services.attachments import document_indexer
from app.services.knowledge.pgvector_store import (
    clear_chunk_vectors_pgvector,
    search_chunks_keyword_pg,
    search_chunks_pgvector,
    sync_chunk_vectors_pgvector,
)

_EN_TOKEN_RE = re.compile(r"[a-z0-9_+#.-]{2,}")
_ZH_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_H1_RE = re.compile(r"(?m)^\s*#\s+(.+?)\s*$")
_SUB_HEADING_RE = re.compile(r"(?m)^\s*#{2,4}\s+(.+?)\s*$")
_PLAIN_SECTION_RE = re.compile(r"^\s*(?:第[一二三四五六七八九十百0-9]+[章节条部分]|[一二三四五六七八九十]+[、.]|\d+(?:\.\d+)*[、.\s])\s*\S+")


def extract_doc_title(text: str, filename: str) -> str:
    """优先从正文提取首个 Markdown 一级标题，否则返回去扩展名的文件名。"""
    m = _H1_RE.search(text or "")
    if m:
        title = m.group(1).strip().strip("*`_ ")
        if title:
            return title[:120]
    stem, _ = os.path.splitext((filename or "").strip())
    return (stem or filename or "未命名文档")[:120]


def extract_section_title_from_chunk(chunk_text: str) -> str:
    """从切片正文提取首个小节标题（## / ### / #### 或常见章节编号行）。"""
    if not chunk_text:
        return ""
    m = _SUB_HEADING_RE.search(chunk_text)
    if m:
        return m.group(1).strip().strip("*`_ ")[:120]
    for line in chunk_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if len(stripped) <= 40 and _PLAIN_SECTION_RE.match(stripped):
            return stripped.strip("*`_ ")[:120]
        break
    return ""


def _estimate_tokens(text: str) -> int:
    """中英混合文本轻量 Token 估算。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(round(cjk * 0.68 + other * 0.25)))


def _tokenize_bilingual(text: str) -> list[str]:
    """中英双语分词（英文词元 + 中文 2-gram/3-gram）。"""
    if not text:
        return []
    lower = text.lower()
    tokens: list[str] = []
    tokens.extend(_EN_TOKEN_RE.findall(lower))
    for block in _ZH_BLOCK_RE.findall(text):
        length = len(block)
        for n in (2, 3):
            if length < n:
                continue
            for idx in range(length - n + 1):
                tokens.append(block[idx : idx + n])
    return tokens


def chunk_document_text(text: str, *, chunk_size: int = 650, chunk_overlap: int = 100) -> list[str]:
    """按段落/标题边界合并并滑窗切分文档正文，兼顾语义完整与召回粒度。"""
    clean = (text or "").replace("\r\n", "\n").strip()
    if not clean:
        return []

    chunk_size = max(120, min(int(chunk_size), 4000))
    chunk_overlap = max(0, min(int(chunk_overlap), chunk_size // 2))

    raw_blocks = [b.strip() for b in re.split(r"\n{2,}", clean) if b.strip()]
    chunks: list[str] = []
    buf = ""

    def _flush_long_block(block: str) -> None:
        step = max(1, chunk_size - chunk_overlap)
        start = 0
        while start < len(block):
            piece = block[start : start + chunk_size].strip()
            if piece:
                chunks.append(piece)
            if start + chunk_size >= len(block):
                break
            start += step

    for block in raw_blocks:
        if len(block) > chunk_size:
            if buf:
                chunks.append(buf)
                buf = ""
            _flush_long_block(block)
            continue

        candidate = f"{buf}\n\n{block}" if buf else block
        if len(candidate) <= chunk_size:
            buf = candidate
        else:
            if buf:
                chunks.append(buf)
            tail = buf[-chunk_overlap:].strip() if (buf and chunk_overlap > 0) else ""
            buf = f"{tail}\n\n{block}".strip() if tail and len(tail) + len(block) + 2 <= chunk_size else block

    if buf:
        chunks.append(buf)
    return chunks


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """计算两个向量的余弦相似度，归一化到 [0, 1]。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    cos = dot / (math.sqrt(na) * math.sqrt(nb))
    return max(0.0, min(1.0, cos))


async def embed_texts(
    db: AsyncSession,
    embedding_model_uid: str | None,
    texts: list[str],
    *,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> list[list[float]] | None:
    """调用 OpenAI 兼容 /embeddings 接口（兼容本地 Ollama）批量生成文本向量；未配置或失败时返回 None 降级。"""
    if not embedding_model_uid or not texts:
        return None

    model = (
        await db.execute(
            select(ModelConfig).where(
                ModelConfig.model_uid == embedding_model_uid,
                ModelConfig.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not model:
        logger.warning(f"未找到 Embedding 模型配置: model_uid={embedding_model_uid}")
        return None

    provider = (
        await db.execute(
            select(ModelProvider).where(
                ModelProvider.provider_uid == model.provider_uid,
                ModelProvider.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not provider:
        logger.warning(f"未找到 Embedding 所属供应商: provider_uid={model.provider_uid}")
        return None

    api_key = decrypt_secret(provider.api_key_encrypted)
    base_url = (provider.base_url or "").strip().rstrip("/")
    if not base_url:
        if provider.provider_type == ModelProviderType.OPENAI:
            base_url = "https://api.openai.com/v1"
        elif provider.provider_type == ModelProviderType.DEEPSEEK:
            base_url = "https://api.deepseek.com/v1"
        else:
            logger.warning(f"Embedding 供应商未配置 base_url: provider_uid={provider.provider_uid}")
            return None

    url = f"{base_url}/embeddings"
    headers: dict[str, str] = {str(k): str(v) for k, v in (provider.extra_headers_json or {}).items()}
    if api_key:
        headers.setdefault("Authorization", f"Bearer {api_key}")

    timeout = float(max(min(int(provider.timeout_seconds or 60), 180), 10))
    all_vectors: list[list[float]] = []
    batch_size = 32

    try:
        client_kwargs: dict[str, Any] = {"timeout": timeout}
        if http_transport is not None:
            client_kwargs["transport"] = http_transport
        async with httpx.AsyncClient(**client_kwargs) as client:
            for start in range(0, len(texts), batch_size):
                batch = texts[start : start + batch_size]
                resp = await client.post(
                    url,
                    headers=headers,
                    json={"model": model.model_code, "input": batch},
                )
                if resp.status_code >= 400:
                    logger.warning(f"Embedding 接口返回异常 HTTP {resp.status_code}: url={url}, body={resp.text[:200]}")
                    return None
                payload = resp.json()
                data_list = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(data_list, list) or len(data_list) != len(batch):
                    logger.warning(f"Embedding 响应条目数不匹配: expected={len(batch)}, url={url}")
                    return None
                data_list_sorted = sorted(data_list, key=lambda x: int(x.get("index", 0)))
                for item in data_list_sorted:
                    vec = item.get("embedding")
                    if not isinstance(vec, list) or not vec:
                        return None
                    all_vectors.append([float(v) for v in vec])
        return all_vectors
    except Exception as exc:
        logger.warning(f"调用 Embedding 模型失败（已降级为关键词检索）: model={model.model_code}, err={type(exc).__name__}: {exc}")
        return None


def _serialize_doc(doc: KbDocument) -> dict[str, Any]:
    """序列化知识库文档记录。"""
    return {
        "doc_uid": doc.doc_uid,
        "kb_uid": doc.kb_uid,
        "filename": doc.filename,
        "mime_type": doc.mime_type,
        "size_bytes": doc.size_bytes,
        "chunk_count": doc.chunk_count,
        "char_count": doc.char_count,
        "state": doc.state,
        "error_message": doc.error_message,
        "embedding_model_uid": doc.embedding_model_uid,
        "create_time": doc.create_time.strftime("%Y-%m-%d %H:%M:%S") if doc.create_time else None,
    }


async def _refresh_kb_stats(db: AsyncSession, kb: KnowledgeBase) -> None:
    """重算知识库文档数与索引就绪状态。"""
    doc_cnt = (
        await db.execute(
            select(func.count(KbDocument.id)).where(
                KbDocument.kb_uid == kb.kb_uid,
                KbDocument.is_deleted == 0,
            )
        )
    ).scalar() or 0
    kb.document_count = int(doc_cnt)
    kb.state = KnowledgeBaseState.READY if kb.document_count > 0 else KnowledgeBaseState.EMPTY


async def list_kb_documents(
    db: AsyncSession,
    kb_uid: str,
    *,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询指定知识库下未删除文档，并附带分块向量维度。"""
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid == kb_uid, KnowledgeBase.is_deleted == 0))).scalars().first()
    if not kb:
        raise CustomException(status_code=404, detail="知识库不存在", custom_code=10002)
    assert_owner_or_admin(actor, kb.owner_id, resource_name="知识库", allow_shared_none=True)
    stmt = select(KbDocument).where(KbDocument.kb_uid == kb_uid, KbDocument.is_deleted == 0)
    keyword = (q or "").strip()
    if keyword:
        stmt = stmt.where(KbDocument.filename.ilike(f"%{keyword}%"))
    stmt = stmt.order_by(KbDocument.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    doc_uids = [r.doc_uid for r in rows]
    dim_map: dict[str, int] = {}
    if doc_uids:
        dim_rows = (
            await db.execute(
                select(KbChunk.doc_uid, func.max(KbChunk.embedding_dim))
                .where(KbChunk.kb_uid == kb_uid, KbChunk.doc_uid.in_(doc_uids), KbChunk.is_deleted == 0)
                .group_by(KbChunk.doc_uid)
            )
        ).all()
        dim_map = {str(r[0]): int(r[1] or 0) for r in dim_rows}
    result: list[dict[str, Any]] = []
    for r in rows:
        item = _serialize_doc(r)
        item["embedding_dim"] = dim_map.get(r.doc_uid, 0)
        result.append(item)
    return build_page_result(result, total=total, page=safe_page, page_size=safe_size)


async def upload_kb_document(
    db: AsyncSession,
    *,
    kb_uid: str,
    owner_id: int,
    file: UploadFile,
    chunk_size: int = 650,
    chunk_overlap: int = 100,
    enable_ocr: bool = False,
    ocr_max_pages: int = 10,
    http_transport: httpx.AsyncBaseTransport | None = None,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """上传知识库文档：多格式结构化解析（最高 50 MB / 50 万字，支持可选扫描件 OCR）→ 切片 → 向量化。"""
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid == kb_uid, KnowledgeBase.is_deleted == 0))).scalars().first()
    if not kb:
        raise CustomException(status_code=404, detail="知识库不存在", custom_code=10002)
    assert_owner_or_admin(actor, kb.owner_id, resource_name="知识库")

    raw_bytes = await file.read()
    if not raw_bytes:
        raise CustomException(status_code=400, detail="上传文档内容不能为空", custom_code=10001)
    max_mb = max(15, int(get_config().ATTACHMENT_MAX_FILE_MB or 50))
    if len(raw_bytes) > max_mb * 1024 * 1024:
        raise CustomException(status_code=400, detail=f"文档体积超过上限（最大 {max_mb} MB）", custom_code=10005)

    filename = (file.filename or "document.txt").replace("\\", "/").split("/")[-1].strip()[:200] or "document.txt"
    mime_type = (file.content_type or "text/plain").split(";", 1)[0].strip().lower()
    parsed = await asyncio.to_thread(document_indexer.parse_document_structured, raw_bytes, filename, mime_type)
    parse_status = str(parsed.get("parse_status") or "failed")
    idx_meta = parsed.get("index") or {}
    scanned_pages = list(idx_meta.get("scanned_pages") or [])
    extracted = str(parsed.get("full_text") or "").strip()
    ocr_pages_count = 0

    orig_parse_status = parse_status
    if parse_status in {"needs_ocr", "partial_ocr"} and scanned_pages:
        if enable_ocr:
            ocr_map = await document_indexer.ocr_pdf_bytes_pages(
                db,
                raw_bytes,
                page_numbers=scanned_pages,
                max_pages=max(1, min(int(ocr_max_pages or 10), 20)),
            )
            has_ocr_text = any(bool(v.strip()) for v in ocr_map.values())
            if orig_parse_status == "needs_ocr" and not has_ocr_text:
                raise CustomException(
                    status_code=400,
                    detail=f"「{filename}」扫描件 OCR 未识别到任何有效文字，请检查 PDF 清晰度或视觉模型配置",
                    custom_code=10005,
                )
            ocr_pages_count = len(ocr_map)
            pages_meta = list(idx_meta.get("pages") or [])
            page_blocks: dict[int, str] = {}
            for p in pages_meta:
                pno = int(p["page"])
                page_blocks[pno] = extracted[int(p["start_char"]) : int(p["end_char"])]
            for pno, ocr_txt in ocr_map.items():
                page_blocks[pno] = f"[第 {pno} 页（OCR）]\n{ocr_txt}" if ocr_txt else f"[第 {pno} 页（OCR 无文字）]"
            total_pages = int(idx_meta.get("page_count") or len(page_blocks))
            extracted = "\n\n".join(page_blocks.get(i, f"[第 {i} 页]") for i in range(1, total_pages + 1)).strip()
            parse_status = "ocr_parsed" if ocr_pages_count >= len(scanned_pages) else "partial_ocr"
        elif parse_status == "needs_ocr":
            raise CustomException(
                status_code=400,
                detail=f"「{filename}」为扫描件 PDF（检测到 {len(scanned_pages)} 页纯图像），请勾选「扫描件 OCR」开关后重新上传",
                custom_code=10005,
            )

    if not extracted:
        raise CustomException(
            status_code=400,
            detail=f"未能从「{filename}」提取有效文本（status={parse_status}），支持 TXT/MD/HTML/CSV/TSV/DOCX/PPTX/XLSX/PDF",
            custom_code=10005,
        )

    pieces = await asyncio.to_thread(chunk_document_text, extracted, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    if not pieces:
        raise CustomException(status_code=400, detail="文档切片结果为空", custom_code=10005)

    vectors = await embed_texts(db, kb.embedding_model_uid, pieces, http_transport=http_transport)
    used_embedding_uid = kb.embedding_model_uid if vectors is not None else None

    doc_uid = f"doc_{shortuuid.uuid()[:16]}"
    doc = KbDocument(
        doc_uid=doc_uid,
        kb_uid=kb_uid,
        filename=filename,
        mime_type=mime_type,
        size_bytes=len(raw_bytes),
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
        chunk_count=len(pieces),
        char_count=len(extracted),
        state="ready",
        error_message=None if (vectors is not None or not kb.embedding_model_uid) else "Embedding 服务暂不可用，已回退为关键词索引",
        embedding_model_uid=used_embedding_uid,
        owner_id=owner_id,
    )
    db.add(doc)

    doc_title = extract_doc_title(extracted, filename)
    last_section = ""
    chunk_vectors: list[tuple[str, list[float]]] = []
    for idx, content in enumerate(pieces):
        vec = vectors[idx] if vectors is not None else None
        sec = extract_section_title_from_chunk(content)
        if sec:
            last_section = sec
        chunk_uid = f"chk_{shortuuid.uuid()[:16]}"
        if vec:
            chunk_vectors.append((chunk_uid, vec))
        db.add(
            KbChunk(
                chunk_uid=chunk_uid,
                kb_uid=kb_uid,
                doc_uid=doc_uid,
                chunk_index=idx,
                content_text=content,
                char_count=len(content),
                token_estimate=_estimate_tokens(content),
                embedding_json=vec,
                embedding_dim=len(vec) if vec else 0,
                metadata_json={
                    "filename": filename,
                    "chunk_index": idx,
                    "doc_title": doc_title,
                    "section_title": last_section,
                },
            )
        )

    await db.flush()
    if chunk_vectors:
        await sync_chunk_vectors_pgvector(db, chunk_vectors)
    await _refresh_kb_stats(db, kb)
    await db.commit()
    await db.refresh(doc)
    res = _serialize_doc(doc)
    res["embedded"] = vectors is not None
    res["embedding_dim"] = len(vectors[0]) if vectors else 0
    res["parse_status"] = parse_status
    res["page_count"] = int(idx_meta.get("page_count") or 0)
    res["ocr_pages_count"] = ocr_pages_count
    res["truncated"] = bool(idx_meta.get("truncated"))
    return res


async def list_document_chunks(
    db: AsyncSession,
    kb_uid: str,
    doc_uid: str,
    *,
    page: int = DEFAULT_PAGE,
    page_size: int = 50,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询指定文档的切片列表（不返回大体积原始向量数组，只返回维度信息）。"""
    if actor is not None:
        kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid == kb_uid, KnowledgeBase.is_deleted == 0))).scalars().first()
        if not kb:
            raise CustomException(status_code=404, detail="知识库不存在", custom_code=10002)
        assert_owner_or_admin(actor, kb.owner_id, resource_name="知识库", allow_shared_none=True)
    stmt = (
        select(KbChunk)
        .options(defer(KbChunk.embedding_json))
        .where(KbChunk.kb_uid == kb_uid, KbChunk.doc_uid == doc_uid, KbChunk.is_deleted == 0)
        .order_by(KbChunk.chunk_index.asc())
    )
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size, max_page_size=200)
    items = [
        {
            "chunk_uid": c.chunk_uid,
            "doc_uid": c.doc_uid,
            "kb_uid": c.kb_uid,
            "chunk_index": c.chunk_index,
            "content_text": c.content_text,
            "char_count": c.char_count,
            "token_estimate": c.token_estimate,
            "has_embedding": bool(c.embedding_dim and c.embedding_dim > 0),
            "embedding_dim": c.embedding_dim,
        }
        for c in rows
    ]
    return build_page_result(items, total=total, page=safe_page, page_size=safe_size)


async def delete_kb_document(db: AsyncSession, kb_uid: str, doc_uid: str, *, actor: Admin | None = None) -> None:
    """逻辑删除知识库文档及其全部切片，并刷新文档计数。"""
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid == kb_uid, KnowledgeBase.is_deleted == 0))).scalars().first()
    if not kb:
        raise CustomException(status_code=404, detail="知识库不存在", custom_code=10002)
    assert_owner_or_admin(actor, kb.owner_id, resource_name="知识库")
    doc = (
        await db.execute(
            select(KbDocument).where(KbDocument.kb_uid == kb_uid, KbDocument.doc_uid == doc_uid, KbDocument.is_deleted == 0)
        )
    ).scalars().first()
    if not doc:
        raise CustomException(status_code=404, detail="知识库文档不存在", custom_code=10002)

    doc.is_deleted = 1
    await db.execute(
        update(KbChunk)
        .where(KbChunk.kb_uid == kb_uid, KbChunk.doc_uid == doc_uid)
        .values(is_deleted=1, embedding_json=None, embedding_dim=0)
    )
    await clear_chunk_vectors_pgvector(db, kb_uid=kb_uid, doc_uid=doc_uid)
    await db.flush()
    await _refresh_kb_stats(db, kb)
    await db.commit()


async def reindex_knowledge_base(
    db: AsyncSession,
    kb_uid: str,
    *,
    http_transport: httpx.AsyncBaseTransport | None = None,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """使用知识库当前绑定的 Embedding 模型为所有切片重新生成向量。"""
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid == kb_uid, KnowledgeBase.is_deleted == 0))).scalars().first()
    if not kb:
        raise CustomException(status_code=404, detail="知识库不存在", custom_code=10002)
    assert_owner_or_admin(actor, kb.owner_id, resource_name="知识库")
    if not kb.embedding_model_uid:
        raise CustomException(status_code=400, detail="当前知识库尚未配置 Embedding 模型，请先在编辑弹窗中选择", custom_code=10005)

    chunks = (
        await db.execute(
            select(KbChunk)
            .where(KbChunk.kb_uid == kb_uid, KbChunk.is_deleted == 0)
            .order_by(KbChunk.doc_uid.asc(), KbChunk.chunk_index.asc())
        )
    ).scalars().all()
    if not chunks:
        return {"kb_uid": kb_uid, "reindexed_chunks": 0, "embedding_dim": 0, "ok": True, "message": "知识库暂无切片可重建"}

    vectors = await embed_texts(db, kb.embedding_model_uid, [c.content_text for c in chunks], http_transport=http_transport)
    if not vectors:
        raise CustomException(status_code=502, detail="调用 Embedding 模型生成向量失败，请检查供应商连通性", custom_code=10005)

    dim = len(vectors[0])
    chunk_vectors: list[tuple[str, list[float]]] = []
    for chunk, vec in zip(chunks, vectors):
        chunk.embedding_json = vec
        chunk.embedding_dim = len(vec)
        if vec:
            chunk_vectors.append((chunk.chunk_uid, vec))

    await db.execute(
        update(KbDocument)
        .where(KbDocument.kb_uid == kb_uid, KbDocument.is_deleted == 0)
        .values(embedding_model_uid=kb.embedding_model_uid, error_message=None, state="ready")
    )
    await db.flush()
    if chunk_vectors:
        await sync_chunk_vectors_pgvector(db, chunk_vectors)
    await db.commit()
    return {
        "kb_uid": kb_uid,
        "reindexed_chunks": len(chunks),
        "embedding_dim": dim,
        "ok": True,
        "message": f"已完成 {len(chunks)} 个切片的向量重建（维度 {dim}）",
    }


def _compute_bm25_scores(query_tokens: list[str], doc_token_lists: list[list[str]]) -> list[float]:
    """计算标准 BM25 分数并归一化到 [0, 1]。"""
    n_docs = len(doc_token_lists)
    if n_docs == 0 or not query_tokens:
        return [0.0] * n_docs

    k1 = 1.5
    b = 0.75
    avgdl = sum(len(toks) for toks in doc_token_lists) / max(n_docs, 1)
    q_unique = list(dict.fromkeys(query_tokens))

    df: dict[str, int] = {t: 0 for t in q_unique}
    tfs: list[Counter[str]] = []
    for toks in doc_token_lists:
        c = Counter(toks)
        tfs.append(c)
        for t in q_unique:
            if c.get(t, 0) > 0:
                df[t] += 1

    raw_scores: list[float] = []
    for idx, c in enumerate(tfs):
        dl = len(doc_token_lists[idx])
        score = 0.0
        for t in q_unique:
            freq = c.get(t, 0)
            if freq <= 0:
                continue
            idf = math.log((n_docs - df[t] + 0.5) / (df[t] + 0.5) + 1.0)
            denom = freq + k1 * (1.0 - b + b * (dl / max(avgdl, 1.0)))
            score += idf * (freq * (k1 + 1.0)) / max(denom, 1e-6)
        raw_scores.append(score)

    max_s = max(raw_scores) if raw_scores else 0.0
    if max_s <= 0.0:
        return [0.0] * n_docs
    return [min(1.0, s / max_s) for s in raw_scores]


async def retrieve_from_knowledge_bases(
    db: AsyncSession,
    *,
    kb_uids: list[str],
    query: str,
    top_k: int = 5,
    score_threshold: float = 0.0,
    retrieval_mode: str | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """跨一个或多个知识库执行混合（向量 + BM25）或关键词/语义召回。"""
    clean_query = (query or "").strip()
    default_mode = retrieval_mode or "hybrid"
    if not clean_query or not kb_uids:
        return {
            "query": clean_query,
            "mode": default_mode,
            "retrieval_mode": default_mode,
            "used_embedding": False,
            "used_vector": False,
            "vector_engine": "none",
            "warning": None,
            "hits": [],
        }

    kbs = (
        await db.execute(
            select(KnowledgeBase).where(
                KnowledgeBase.kb_uid.in_(kb_uids),
                KnowledgeBase.is_deleted == 0,
            )
        )
    ).scalars().all()
    if not kbs:
        return {
            "query": clean_query,
            "mode": default_mode,
            "retrieval_mode": default_mode,
            "used_embedding": False,
            "used_vector": False,
            "vector_engine": "none",
            "warning": None,
            "hits": [],
        }
    kb_map = {k.kb_uid: k for k in kbs}

    docs = (
        await db.execute(
            select(KbDocument).where(
                KbDocument.kb_uid.in_(list(kb_map.keys())),
                KbDocument.is_deleted == 0,
            )
        )
    ).scalars().all()
    doc_map = {d.doc_uid: d for d in docs}

    target_kb_uids = list(kb_map.keys())
    dim_rows = (
        await db.execute(
            select(KbChunk.kb_uid, KbChunk.embedding_dim, func.count(KbChunk.id))
            .where(KbChunk.kb_uid.in_(target_kb_uids), KbChunk.is_deleted == 0)
            .group_by(KbChunk.kb_uid, KbChunk.embedding_dim)
        )
    ).all()
    if not dim_rows:
        return {
            "query": clean_query,
            "mode": default_mode,
            "retrieval_mode": default_mode,
            "used_embedding": False,
            "used_vector": False,
            "vector_engine": "none",
            "warning": None,
            "hits": [],
        }

    dims_by_kb: dict[str, set[int]] = {}
    has_unembedded_kbs: set[str] = set()
    for kb_u, emb_dim, _cnt in dim_rows:
        kb_u_str = str(kb_u)
        dim_val = int(emb_dim or 0)
        if dim_val > 0:
            dims_by_kb.setdefault(kb_u_str, set()).add(dim_val)
        else:
            has_unembedded_kbs.add(kb_u_str)

    effective_mode = retrieval_mode or kbs[0].default_retrieval_mode or KnowledgeRetrievalMode.HYBRID
    query_tokens = _tokenize_bilingual(clean_query)

    # 按不同 embedding_model_uid 对查询文本向量化（避免多知识库维度冲突）
    query_vectors_by_model: dict[str, list[float]] = {}
    warnings: list[str] = []
    if effective_mode != KnowledgeRetrievalMode.KEYWORD:
        needed_model_uids = {
            kb_map[kb_u].embedding_model_uid
            for kb_u, dims in dims_by_kb.items()
            if dims and kb_map[kb_u].embedding_model_uid
        }
        for mdl_uid in needed_model_uids:
            if not mdl_uid:
                continue
            vecs = await embed_texts(db, mdl_uid, [clean_query], http_transport=http_transport)
            if vecs and vecs[0]:
                query_vectors_by_model[mdl_uid] = vecs[0]
        if needed_model_uids and not query_vectors_by_model:
            warnings.append("Embedding 向量服务暂不可用，已自动回退为中英双语关键词 BM25 召回")

    # 检测历史切片维度不一致或更换 Embedding 模型后尚未重建索引的漂移风险
    has_dim_or_model_mismatch = False
    for kb_u, kb_obj in kb_map.items():
        if not kb_obj.embedding_model_uid:
            continue
        q_vec = query_vectors_by_model.get(kb_obj.embedding_model_uid)
        kb_dims = dims_by_kb.get(kb_u, set())
        if q_vec and any(d != len(q_vec) for d in kb_dims):
            has_dim_or_model_mismatch = True
            break
    if not has_dim_or_model_mismatch and effective_mode != KnowledgeRetrievalMode.KEYWORD:
        for d_obj in docs:
            kb_obj = kb_map.get(d_obj.kb_uid)
            if kb_obj and kb_obj.embedding_model_uid and d_obj.embedding_model_uid != kb_obj.embedding_model_uid:
                has_dim_or_model_mismatch = True
                break
    if has_dim_or_model_mismatch:
        warnings.append("检测到知识库部分历史切片与当前向量模型不一致或维度不匹配，已自动兼容召回，建议前往知识库执行「重建向量索引」")

    used_embedding = bool(query_vectors_by_model)
    pg_scores_by_chunk: dict[str, float] = {}
    used_pgvector = False
    pg_covered_kbs: set[str] = set()
    vec_target_kbs: set[str] = set()
    if query_vectors_by_model:
        kbs_by_model: dict[str, list[str]] = {}
        for kb_uid_item, kb_obj in kb_map.items():
            if kb_obj.embedding_model_uid and kb_obj.embedding_model_uid in query_vectors_by_model:
                kbs_by_model.setdefault(kb_obj.embedding_model_uid, []).append(kb_uid_item)
                vec_target_kbs.add(kb_uid_item)
        for mdl_uid, q_vec in query_vectors_by_model.items():
            model_kbs = kbs_by_model.get(mdl_uid) or []
            if not model_kbs:
                continue
            pg_res = await search_chunks_pgvector(
                db,
                kb_uids=model_kbs,
                query_vec=q_vec,
                top_k=max(int(top_k) * 8, 60),
            )
            if pg_res is not None:
                used_pgvector = True
                pg_covered_kbs.update(model_kbs)
                pg_scores_by_chunk.update(pg_res)

    all_vec_kbs_pushed_down = bool(vec_target_kbs) and vec_target_kbs.issubset(pg_covered_kbs)
    need_python_embeddings = bool(query_vectors_by_model) and not all_vec_kbs_pushed_down

    chunks: list[KbChunk]
    if not need_python_embeddings:
        # 关键词模式、无向量模式或 PostgreSQL pgvector 全下推模式：严禁读取大体积 embedding_json 列
        kw_candidate_limit = max(int(top_k) * 16, 120)
        if all_vec_kbs_pushed_down:
            candidate_uids: set[str] = set(pg_scores_by_chunk.keys())
            needs_kw_candidates = (
                effective_mode == KnowledgeRetrievalMode.HYBRID
                or has_dim_or_model_mismatch
                or bool(has_unembedded_kbs)
                or len(pg_covered_kbs) < len(target_kb_uids)
            )
            if needs_kw_candidates:
                pg_kw_uids = await search_chunks_keyword_pg(
                    db,
                    kb_uids=target_kb_uids,
                    query_tokens=query_tokens,
                    limit=kw_candidate_limit,
                )
                if pg_kw_uids is not None:
                    candidate_uids.update(pg_kw_uids)
                    if candidate_uids:
                        chunks = list(
                            (
                                await db.execute(
                                    select(KbChunk)
                                    .options(defer(KbChunk.embedding_json))
                                    .where(
                                        KbChunk.chunk_uid.in_(list(candidate_uids)),
                                        KbChunk.is_deleted == 0,
                                    )
                                )
                            ).scalars().all()
                        )
                    else:
                        chunks = []
                else:
                    chunks = list(
                        (
                            await db.execute(
                                select(KbChunk)
                                .options(defer(KbChunk.embedding_json))
                                .where(
                                    KbChunk.kb_uid.in_(target_kb_uids),
                                    KbChunk.is_deleted == 0,
                                )
                            )
                        ).scalars().all()
                    )
            else:
                if candidate_uids:
                    chunks = list(
                        (
                            await db.execute(
                                select(KbChunk)
                                .options(defer(KbChunk.embedding_json))
                                .where(
                                    KbChunk.chunk_uid.in_(list(candidate_uids)),
                                    KbChunk.is_deleted == 0,
                                )
                            )
                        ).scalars().all()
                    )
                else:
                    chunks = []
        else:
            pg_kw_uids = await search_chunks_keyword_pg(
                db,
                kb_uids=target_kb_uids,
                query_tokens=query_tokens,
                limit=kw_candidate_limit,
            )
            if pg_kw_uids is not None:
                if pg_kw_uids:
                    chunks = list(
                        (
                            await db.execute(
                                select(KbChunk)
                                .options(defer(KbChunk.embedding_json))
                                .where(
                                    KbChunk.chunk_uid.in_(pg_kw_uids),
                                    KbChunk.is_deleted == 0,
                                )
                            )
                        ).scalars().all()
                    )
                else:
                    chunks = []
            else:
                chunks = list(
                    (
                        await db.execute(
                            select(KbChunk)
                            .options(defer(KbChunk.embedding_json))
                            .where(
                                KbChunk.kb_uid.in_(target_kb_uids),
                                KbChunk.is_deleted == 0,
                            )
                        )
                    ).scalars().all()
                )
    else:
        chunks = list(
            (
                await db.execute(
                    select(KbChunk).where(
                        KbChunk.kb_uid.in_(target_kb_uids),
                        KbChunk.is_deleted == 0,
                    )
                )
            ).scalars().all()
        )

    warning_msg = "；".join(warnings) if warnings else None
    vector_engine = "pgvector" if used_pgvector else ("python_cosine" if used_embedding else "none")
    if not chunks:
        return {
            "query": clean_query,
            "mode": effective_mode,
            "retrieval_mode": effective_mode,
            "used_embedding": used_embedding,
            "used_vector": used_embedding,
            "vector_engine": vector_engine,
            "warning": warning_msg,
            "hits": [],
        }

    bm25_scores = _compute_bm25_scores(query_tokens, [_tokenize_bilingual(c.content_text) for c in chunks])

    # 对历史已入库但 metadata_json 尚未存 doc_title/section_title 的切片做 O(N) 实时兜底推导
    chunks_by_doc: dict[str, list[KbChunk]] = {}
    for c in chunks:
        chunks_by_doc.setdefault(c.doc_uid, []).append(c)
    fallback_doc_title: dict[str, str] = {}
    fallback_section_by_chunk: dict[str, str] = {}
    for d_uid, d_chunks in chunks_by_doc.items():
        d_chunks_sorted = sorted(d_chunks, key=lambda x: x.chunk_index)
        d_obj = doc_map.get(d_uid)
        fname = d_obj.filename if d_obj else (d_chunks_sorted[0].metadata_json or {}).get("filename", "")
        resolved_title = ""
        running_sec = ""
        for dc in d_chunks_sorted:
            meta = dc.metadata_json or {}
            if not resolved_title:
                if meta.get("doc_title"):
                    resolved_title = str(meta["doc_title"])
                else:
                    h1 = _H1_RE.search(dc.content_text or "")
                    if h1:
                        resolved_title = h1.group(1).strip().strip("*`_ ")[:120]
            sec = str(meta.get("section_title") or "").strip() or extract_section_title_from_chunk(dc.content_text)
            if sec:
                running_sec = sec
            fallback_section_by_chunk[dc.chunk_uid] = running_sec
        fallback_doc_title[d_uid] = resolved_title or extract_doc_title("", fname)

    scored: list[dict[str, Any]] = []
    for idx, chunk in enumerate(chunks):
        kb_obj = kb_map[chunk.kb_uid]
        doc_obj = doc_map.get(chunk.doc_uid)
        kw_score = bm25_scores[idx]
        q_vec = query_vectors_by_model.get(kb_obj.embedding_model_uid or "")
        sem_score = 0.0
        has_compatible_vec = False
        if q_vec:
            if not need_python_embeddings:
                if chunk.chunk_uid in pg_scores_by_chunk:
                    sem_score = pg_scores_by_chunk[chunk.chunk_uid]
                    has_compatible_vec = True
                elif int(chunk.embedding_dim or 0) == len(q_vec):
                    has_compatible_vec = True
            else:
                vec_json = chunk.embedding_json
                if vec_json and len(vec_json) == len(q_vec):
                    has_compatible_vec = True
                    if chunk.chunk_uid in pg_scores_by_chunk:
                        sem_score = pg_scores_by_chunk[chunk.chunk_uid]
                    else:
                        sem_score = _cosine_similarity(q_vec, vec_json)

        if effective_mode == KnowledgeRetrievalMode.KEYWORD or not (q_vec and has_compatible_vec):
            final_score = kw_score
        elif effective_mode == KnowledgeRetrievalMode.SEMANTIC:
            final_score = sem_score
        else:
            final_score = 0.68 * sem_score + 0.32 * kw_score

        if final_score <= 0.0:
            continue
        if score_threshold > 0 and final_score < score_threshold:
            continue

        meta = chunk.metadata_json or {}
        filename = doc_obj.filename if doc_obj else str(meta.get("filename") or "")
        doc_title = str(meta.get("doc_title") or "").strip() or fallback_doc_title.get(chunk.doc_uid) or extract_doc_title("", filename)
        section_title = str(meta.get("section_title") or "").strip() or fallback_section_by_chunk.get(chunk.chunk_uid, "")

        scored.append(
            {
                "chunk_uid": chunk.chunk_uid,
                "doc_uid": chunk.doc_uid,
                "kb_uid": chunk.kb_uid,
                "kb_code": kb_obj.code,
                "kb_name": kb_obj.name,
                "filename": filename,
                "doc_title": doc_title,
                "section_title": section_title,
                "chunk_index": chunk.chunk_index,
                "score": round(final_score, 4),
                "semantic_score": round(sem_score, 4),
                "keyword_score": round(kw_score, 4),
                "content_text": chunk.content_text,
            }
        )

    scored.sort(key=lambda x: -x["score"])
    hits = scored[: max(1, min(int(top_k), 20))]
    return {
        "query": clean_query,
        "mode": effective_mode,
        "retrieval_mode": effective_mode,
        "used_embedding": used_embedding,
        "used_vector": used_embedding,
        "vector_engine": vector_engine,
        "warning": warning_msg,
        "hits": hits,
    }
