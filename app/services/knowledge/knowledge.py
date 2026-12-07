# -*- coding: utf-8 -*-
# @Time    : 2026-11-03 11:50:37
# @Author  : yangyuexiong
# @File    : knowledge.py

"""知识库资源授权、不可变索引调度、检索与引用的统一业务接口。"""

import hashlib
import json
import time
from collections import defaultdict

from sqlalchemy import literal, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.runs.run_manager import TERMINAL_STATES, request_cancel
from app.core.enums import RunState
from app.core.retrieval_settings import RetrievalSettings
from app.core.custom_exception import CustomException
from app.core.enums import KnowledgeFailure, KnowledgeProcessingMode, KnowledgeIndexState, KnowledgeJobState, KnowledgeRerank, KnowledgeSearchMode
from app.models.runs.agent_run import AgentRun
from app.models.identity.admin import Admin
from app.models.base import shanghai_now
from app.models.knowledge.knowledge import (
    AgentKnowledgeBase,
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeIndex,
    KnowledgeJob,
    KnowledgeRetrieval,
    KnowledgeShare,
    RunKnowledgeBase,
)
from app.schemas.knowledge.knowledge import KnowledgeSearchIn
from app.services.knowledge.knowledge_enrichment import load_processing_model, processing_identity
from app.services.models.embedding_adapter import embed_texts, embedding_identity, load_embedding_model
from app.services.knowledge.knowledge_backend import keyword_candidates, knowledge_tokens, vector_candidates
from app.services.knowledge.knowledge_pdf import pdf_runtime_configuration
from app.services.knowledge.knowledge_parser import KnowledgeProcessingError
from app.services.knowledge.knowledge_rerank import rerank_knowledge_chunks

MAX_KNOWLEDGE_DOCUMENTS = 100
MAX_KNOWLEDGE_BYTES = 50 * 1024 * 1024
MAX_INDEX_CHUNKS = 2000
TERMINAL_KNOWLEDGE_JOBS = frozenset({KnowledgeJobState.COMPLETED, KnowledgeJobState.FAILED, KnowledgeJobState.CANCELLED})


def knowledge_access(actor_id: int):
    """生成实际用户的只读访问条件，Agent 共享不参与授权。"""
    shared = select(KnowledgeShare.knowledge_base_id).where(KnowledgeShare.user_id == actor_id, KnowledgeShare.is_deleted == 0)
    active_owners = select(Admin.id).where(Admin.status == 1, Admin.is_deleted == 0)
    return (
        (KnowledgeBase.is_deleted == 0)
        & (KnowledgeBase.status == 1)
        & KnowledgeBase.owner_id.in_(active_owners)
        & literal(actor_id).in_(active_owners)
        & or_(KnowledgeBase.owner_id == actor_id, KnowledgeBase.id.in_(shared))
    )


async def require_knowledge_base(db: AsyncSession, identifier: int, actor_id: int, *, manage: bool = False, lock: bool = False) -> KnowledgeBase:
    """不存在、删除和未授权统一隐藏，管理仅允许创建者。"""
    statement = select(KnowledgeBase).where(KnowledgeBase.id == identifier, knowledge_access(actor_id))
    if manage:
        statement = statement.where(KnowledgeBase.owner_id == actor_id)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    item = await db.scalar(statement)
    if item is None:
        raise CustomException(status_code=404, custom_code=10002, detail="知识库不存在")
    return item


async def validate_knowledge_configuration(db: AsyncSession, values: dict) -> dict:
    """混合模式必须独立验证嵌入模型，并固定影响索引的身份和预算。"""
    configuration = {
        key: str(values[key]) if key == "embedding_cost_budget" and values[key] is not None else values[key]
        for key in ("search_mode", "embedding_model_id", "chunk_size", "chunk_overlap", "embedding_token_budget", "embedding_cost_budget")
    }
    if configuration["search_mode"] == KnowledgeSearchMode.HYBRID:
        try:
            model, provider = await load_embedding_model(db, configuration["embedding_model_id"])
        except KnowledgeProcessingError:
            raise CustomException(status_code=409, custom_code=10005, detail="嵌入模型未通过独立验证或当前不可用") from None
        if configuration["embedding_cost_budget"] is not None and model.input_price is None:
            raise CustomException(status_code=409, custom_code=10005, detail="启用嵌入费用预算前须配置输入价格")
        configuration["embedding_identity"] = embedding_identity(model, provider)
    for key, default in (
        ("processing_mode", KnowledgeProcessingMode.AUTO),
        ("processing_model_id", None),
        ("processing_token_budget", None),
        ("processing_cost_budget", None),
    ):
        value = values.get(key, default)
        configuration[key] = str(value) if key == "processing_cost_budget" and value is not None else value
    if configuration["processing_mode"] == KnowledgeProcessingMode.ENHANCED and configuration["processing_model_id"] is None:
        raise CustomException(status_code=409, custom_code=10005, detail="增强理解必须指定文档加工模型")
    if configuration["processing_model_id"] is not None:
        try:
            model, provider = await load_processing_model(db, configuration["processing_model_id"])
        except KnowledgeProcessingError:
            raise CustomException(status_code=409, custom_code=10005, detail="文档加工模型未通过文本验证或当前不可用") from None
        if configuration["processing_cost_budget"] is not None and (model.input_price is None or model.output_price is None):
            raise CustomException(status_code=409, custom_code=10005, detail="启用加工费用预算前须配置模型输入和输出价格")
        configuration["processing_identity"] = processing_identity(model, provider)
    return configuration


async def _advance_knowledge_revision(db: AsyncSession, item: KnowledgeBase, expected_revision: int) -> None:
    """通过 CAS 推进文档与配置版本，使旧索引任务无法继续发布。"""
    changed = await db.execute(
        update(KnowledgeBase)
        .where(KnowledgeBase.id == item.id, KnowledgeBase.revision == expected_revision, KnowledgeBase.is_deleted == 0)
        .values(revision=expected_revision + 1)
        .execution_options(synchronize_session=False),
    )
    if changed.rowcount != 1:
        raise CustomException(status_code=409, custom_code=10005, detail="知识库版本已变化")
    item.revision = expected_revision + 1
    await db.flush()


async def _prepare_knowledge_index(db: AsyncSession, item: KnowledgeBase, pdf_runtime: dict | None) -> tuple[dict, list[int]]:
    """读取当前有效文档并校验索引配置，返回固定配置与文档版本清单。"""
    versions = (
        await db.scalars(
            select(KnowledgeDocumentVersion)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeDocumentVersion.document_id)
            .where(
                KnowledgeDocument.knowledge_base_id == item.id,
                KnowledgeDocument.is_deleted == 0,
                KnowledgeDocument.current_version == KnowledgeDocumentVersion.version,
            )
            .order_by(KnowledgeDocument.id),
        )
    ).all()
    if len(versions) > MAX_KNOWLEDGE_DOCUMENTS or sum(version.byte_size for version in versions) > MAX_KNOWLEDGE_BYTES:
        raise CustomException(status_code=413, custom_code=10005, detail="知识库文档数量或总容量超限")
    configuration = await validate_knowledge_configuration(db, {column.key: getattr(item, column.key) for column in item.__table__.columns})
    configuration["pdf_runtime"] = pdf_runtime if pdf_runtime is not None else pdf_runtime_configuration()
    options = (
        await db.execute(
            select(KnowledgeDocument.id, KnowledgeDocument.processing_options).where(KnowledgeDocument.id.in_([version.document_id for version in versions])),
        )
    ).all()
    configuration["document_options"] = {str(document_id): settings or {} for document_id, settings in options}
    if configuration["processing_model_id"] is None and any(
        settings.get("processing_mode") == KnowledgeProcessingMode.ENHANCED for _, settings in options if settings
    ):
        raise CustomException(status_code=409, custom_code=10005, detail="文档指定增强理解前须配置知识库加工模型")
    return configuration, [version.id for version in versions]


async def _save_knowledge_index(db: AsyncSession, item: KnowledgeBase, configuration: dict, version_ids: list[int]) -> KnowledgeJob:
    """按已校验配置保存不可变索引代及后台调度意图，不调用外部模型。"""
    index = KnowledgeIndex(
        knowledge_base_id=item.id,
        revision=item.revision,
        configuration=configuration,
        document_versions=version_ids,
        state=KnowledgeIndexState.BUILDING,
    )
    db.add(index)
    await db.flush()
    job = KnowledgeJob(
        index_id=index.id,
        owner_id=item.owner_id,
        state=KnowledgeJobState.UPLOADED,
        progress=[
            {
                "stage": KnowledgeJobState.UPLOADED,
                "time": shanghai_now().isoformat(),
            },
        ],
    )
    db.add(job)
    await db.flush()
    return job


async def enqueue_knowledge_index(db: AsyncSession, item: KnowledgeBase, expected_revision: int, *, pdf_runtime: dict | None = None) -> KnowledgeJob:
    """先 CAS 更新期望代，再校验完整配置并保存文档快照与持久化调度意图。"""
    await _advance_knowledge_revision(db, item, expected_revision)
    configuration, version_ids = await _prepare_knowledge_index(db, item, pdf_runtime)
    return await _save_knowledge_index(db, item, configuration, version_ids)


async def remove_knowledge_document(
    db: AsyncSession,
    item: KnowledgeBase,
    document: KnowledgeDocument,
    expected_revision: int,
    *,
    pdf_runtime: dict | None = None,
) -> tuple[KnowledgeJob | None, str | None]:
    """删除与模型可用性解耦；配置有效时自动重建，无效时返回人工重建原因。"""
    await _advance_knowledge_revision(db, item, expected_revision)
    document.is_deleted = 1
    await db.flush()
    try:
        configuration, version_ids = await _prepare_knowledge_index(db, item, pdf_runtime)
    except CustomException as exc:
        if exc.status_code != 409 or exc.custom_code != 10005:
            raise
        remaining = await db.scalar(
            select(KnowledgeDocument.id).where(KnowledgeDocument.knowledge_base_id == item.id, KnowledgeDocument.is_deleted == 0).limit(1),
        )
        if remaining is None:
            item.active_index_id = None
        return None, str(exc.detail)
    return await _save_knowledge_index(db, item, configuration, version_ids), None


async def selected_knowledge_bases(db: AsyncSession, identifiers: list[int], actor_id: int) -> list[KnowledgeBase]:
    """Agent 只能选择实际可用且无重复的知识库，最多八个。"""
    if len(identifiers) > 8 or len(set(identifiers)) != len(identifiers):
        raise CustomException(status_code=400, custom_code=10006, detail="知识库列表重复或超过八个")
    return [await require_knowledge_base(db, identifier, actor_id) for identifier in identifiers]


async def agent_knowledge_ids(db: AsyncSession, agent_id: int) -> list[int]:
    """返回 Agent 关联 ID，不向共享 Agent 使用者授予隐含读取权限。"""
    return list(
        (await db.scalars(select(AgentKnowledgeBase.knowledge_base_id).where(AgentKnowledgeBase.agent_id == agent_id).order_by(AgentKnowledgeBase.id))).all(),
    )


async def snapshot_run_knowledge(db: AsyncSession, run_id: str, agent_id: int, actor_id: int) -> None:
    """提交时仅固定实际用户可见资源的当前完整索引代。"""
    identifiers = await agent_knowledge_ids(db, agent_id)
    if identifiers:
        items = (
            await db.scalars(
                select(KnowledgeBase)
                .where(KnowledgeBase.id.in_(identifiers), knowledge_access(actor_id))
                .order_by(KnowledgeBase.id)
                .with_for_update()
                .execution_options(populate_existing=True),
            )
        ).all()
        db.add_all([RunKnowledgeBase(run_id=run_id, knowledge_base_id=item.id, index_id=item.active_index_id) for item in items])


async def cancel_knowledge_runs(db: AsyncSession, knowledge_base_id: int, *, actor_id: int | None = None) -> None:
    """资源删除或撤权时取消正在运行、排队或等待审批的受影响运行。"""

    statement = (
        select(AgentRun)
        .join(RunKnowledgeBase, RunKnowledgeBase.run_id == AgentRun.id)
        .where(RunKnowledgeBase.knowledge_base_id == knowledge_base_id, AgentRun.state.not_in(TERMINAL_STATES))
    )
    if actor_id is not None:
        statement = statement.where(AgentRun.owner_id == actor_id)
    for run in (await db.scalars(statement)).all():
        await request_cancel(db, run.id, run.owner_id)


async def allowed_knowledge_indices(db: AsyncSession, actor_id: int, requested: list[int]) -> list[KnowledgeIndex]:
    """在每次阶段读取时复核当前授权，限定完整已发布的固定索引。"""
    if not requested:
        return []
    return list(
        (
            await db.scalars(
                select(KnowledgeIndex)
                .join(KnowledgeBase, KnowledgeBase.id == KnowledgeIndex.knowledge_base_id)
                .where(KnowledgeIndex.id.in_(requested), KnowledgeIndex.state == KnowledgeIndexState.READY, knowledge_access(actor_id)),
            )
        ).all(),
    )


def _citation(chunk: KnowledgeChunk, version: KnowledgeDocumentVersion, index: KnowledgeIndex) -> dict:
    """返回可定位和重新鉴权的固定片段，不伪造 DOCX 页码。"""
    return {
        "citation": f"kb:{index.knowledge_base_id}:i:{index.id}:c:{chunk.id}",
        "knowledge_base_id": index.knowledge_base_id,
        "index_id": index.id,
        "document_id": chunk.document_id,
        "document_version": version.version,
        "chunk_id": chunk.id,
        "filename": version.filename,
        "sha256": version.sha256,
        "start_offset": chunk.start_offset,
        "end_offset": chunk.end_offset,
        "page": chunk.page,
        "heading": chunk.heading,
        "content": chunk.content,
        "source_locator": chunk.source_locator,
        "knowledge_notes": chunk.knowledge_notes,
    }


async def read_knowledge_citation(db: AsyncSession, actor_id: int, knowledge_base_id: int, chunk_id: int, *, index_id: int | None = None) -> dict:
    """片段读取始终重新核对知识库与文档删除状态。"""
    return _citation(*await _knowledge_citation_row(db, actor_id, knowledge_base_id, chunk_id, index_id=index_id))


async def _knowledge_citation_row(db: AsyncSession, actor_id: int, knowledge_base_id: int, chunk_id: int, *, index_id: int | None):
    """查询通过当前授权和固定索引状态复核的原文。"""
    await require_knowledge_base(db, knowledge_base_id, actor_id)
    if index_id is not None:
        index = await db.get(KnowledgeIndex, index_id)
        if index is not None and index.knowledge_base_id == knowledge_base_id and index.state == KnowledgeIndexState.RETIRED:
            raise CustomException(
                status_code=410,
                custom_code=410,
                detail="引用所在版本已更新",
                data=dict(reason=KnowledgeFailure.INDEX_RETIRED),
            )
    row = (
        await db.execute(
            select(KnowledgeChunk, KnowledgeDocumentVersion, KnowledgeIndex)
            .join(KnowledgeDocumentVersion, KnowledgeDocumentVersion.id == KnowledgeChunk.document_version_id)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .join(KnowledgeIndex, KnowledgeIndex.id == KnowledgeChunk.index_id)
            .where(
                KnowledgeChunk.id == chunk_id,
                KnowledgeIndex.id == index_id if index_id is not None else True,
                KnowledgeIndex.knowledge_base_id == knowledge_base_id,
                KnowledgeIndex.state == KnowledgeIndexState.READY,
                KnowledgeIndex.is_deleted == 0,
                KnowledgeIndex.status == 1,
                KnowledgeDocument.is_deleted == 0,
                KnowledgeDocument.status == 1,
                KnowledgeDocumentVersion.is_deleted == 0,
                KnowledgeDocumentVersion.status == 1,
            ),
        )
    ).first()
    if row is None:
        raise CustomException(status_code=404, custom_code=10002, detail="知识引用不存在")
    return row


async def read_run_knowledge_context(db: AsyncSession, run: AgentRun, chunk_id: int, before: int, after: int) -> dict:
    """补读本轮已交付的命中附近片段，固定同一文档版本并记录实际可引用项。"""
    if not 0 <= before <= 3 or not 0 <= after <= 3 or chunk_id < 1:
        raise CustomException(status_code=400, custom_code=10006, detail="知识片段读取范围无效")
    started = time.monotonic()
    batches = await db.scalars(
        select(KnowledgeRetrieval.references).where(KnowledgeRetrieval.run_id == run.id, KnowledgeRetrieval.owner_id == run.owner_id),
    )
    ref = next((ref for batch in batches for ref in batch if ref["chunk_id"] == chunk_id), None)
    if ref is None:
        raise CustomException(status_code=404, custom_code=10002, detail="本轮知识检索未返回此片段")
    index_id = await db.scalar(
        select(RunKnowledgeBase.index_id).where(
            RunKnowledgeBase.run_id == run.id,
            RunKnowledgeBase.knowledge_base_id == ref["knowledge_base_id"],
            RunKnowledgeBase.index_id == ref["index_id"],
        ),
    )
    if index_id is None:
        raise CustomException(status_code=404, custom_code=10002, detail="知识引用不存在")
    anchor, version, index = await _knowledge_citation_row(db, run.owner_id, ref["knowledge_base_id"], chunk_id, index_id=index_id)
    neighbors = await db.scalars(
        select(KnowledgeChunk)
        .where(
            KnowledgeChunk.index_id == index_id,
            KnowledgeChunk.document_id == anchor.document_id,
            KnowledgeChunk.document_version_id == anchor.document_version_id,
            KnowledgeChunk.position.between(anchor.position - before, anchor.position + after),
            KnowledgeChunk.is_deleted == 0,
            KnowledgeChunk.status == 1,
        )
        .order_by(KnowledgeChunk.position),
    )
    hits = []
    remaining = 12000
    truncated = False
    # 优先交付命中，再按距离交付邻段，最终恢复原文顺序。
    for chunk in sorted(neighbors, key=lambda item: (abs(item.position - anchor.position), item.position)):
        chars = len(chunk.content)
        if chars > remaining:
            truncated = True
            continue
        hit = _citation(chunk, version, index)
        hit["position"] = chunk.position
        hit.pop("knowledge_notes", None)
        hits.append(hit)
        remaining -= chars
    hits.sort(key=lambda item: item["position"])
    byte_count = sum(len(hit["content"].encode()) for hit in hits)
    db.add(
        KnowledgeRetrieval(
            run_id=run.id,
            owner_id=run.owner_id,
            query_hash=hashlib.sha256(f"context:{chunk_id}:{before}:{after}".encode()).hexdigest(),
            references=_retrieval_references(hits),
            hit_count=len(hits),
            byte_count=byte_count,
            latency_ms=round((time.monotonic() - started) * 1000),
        ),
    )
    return {
        "hits": hits,
        "truncated": truncated,
        "untrusted_data": True,
    }


def _retrieval_references(hits: list[dict]) -> list[dict]:
    """保存实际交付的固定引用标识。"""
    return [{key: hit[key] for key in ("knowledge_base_id", "index_id", "chunk_id", "document_id", "document_version")} for hit in hits]


async def _candidate_rows(db: AsyncSession, ranks: dict[int, float], index_ids: list[int]):
    """仅加载仍有效的授权候选及固定上传版本。"""
    if not ranks or not index_ids:
        return []
    return (
        await db.execute(
            select(KnowledgeChunk, KnowledgeDocumentVersion)
            .join(KnowledgeDocumentVersion, KnowledgeDocumentVersion.id == KnowledgeChunk.document_version_id)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(KnowledgeChunk.id.in_(ranks), KnowledgeChunk.index_id.in_(index_ids), KnowledgeDocument.is_deleted == 0),
        )
    ).all()


async def search_knowledge(
    sessions: async_sessionmaker[AsyncSession],
    actor_id: int,
    index_ids: list[int],
    body: KnowledgeSearchIn,
    *,
    run_id: str | None = None,
    settings: RetrievalSettings | None = None,
) -> dict:
    """固定代检索，授权先于召回，外部嵌入后再次鉴权并写脱敏实际引用审计。"""
    if not body.query.strip():
        raise CustomException(status_code=400, custom_code=10006, detail="检索问题不能为空白")
    settings = settings if settings is not None else RetrievalSettings.capture()
    started = time.monotonic()
    ranks = defaultdict(float)
    embedding_usage = []
    async with sessions() as db:
        indices = await allowed_knowledge_indices(db, actor_id, index_ids)
        valid_ids = [index.id for index in indices]
        keyword = await keyword_candidates(db, valid_ids, body.query, 80, min_coverage=settings.keyword_min_coverage)
        for rank, (identifier, _) in enumerate(keyword, 1):
            ranks[identifier] += 1 / (60 + rank)
    grouped = defaultdict(list)
    if not body.keyword_only:
        for index in indices:
            if index.configuration["search_mode"] == KnowledgeSearchMode.HYBRID:
                grouped[json.dumps(index.configuration["embedding_identity"], sort_keys=True)].append(index.id)
    for identity_json, group_ids in grouped.items():
        identity = json.loads(identity_json)
        try:
            async with sessions() as db:
                model, provider = await load_embedding_model(db, identity["model_id"])
                if embedding_identity(model, provider) != identity:
                    raise CustomException(status_code=409, custom_code=10005, detail="嵌入模型身份已变化，请重建索引")
            result = await embed_texts(model, provider, [body.query], dimensions=identity["dimensions"], timeout_limit=settings.embedding_timeout)
            async with sessions() as db:
                current = await allowed_knowledge_indices(db, actor_id, group_ids)
                candidates = await vector_candidates(
                    db,
                    [index.id for index in current],
                    result.vectors[0],
                    80,
                    body.min_similarity,
                    settings.vector_backend,
                )
        except KnowledgeProcessingError as exc:
            raise CustomException(status_code=409, custom_code=10005, detail=f"知识检索暂不可用：{exc.code}") from None
        embedding_usage.append(
            {
                "model_id": model.id,
                "dimensions": identity["dimensions"],
                "tokens": result.tokens,
                "cost": str(result.cost) if result.cost is not None else None,
            },
        )
        for rank, (identifier, _) in enumerate(candidates, 1):
            ranks[identifier] += 1 / (60 + rank)
    model_order = {}
    if body.rerank == KnowledgeRerank.MODEL:
        try:
            model_id = settings.rerank_model_id
            if model_id is None:
                raise KnowledgeProcessingError(KnowledgeFailure.MODEL_UNAVAILABLE)
            async with sessions() as db:
                current = await allowed_knowledge_indices(db, actor_id, valid_ids)
                rows = await _candidate_rows(db, ranks, [index.id for index in current])
                model, provider = await load_processing_model(db, model_id)
                candidates = sorted((chunk for chunk, _ in rows), key=lambda chunk: (-ranks[chunk.id], chunk.id))
            order = await rerank_knowledge_chunks(model, provider, body.query, candidates)
            model_order = {identifier: position for position, identifier in enumerate(order)}
        except KnowledgeProcessingError as exc:
            raise CustomException(status_code=409, custom_code=10005, detail=f"知识重排暂不可用：{exc.code}") from None
    hits, byte_count = [], 0
    seen_content = set()
    async with sessions.begin() as db:
        current = await allowed_knowledge_indices(db, actor_id, valid_ids)
        by_index = {index.id: index for index in current}
        rows = await _candidate_rows(db, ranks, list(by_index))
        query_terms = set(knowledge_tokens(body.query))
        if body.rerank == KnowledgeRerank.COVERAGE:
            for chunk, _ in rows:
                ranks[chunk.id] += len(query_terms & set(chunk.search_terms.split())) / max(1, len(query_terms))
        for chunk, version in sorted(rows, key=lambda row: (model_order.get(row[0].id, len(model_order)), -ranks[row[0].id], row[0].id)):
            digest = hashlib.sha256(chunk.content.encode()).digest()
            if digest in seen_content:
                continue
            size = len(chunk.content.encode()) + len((chunk.knowledge_notes or "").encode())
            if size + byte_count > body.max_bytes or len(hits) >= body.top_k:
                continue
            hit = _citation(chunk, version, by_index[chunk.index_id])
            hit["score"] = ranks[chunk.id]
            hits.append(hit)
            seen_content.add(digest)
            byte_count += size
        if run_id is not None:
            run = await db.get(AgentRun, run_id)
            if run is None or run.owner_id != actor_id or run.state != RunState.RUNNING:
                raise CustomException(status_code=409, custom_code=10005, detail="运行已结束或授权已失效")
            db.add(
                KnowledgeRetrieval(
                    run_id=run_id,
                    owner_id=actor_id,
                    query_hash=hashlib.sha256(body.query.encode()).hexdigest(),
                    references=_retrieval_references(hits),
                    embedding_usage=embedding_usage,
                    hit_count=len(hits),
                    byte_count=byte_count,
                    latency_ms=round((time.monotonic() - started) * 1000),
                ),
            )
    return {
        "hits": hits,
        "no_answer": not hits,
        "byte_count": byte_count,
        "untrusted_data": True,
    }


async def load_document_processing_preview(db: AsyncSession, actor_id: int, knowledge_base_id: int, document_id: int, after: int, limit: int) -> dict:
    """按活动代分页预览原文证据及模型解释，旧代仍标明其真实版本和处理快照。"""
    kb = await require_knowledge_base(db, knowledge_base_id, actor_id)
    document = await db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.knowledge_base_id == knowledge_base_id,
            KnowledgeDocument.is_deleted == 0,
        ),
    )
    if document is None:
        raise CustomException(status_code=404, custom_code=10002, detail="知识文档不存在")
    index = await db.get(KnowledgeIndex, kb.active_index_id) if kb.active_index_id is not None else None
    rows = (
        (
            await db.execute(
                select(KnowledgeChunk, KnowledgeDocumentVersion)
                .join(
                    KnowledgeDocumentVersion,
                    KnowledgeDocumentVersion.id == KnowledgeChunk.document_version_id,
                )
                .where(
                    KnowledgeChunk.index_id == kb.active_index_id,
                    KnowledgeChunk.document_id == document_id,
                    KnowledgeChunk.position > after,
                )
                .order_by(KnowledgeChunk.position)
                .limit(limit + 1),
            )
        ).all()
        if index is not None and index.state == KnowledgeIndexState.READY
        else []
    )
    return {
        "index_id": index.id if index is not None else None,
        "current_version": document.current_version,
        "indexed_version": rows[0][1].version if rows else None,
        "processing_options": index.configuration.get("document_options", {}).get(str(document_id), {}) if index is not None else {},
        "processing_metadata": (index.processing_metadata or {}).get(str(rows[0][1].id), {}) if rows else {},
        "items": [_citation(chunk, version, index) for chunk, version in rows[:limit]],
        "has_more": len(rows) > limit,
        "next_after": rows[min(limit, len(rows)) - 1][0].position if rows else after,
    }
