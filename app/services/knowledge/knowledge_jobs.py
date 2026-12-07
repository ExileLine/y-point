# -*- coding: utf-8 -*-
# @Time    : 2026-11-03 11:52:30
# @Author  : yangyuexiong
# @File    : knowledge_jobs.py

"""知识索引任务的跨进程领取、阶段持久化、取消及原子发布。"""

import asyncio
import hashlib
from contextlib import suppress
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from loguru import logger
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from app.core.retrieval_settings import RetrievalSettings

from app.core.enums import (
    ArtifactState,
    KnowledgeFailure,
    KnowledgeIndexState,
    KnowledgeJobState,
    KnowledgeSearchMode,
    KnowledgeProcessingMode,
    KnowledgePdfExtraction,
    KnowledgePdfLayout,
    KnowledgeVectorBackend,
    ToolLeaseKind,
    UpstreamRetryOperation,
)
from app.models.identity.admin import Admin
from app.models.artifacts.artifact import Artifact
from app.models.base import shanghai_datetime, shanghai_now
from app.models.knowledge.knowledge import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeIndex,
    KnowledgeJob,
    KnowledgeEnrichmentCache,
    RunKnowledgeBase,
)
from app.models.runs.agent_run import AgentRun
from app.models.tools.tool_execution import ToolExecutionLease
from app.services.artifacts.artifact_store import artifact_read_max_bytes, artifact_root
from app.services.models.embedding_adapter import (
    EMBEDDING_BATCH_SIZE,
    MAX_EMBEDDING_INPUT_BYTES,
    EmbeddingTemporaryError,
    embed_texts,
    embedding_identity,
    load_embedding_model,
    normalize_vectors,
)
from app.services.knowledge.knowledge import MAX_INDEX_CHUNKS, TERMINAL_KNOWLEDGE_JOBS
from app.services.knowledge.knowledge_enrichment import enrich_knowledge_chunks, load_processing_model, processing_fingerprint, processing_identity
from app.services.knowledge.knowledge_formats import ROUTED_MEDIA_TYPES, ROUTED_PARSER_VERSION
from app.services.knowledge.knowledge_tables import TABLE_MEDIA_TYPES, TABLE_PARSER_VERSION
from app.services.knowledge.knowledge_pdf import PDF_PARSER_VERSION, pdf_runtime_configuration
from app.services.knowledge.knowledge_backend import (
    knowledge_tokens,
    prepare_native_vectors,
    remove_keyword_chunks,
    remove_keyword_rows,
    write_keyword_rows,
    write_native_vectors,
)
from app.services.knowledge.knowledge_parser import KnowledgeProcessingError, ParsedKnowledge, chunk_knowledge, parse_knowledge_isolated
from app.services.artifacts.private_blob_store import delete_blob, read_blob
from app.services.models.provider_retry_cooldown import UpstreamCoolingDown, claim_recovery_probe, finish_recovery_probe, open_cooldown
from app.services.models.retry_policy import retry_delay_seconds
from app.services.runs.run_manager import TERMINAL_STATES
from app.services.tools.tool_execution import ToolCapacityError, acquire_tool_slot, preparation_owner_has_capacity, release_tool_slot

KNOWLEDGE_JOB_TIMEOUT = 180
KNOWLEDGE_MAX_ATTEMPTS = 3
KNOWLEDGE_RETRY_WINDOW_SECONDS = 120
KNOWLEDGE_RETRY_BASE_SECONDS = 4
KNOWLEDGE_UNSENT_STAGES = frozenset({KnowledgeJobState.UPLOADED, KnowledgeJobState.PARSING, KnowledgeJobState.CHUNKING})
KNOWLEDGE_CHUNK_VERSION = 1
REUSABLE_CHUNK_FIELDS = (
    "document_id",
    "document_version_id",
    "position",
    "content",
    "search_terms",
    "start_offset",
    "end_offset",
    "page",
    "heading",
    "embedding",
    "source_locator",
    "knowledge_notes",
    "retrieval_text",
)


async def _job_stage(sessions, job_id: int, lease: str, state: KnowledgeJobState | None = None, *, skipped: bool = False) -> None:
    """每次阶段转换和心跳均核对最新期望代、用户、取消及租约所有权。"""
    async with sessions.begin() as db:
        job = await db.get(KnowledgeJob, job_id)
        index = await db.get(KnowledgeIndex, job.index_id) if job is not None else None
        kb = await db.get(KnowledgeBase, index.knowledge_base_id) if index is not None else None
        owner = await db.get(Admin, job.owner_id) if job is not None else None
        if (
            job is None
            or index is None
            or kb is None
            or owner is None
            or owner.is_deleted != 0
            or owner.status != 1
            or kb.is_deleted != 0
            or job.lease_token != lease
            or job.state == KnowledgeJobState.CANCEL_REQUESTED
            or kb.revision != index.revision
        ):
            raise KnowledgeProcessingError(KnowledgeFailure.CANCELLED)
        if job.state in TERMINAL_KNOWLEDGE_JOBS:
            raise KnowledgeProcessingError(KnowledgeFailure.SUPERSEDED)
        values = {
            "lease_expires_at": shanghai_now(naive=True) + timedelta(seconds=KNOWLEDGE_JOB_TIMEOUT + 30),
        }
        if state is not None:
            if not skipped:
                values["state"] = state
            values["progress"] = list(job.progress or []) + [
                {
                    "stage": state,
                    "skipped": skipped,
                    "time": shanghai_now().isoformat(),
                },
            ]
        changed = await db.execute(
            update(KnowledgeJob)
            .where(KnowledgeJob.id == job_id, KnowledgeJob.lease_token == lease, KnowledgeJob.state != KnowledgeJobState.CANCEL_REQUESTED)
            .values(**values),
        )
        if changed.rowcount != 1:
            raise KnowledgeProcessingError(KnowledgeFailure.CANCELLED)


async def _watch_job(sessions, job_id: int, lease: str) -> None:
    """外部模型或解析等待期间持续检测撤销和取消，不让阶段切换覆盖取消标记。"""
    while True:
        await asyncio.sleep(1)
        await _job_stage(sessions, job_id, lease)


async def _previous_embeddings(db: AsyncSession, knowledge_base_id: int, identity: dict, texts: list[str]) -> dict[bytes, list[float]]:
    """同一知识库中，只有活动代的相同模型身份及完全相同输入可复用。"""
    previous = await db.scalar(
        select(KnowledgeIndex)
        .join(KnowledgeBase, KnowledgeBase.active_index_id == KnowledgeIndex.id)
        .where(KnowledgeBase.id == knowledge_base_id, KnowledgeIndex.state == KnowledgeIndexState.READY),
    )
    if previous is None or previous.configuration.get("embedding_identity") != identity:
        return {}
    requested = {hashlib.sha256(value.encode()).digest() for value in texts}
    cached = {}
    rows = await db.stream(
        select(KnowledgeChunk.content, KnowledgeChunk.retrieval_text, KnowledgeChunk.embedding)
        .where(KnowledgeChunk.index_id == previous.id, KnowledgeChunk.embedding.is_not(None))
        .execution_options(yield_per=100),
    )
    async for content, retrieval_text, vector in rows:
        digest = hashlib.sha256((retrieval_text or content).encode()).digest()
        if digest in requested and isinstance(vector, list) and len(vector) == identity["dimensions"]:
            cached[digest] = vector
    return cached


def _embedding_input_parts(chunk: KnowledgeChunk) -> tuple[list[str], bool]:
    """原文优先保留。说明超长时截断说明，原文超长时按 UTF-8 边界拆分。"""
    original = chunk.content.encode()
    value = (chunk.retrieval_text or chunk.content).encode()
    if len(value) <= MAX_EMBEDDING_INPUT_BYTES:
        return [value.decode()], False
    if len(original) <= MAX_EMBEDDING_INPUT_BYTES:
        return [value[:MAX_EMBEDDING_INPUT_BYTES].decode(errors="ignore")], True
    parts = []
    while original:
        part = original[:MAX_EMBEDDING_INPUT_BYTES].decode(errors="ignore")
        original = original[len(part.encode()) :]
        if part.strip():
            parts.append(part)
    return parts, bool(chunk.retrieval_text and chunk.retrieval_text != chunk.content)


async def _build_knowledge_index(sessions, job_id: int, lease: str, settings: RetrievalSettings, pdf_runtime: dict | None) -> None:
    """按固定清单处理完整代，所有片段和活动指针在一次事务发布。"""
    await _job_stage(sessions, job_id, lease, KnowledgeJobState.PARSING)
    async with sessions() as db:
        job = await db.get(KnowledgeJob, job_id)
        index = await db.get(KnowledgeIndex, job.index_id)
        index_id, configuration = index.id, dict(index.configuration)
        knowledge_base_id = index.knowledge_base_id
        version_ids = list(index.document_versions)
        active = await db.scalar(
            select(KnowledgeIndex)
            .join(KnowledgeBase, KnowledgeBase.active_index_id == KnowledgeIndex.id)
            .where(KnowledgeBase.id == knowledge_base_id, KnowledgeIndex.state == KnowledgeIndexState.READY),
        )
    parsed_versions = []
    chunks, reused_versions = [], set()
    fingerprints, document_metadata = {}, {}
    for version_id in version_ids:
        await _job_stage(sessions, job_id, lease)
        async with sessions() as db:
            version = await db.get(KnowledgeDocumentVersion, version_id)
            document = await db.get(KnowledgeDocument, version.document_id)
            artifact = await db.get(Artifact, version.artifact_id)
            if document.is_deleted != 0 or artifact is None or artifact.state != ArtifactState.READY or artifact.is_deleted != 0:
                raise KnowledgeProcessingError(KnowledgeFailure.STORAGE_UNAVAILABLE)
            options = configuration.get("document_options", {}).get(str(document.id), {})
            is_pdf = version.media_type == "application/pdf"
            runtime = (configuration.get("pdf_runtime") or pdf_runtime or pdf_runtime_configuration()) if is_pdf else None
            fingerprint = processing_fingerprint(
                {
                    "parser": PDF_PARSER_VERSION if is_pdf else ROUTED_PARSER_VERSION if version.media_type in ROUTED_MEDIA_TYPES else TABLE_PARSER_VERSION,
                    "pdf_runtime": runtime,
                    "media_type": version.media_type,
                    "sha256": version.sha256,
                    "options": options,
                },
            )
            version_key = str(version.id)
            fingerprints[version_key] = processing_fingerprint(
                {
                    "parser": fingerprint,
                    "chunk_version": KNOWLEDGE_CHUNK_VERSION,
                    "chunk_size": configuration["chunk_size"],
                    "chunk_overlap": configuration["chunk_overlap"],
                    "processing_mode": configuration.get("processing_mode"),
                    "processing_identity": configuration.get("processing_identity"),
                    "search_mode": configuration["search_mode"],
                    "embedding_identity": configuration.get("embedding_identity"),
                },
            )
            if active is not None and active.configuration.get("document_chunk_fingerprints", {}).get(version_key) == fingerprints[version_key]:
                fields = [getattr(KnowledgeChunk, field) for field in REUSABLE_CHUNK_FIELDS]
                previous_chunks = (
                    (
                        await db.execute(
                            select(*fields)
                            .join(KnowledgeIndex, KnowledgeIndex.id == KnowledgeChunk.index_id)
                            .where(
                                KnowledgeChunk.index_id == active.id,
                                KnowledgeIndex.state == KnowledgeIndexState.READY,
                                KnowledgeChunk.document_version_id == version_id,
                            )
                            .order_by(KnowledgeChunk.position),
                        )
                    )
                    .mappings()
                    .all()
                )
                if previous_chunks:
                    chunks.extend(KnowledgeChunk(index_id=index_id, **row) for row in previous_chunks)
                    reused_versions.add(version_id)
                    if version_key in active.processing_metadata:
                        document_metadata[version_key] = active.processing_metadata[version_key]
                    if len(chunks) > MAX_INDEX_CHUNKS:
                        raise KnowledgeProcessingError(KnowledgeFailure.SIZE_LIMIT)
                    continue
            if (
                version.extracted_text is not None
                and version.blocks is not None
                and (
                    version.parser_fingerprint == fingerprint
                    or version.parser_fingerprint is None
                    and version.media_type not in (*TABLE_MEDIA_TYPES, *ROUTED_MEDIA_TYPES, "application/pdf")
                )
            ):
                parsed = ParsedKnowledge(version.extracted_text, version.blocks, version.processing_metadata or {})
            else:
                content = await read_blob(artifact_root(), artifact.storage_key, max_bytes=artifact_read_max_bytes())
                parsed = None
        if parsed is None:
            if is_pdf:
                options = {
                    **options,
                    "_pdf_runtime": runtime,
                }
            parsed = (
                await parse_knowledge_isolated(content, version.media_type, options)
                if version.media_type in TABLE_MEDIA_TYPES or version.media_type in ROUTED_MEDIA_TYPES or is_pdf
                else await parse_knowledge_isolated(content, version.media_type)
            )
            async with sessions.begin() as db:
                await db.execute(
                    update(KnowledgeDocumentVersion)
                    .where(KnowledgeDocumentVersion.id == version_id)
                    .values(
                        processing_metadata=parsed.metadata,
                        extracted_text=parsed.text,
                        blocks=parsed.blocks,
                        parser_fingerprint=fingerprint,
                    ),
                )
        parsed_versions.append((version, parsed))
        if parsed.metadata:
            document_metadata[version_key] = parsed.metadata
    await _job_stage(sessions, job_id, lease, KnowledgeJobState.CHUNKING)
    copied_chunk_count = len(chunks)
    for version, parsed in parsed_versions:
        pieces = await asyncio.to_thread(chunk_knowledge, parsed, configuration["chunk_size"], configuration["chunk_overlap"])
        for piece in pieces:
            chunks.append(
                KnowledgeChunk(
                    index_id=index_id,
                    document_id=version.document_id,
                    document_version_id=version.id,
                    search_terms=" ".join(knowledge_tokens(piece["content"])),
                    **piece,
                ),
            )
        if len(chunks) > MAX_INDEX_CHUNKS:
            raise KnowledgeProcessingError(KnowledgeFailure.SIZE_LIMIT)

    async def check_active():
        """外部加工每批请求前后复核租约、取消、用户和最新索引代。"""
        await _job_stage(sessions, job_id, lease)

    enhanced = []
    for version, _ in parsed_versions:
        mode = configuration.get("document_options", {}).get(str(version.document_id), {}).get("processing_mode") or configuration.get(
            "processing_mode",
            KnowledgeProcessingMode.ORIGINAL,
        )
        supported = version.media_type in TABLE_MEDIA_TYPES or version.media_type in ROUTED_MEDIA_TYPES or version.media_type == "application/pdf"
        complex_pdf = version.media_type == "application/pdf" and any(
            chunk.document_version_id == version.id
            and chunk.source_locator
            and (chunk.source_locator.get("extraction_method") == KnowledgePdfExtraction.OCR or chunk.source_locator.get("layout") == KnowledgePdfLayout.TABLE)
            for chunk in chunks
        )
        if supported and (
            mode == KnowledgeProcessingMode.ENHANCED
            or mode == KnowledgeProcessingMode.AUTO
            and configuration.get("processing_identity")
            and (version.media_type in TABLE_MEDIA_TYPES or complex_pdf)
        ):
            enhanced.append(version.id)
    await _job_stage(sessions, job_id, lease, KnowledgeJobState.ENRICHING, skipped=not enhanced)
    for version_id in enhanced:
        await enrich_knowledge_chunks(
            sessions,
            job_id,
            lease,
            configuration,
            [chunk for chunk in chunks if chunk.document_version_id == version_id],
            check_active,
        )
    changed_chunks = chunks[copied_chunk_count:]
    for chunk in changed_chunks:
        chunk.search_terms = " ".join(knowledge_tokens(chunk.retrieval_text or chunk.content))
    async with sessions() as db:
        previous = await db.get(KnowledgeJob, job_id)
        tokens, cost, reserved = previous.embedding_tokens, previous.estimated_cost, previous.reserved_tokens
    reused_embeddings = copied_chunk_count if configuration["search_mode"] == KnowledgeSearchMode.HYBRID else 0
    truncated_embeddings = 0
    split_embeddings = 0
    if configuration["search_mode"] == KnowledgeSearchMode.HYBRID and changed_chunks:
        await _job_stage(sessions, job_id, lease, KnowledgeJobState.EMBEDDING)
        inputs = [chunk.retrieval_text or chunk.content for chunk in changed_chunks]
        async with sessions() as db:
            identity = configuration["embedding_identity"]
            model, provider = await load_embedding_model(db, identity["model_id"])
            if embedding_identity(model, provider) != identity:
                raise KnowledgeProcessingError(KnowledgeFailure.MODEL_UNAVAILABLE)
            cached = await _previous_embeddings(db, knowledge_base_id, identity, inputs)
        pending = []
        vectors_by_chunk = {}
        for position, (chunk, value) in enumerate(zip(changed_chunks, inputs, strict=True)):
            parts, truncated = _embedding_input_parts(chunk)
            truncated_embeddings += int(truncated)
            split_embeddings += int(len(parts) > 1)
            vector = cached.get(hashlib.sha256(value.encode()).digest())
            if vector is None:
                pending.extend((position, part) for part in parts)
            else:
                chunk.embedding = vector
                reused_embeddings += 1
        conservative_tokens = sum(len(value.encode()) for _, value in pending)
        budget = configuration["embedding_cost_budget"]
        token_budget = configuration["embedding_token_budget"]
        if (
            token_budget is not None
            and conservative_tokens + reserved > token_budget
            or budget is not None
            and (model.input_price is None or Decimal(conservative_tokens + reserved) * model.input_price / Decimal(1000000) > Decimal(budget))
        ):
            raise KnowledgeProcessingError(KnowledgeFailure.BUDGET_EXCEEDED)
        for offset in range(0, len(pending), EMBEDDING_BATCH_SIZE):
            await _job_stage(sessions, job_id, lease)
            batch = pending[offset : offset + EMBEDDING_BATCH_SIZE]
            reserved += sum(len(value.encode()) for _, value in batch)
            try:
                async with sessions.begin() as db:
                    probe = await claim_recovery_probe(db, provider.id, UpstreamRetryOperation.KNOWLEDGE_EMBEDDING)
                    changed = await db.execute(
                        update(KnowledgeJob)
                        .where(
                            KnowledgeJob.id == job_id,
                            KnowledgeJob.lease_token == lease,
                            KnowledgeJob.state == KnowledgeJobState.EMBEDDING,
                        )
                        .values(reserved_tokens=reserved),
                    )
                    if changed.rowcount != 1:
                        raise KnowledgeProcessingError(KnowledgeFailure.CANCELLED)
            except UpstreamCoolingDown as exc:
                if offset or enhanced:
                    code = KnowledgeFailure.RATE_LIMIT if exc.status_code == 429 else KnowledgeFailure.UPSTREAM
                    raise KnowledgeProcessingError(code) from None
                raise
            try:
                result = await embed_texts(
                    model,
                    provider,
                    [value for _, value in batch],
                    dimensions=identity["dimensions"],
                    timeout_limit=settings.embedding_timeout,
                )
            except EmbeddingTemporaryError as exc:
                if offset or enhanced:
                    exc.allow_requeue = False
                raise
            finally:
                if probe is not None:
                    async with sessions.begin() as db:
                        await finish_recovery_probe(db, provider.id, UpstreamRetryOperation.KNOWLEDGE_EMBEDDING, probe)
            for (position, _), vector in zip(batch, result.vectors, strict=True):
                vectors_by_chunk.setdefault(position, []).append(vector)
            tokens += result.tokens or 0
            if result.cost is not None:
                cost = (cost or Decimal(0)) + result.cost
            async with sessions.begin() as db:
                await db.execute(
                    update(KnowledgeJob)
                    .where(KnowledgeJob.id == job_id, KnowledgeJob.lease_token == lease)
                    .values(embedding_tokens=tokens, estimated_cost=cost),
                )
            if (token_budget is not None and tokens > token_budget) or (budget is not None and cost is not None and cost > Decimal(budget)):
                raise KnowledgeProcessingError(KnowledgeFailure.BUDGET_EXCEEDED)
        for position, vectors in vectors_by_chunk.items():
            if len(vectors) == 1:
                changed_chunks[position].embedding = vectors[0]
            else:
                pooled = [sum(component) for component in zip(*vectors, strict=True)]
                changed_chunks[position].embedding = normalize_vectors([pooled], 1, identity["dimensions"])[0]
    else:
        await _job_stage(sessions, job_id, lease, KnowledgeJobState.EMBEDDING, skipped=True)
    await _job_stage(sessions, job_id, lease, KnowledgeJobState.INDEXING)
    native = (
        bool(chunks) and configuration["search_mode"] == KnowledgeSearchMode.HYBRID and settings.vector_backend == KnowledgeVectorBackend.PGVECTOR
    )
    if native:
        async with sessions.begin() as db:
            await prepare_native_vectors(db, configuration["embedding_identity"]["dimensions"])
    async with sessions.begin() as db:
        job = await db.scalar(select(KnowledgeJob).where(KnowledgeJob.id == job_id).with_for_update())
        index = await db.get(KnowledgeIndex, index_id)
        kb = await db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == index.knowledge_base_id).with_for_update())
        owner = await db.get(Admin, job.owner_id)
        if (
            owner is None
            or owner.status != 1
            or owner.is_deleted != 0
            or job.lease_token != lease
            or job.state != KnowledgeJobState.INDEXING
            or kb.is_deleted != 0
            or kb.revision != index.revision
        ):
            raise KnowledgeProcessingError(KnowledgeFailure.CANCELLED)
        if enhanced:
            identity = configuration["processing_identity"]
            model, provider = await load_processing_model(db, identity["model_id"])
            if processing_identity(model, provider) != identity:
                raise KnowledgeProcessingError(KnowledgeFailure.MODEL_UNAVAILABLE)
            token_budget = configuration["processing_token_budget"]
            if (token_budget is not None and (job.processing_tokens or 0) > token_budget) or (
                configuration["processing_cost_budget"] is not None
                and job.processing_estimated_cost is not None
                and job.processing_estimated_cost > Decimal(configuration["processing_cost_budget"])
            ):
                raise KnowledgeProcessingError(KnowledgeFailure.BUDGET_EXCEEDED)
        await remove_keyword_rows(db, index_id)
        db.add_all(chunks)
        await db.flush()
        await write_keyword_rows(db, chunks)
        if native:
            await write_native_vectors(db, index_id)
        index.configuration = {**configuration, "document_chunk_fingerprints": fingerprints}
        index.processing_metadata = document_metadata
        index.state, index.chunk_count = KnowledgeIndexState.READY, len(chunks)
        kb.active_index_id = index.id
        job.state, job.failure_code = KnowledgeJobState.COMPLETED, None
        job.progress = list(job.progress or []) + [
            {
                "stage": KnowledgeJobState.COMPLETED,
                "time": shanghai_now().isoformat(),
                "reused_documents": len(reused_versions),
                "reused_chunks": copied_chunk_count,
                "embedding_reused_chunks": reused_embeddings,
                "embedding_truncated_chunks": truncated_embeddings,
                "embedding_split_chunks": split_embeddings,
            },
        ]
        job.lease_token, job.lease_expires_at = None, None
        job.retry_at, job.retry_deadline_at = None, None


async def _finish_unpublished_job(
    db: AsyncSession,
    job: KnowledgeJob,
    code: KnowledgeFailure,
    fault: EmbeddingTemporaryError | UpstreamCoolingDown | None = None,
) -> None:
    """按可见故障和当前代确定终态或下次领取时间，保留已发布代。"""
    index = await db.get(KnowledgeIndex, job.index_id)
    kb = await db.get(KnowledgeBase, index.knowledge_base_id)
    owner = await db.get(Admin, job.owner_id)
    now = shanghai_now(naive=True)
    if job.state == KnowledgeJobState.CANCEL_REQUESTED or owner is None or owner.is_deleted != 0 or owner.status != 1 or kb is None or kb.is_deleted != 0:
        code = KnowledgeFailure.CANCELLED
    elif kb.revision != index.revision:
        code = KnowledgeFailure.SUPERSEDED
    cancelled = code in (KnowledgeFailure.CANCELLED, KnowledgeFailure.SUPERSEDED)
    retry_at = None
    if not cancelled and job.attempts < KNOWLEDGE_MAX_ATTEMPTS:
        if isinstance(fault, UpstreamCoolingDown) or isinstance(fault, EmbeddingTemporaryError) and fault.allow_requeue:
            deadline = job.retry_deadline_at or now + timedelta(seconds=KNOWLEDGE_RETRY_WINDOW_SECONDS)
            delay = max(fault.retry_after, retry_delay_seconds(job.attempts, KNOWLEDGE_RETRY_BASE_SECONDS))
            if delay < (deadline - now).total_seconds():
                retry_at = now + timedelta(seconds=delay)
                job.retry_deadline_at = deadline
        elif code == KnowledgeFailure.WORKER_INTERRUPTED and job.state in KNOWLEDGE_UNSENT_STAGES:
            if job.retry_deadline_at is None or now < job.retry_deadline_at:
                retry_at = now
    retry = retry_at is not None
    job.state = KnowledgeJobState.UPLOADED if retry else KnowledgeJobState.CANCELLED if cancelled else KnowledgeJobState.FAILED
    job.failure_code = code
    job.retry_at = retry_at
    if not retry:
        job.retry_deadline_at = None
    entry = {
        "stage": job.state,
        "attempt": job.attempts,
        "failure_code": code,
        "time": shanghai_datetime(now).isoformat(),
    }
    if retry_at is not None:
        entry["retry_at"] = shanghai_datetime(retry_at).isoformat()
    if fault is not None and not cancelled:
        entry["upstream_status"] = fault.status_code
        if isinstance(fault, UpstreamCoolingDown):
            entry["cooldown"] = True
        elif not retry or fault.retry_after > 0:
            identity = index.configuration["embedding_identity"]
            await open_cooldown(
                db,
                identity["provider_id"],
                UpstreamRetryOperation.KNOWLEDGE_EMBEDDING,
                fault.status_code,
                fault.retry_after if retry else max(4.0, fault.retry_after),
                now=now,
            )
    job.progress = list(job.progress or []) + [entry]
    job.lease_token, job.lease_expires_at = None, None
    index.state = KnowledgeIndexState.BUILDING if retry else KnowledgeIndexState.CANCELLED if cancelled else KnowledgeIndexState.FAILED
    await remove_keyword_rows(db, index.id)


async def _fail_knowledge_job(
    sessions: async_sessionmaker[AsyncSession],
    job_id: int,
    lease: str,
    code: KnowledgeFailure,
    fault: EmbeddingTemporaryError | UpstreamCoolingDown | None = None,
) -> None:
    """只收尾仍属于本 worker 的未发布代。"""
    async with sessions.begin() as db:
        job = await db.scalar(select(KnowledgeJob).where(KnowledgeJob.id == job_id, KnowledgeJob.lease_token == lease).with_for_update())
        if job is None or job.state == KnowledgeJobState.COMPLETED:
            return
        await _finish_unpublished_job(db, job, code, fault)


async def process_next_knowledge_job(
    sessions: async_sessionmaker[AsyncSession],
    *,
    settings: RetrievalSettings | None = None,
    pdf_runtime: dict | None = None,
) -> bool:
    """原子领取一个持久化任务，跨进程复用资源名额并处理到期重试。"""
    now = shanghai_now(naive=True)
    async with sessions.begin() as db:
        expired = (
            await db.scalars(select(KnowledgeJob).where(KnowledgeJob.lease_expires_at <= now, KnowledgeJob.lease_token.is_not(None)).with_for_update())
        ).all()
        for previous in expired:
            await _finish_unpublished_job(db, previous, KnowledgeFailure.WORKER_INTERRUPTED)
        await db.flush()
        now = shanghai_now(naive=True)
        eligible = or_(KnowledgeJob.retry_at.is_(None), KnowledgeJob.retry_at <= now)
        superseded = (KnowledgeJob.retry_at.is_not(None)) & (
            select(KnowledgeIndex.id)
            .join(KnowledgeBase, KnowledgeBase.id == KnowledgeIndex.knowledge_base_id)
            .where(KnowledgeIndex.id == KnowledgeJob.index_id, KnowledgeIndex.revision != KnowledgeBase.revision)
            .exists()
        )
        discard = or_(
            superseded,
            KnowledgeJob.state == KnowledgeJobState.CANCEL_REQUESTED,
            KnowledgeJob.attempts >= KNOWLEDGE_MAX_ATTEMPTS,
            KnowledgeJob.retry_deadline_at <= now,
        )
        selected = (
            await db.execute(
                select(KnowledgeJob, superseded.label("superseded"), discard.label("discard"))
                .where(
                    KnowledgeJob.lease_token.is_(None),
                    or_(
                        (KnowledgeJob.state == KnowledgeJobState.UPLOADED) & (eligible | superseded),
                        KnowledgeJob.state == KnowledgeJobState.CANCEL_REQUESTED,
                    ),
                    or_(discard, preparation_owner_has_capacity(KnowledgeJob.owner_id, now)),
                )
                .order_by(KnowledgeJob.id)
                .limit(1),
            )
        ).first()
        if selected is None:
            return False
        job, stale, discard_job = selected
        if discard_job:
            locked = await db.execute(
                update(KnowledgeJob)
                .where(KnowledgeJob.id == job.id, KnowledgeJob.lease_token.is_(None), KnowledgeJob.state == job.state, KnowledgeJob.attempts == job.attempts)
                .values(state=job.state),
            )
            if locked.rowcount != 1:
                return False
            code = KnowledgeFailure.SUPERSEDED if stale else KnowledgeFailure(job.failure_code) if job.failure_code else KnowledgeFailure.TIMEOUT
            await _finish_unpublished_job(db, job, code)
            return True
        deadline = job.retry_deadline_at
        try:
            slot = await acquire_tool_slot(db, job.owner_id, None, ToolLeaseKind.PREPARATION, KNOWLEDGE_JOB_TIMEOUT)
        except ToolCapacityError:
            return False
        lease, job_id = str(uuid4()), job.id
        claimed = await db.execute(
            update(KnowledgeJob)
            .where(
                KnowledgeJob.id == job.id,
                KnowledgeJob.lease_token.is_(None),
                KnowledgeJob.state == job.state,
                KnowledgeJob.attempts == job.attempts,
                eligible,
            )
            .values(
                lease_token=lease,
                lease_expires_at=now + timedelta(seconds=KNOWLEDGE_JOB_TIMEOUT + 30),
                attempts=KnowledgeJob.attempts + 1,
                retry_at=None,
            ),
        )
        if claimed.rowcount != 1:
            from sqlalchemy import delete

            await db.execute(delete(ToolExecutionLease).where(ToolExecutionLease.token == slot))
            return False
    settings = settings if settings is not None else RetrievalSettings.capture()
    task, watcher = (
        asyncio.create_task(_build_knowledge_index(sessions, job_id, lease, settings, pdf_runtime)),
        asyncio.create_task(_watch_job(sessions, job_id, lease)),
    )
    try:
        remaining = (deadline - shanghai_now(naive=True)).total_seconds() if deadline is not None else KNOWLEDGE_JOB_TIMEOUT
        async with asyncio.timeout(min(KNOWLEDGE_JOB_TIMEOUT, remaining)):
            completed, _ = await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
            for finished in completed:
                await finished
    except BaseException as exc:
        if isinstance(exc, UpstreamCoolingDown):
            code = KnowledgeFailure.RATE_LIMIT if exc.status_code == 429 else KnowledgeFailure.UPSTREAM
        elif isinstance(exc, KnowledgeProcessingError):
            code = exc.code
        elif isinstance(exc, asyncio.CancelledError):
            code = KnowledgeFailure.WORKER_INTERRUPTED
        elif isinstance(exc, TimeoutError):
            code = KnowledgeFailure.TIMEOUT
        else:
            code = KnowledgeFailure.PARSE_FAILED
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await _fail_knowledge_job(sessions, job_id, lease, code, exc if isinstance(exc, (EmbeddingTemporaryError, UpstreamCoolingDown)) else None)
        if isinstance(exc, asyncio.CancelledError):
            raise
    finally:
        watcher.cancel()
        with suppress(asyncio.CancelledError, KnowledgeProcessingError):
            await watcher
        await release_tool_slot(sessions, slot)
    return True


async def prune_stale_knowledge_indices(sessions: async_sessionmaker[AsyncSession]) -> tuple[int, int]:
    """保留活动代、最近两次历史发布及非终态 Run 的固定索引，逐批删除退役内容。"""
    pinned = (
        select(RunKnowledgeBase.id)
        .join(AgentRun, AgentRun.id == RunKnowledgeBase.run_id)
        .where(RunKnowledgeBase.index_id == KnowledgeIndex.id, AgentRun.state.not_in(TERMINAL_STATES), AgentRun.is_deleted == 0)
        .exists()
    )
    active = select(KnowledgeBase.id).where(KnowledgeBase.active_index_id == KnowledgeIndex.id).exists()
    ranked = (
        select(
            KnowledgeIndex.id,
            func.row_number().over(partition_by=KnowledgeIndex.knowledge_base_id, order_by=KnowledgeIndex.revision.desc()).label("position"),
        )
        .join(KnowledgeBase, KnowledgeBase.id == KnowledgeIndex.knowledge_base_id)
        .where(
            KnowledgeIndex.state == KnowledgeIndexState.READY,
            KnowledgeBase.is_deleted == 0,
            or_(KnowledgeBase.active_index_id.is_(None), KnowledgeBase.active_index_id != KnowledgeIndex.id),
        )
        .subquery()
    )
    async with sessions.begin() as db:
        candidates = (
            await db.scalars(
                select(KnowledgeIndex.id)
                .join(ranked, ranked.c.id == KnowledgeIndex.id)
                .where(ranked.c.position > 2, ~pinned)
                .order_by(KnowledgeIndex.id)
                .limit(20),
            )
        ).all()
        retired_count = 0
        if candidates:
            retired = await db.execute(
                update(KnowledgeIndex)
                .where(KnowledgeIndex.id.in_(candidates), KnowledgeIndex.state == KnowledgeIndexState.READY, ~pinned, ~active)
                .values(state=KnowledgeIndexState.RETIRED)
                .execution_options(synchronize_session=False),
            )
            retired_count = retired.rowcount
        chunk_ids = list(
            await db.scalars(
                select(KnowledgeChunk.id)
                .join(KnowledgeIndex, KnowledgeIndex.id == KnowledgeChunk.index_id)
                .where(KnowledgeIndex.state == KnowledgeIndexState.RETIRED)
                .order_by(KnowledgeChunk.id)
                .limit(500),
            )
        )
        await remove_keyword_chunks(db, chunk_ids)
        return retired_count, len(chunk_ids)


async def prune_deleted_knowledge_blobs(sessions) -> int:
    """逻辑删除先阻断读取，后台有界清除原始 Blob 并保留脱敏引用元数据。"""
    async with sessions() as db:
        artifacts = (
            await db.scalars(
                select(Artifact)
                .join(KnowledgeDocumentVersion, KnowledgeDocumentVersion.artifact_id == Artifact.id)
                .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeDocumentVersion.document_id)
                .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.knowledge_base_id)
                .where(or_(KnowledgeDocument.is_deleted != 0, KnowledgeBase.is_deleted != 0), Artifact.state == ArtifactState.READY)
                .limit(100),
            )
        ).all()
    removed = 0
    for artifact in artifacts:
        try:
            await delete_blob(artifact_root(), artifact.storage_key)
            async with sessions.begin() as db:
                await db.execute(update(Artifact).where(Artifact.id == artifact.id).values(state=ArtifactState.DELETED, is_deleted=1))
            removed += 1
        except Exception as exc:
            logger.warning("知识原文清理延后：{}", type(exc).__name__)
    async with sessions.begin() as db:
        deleted_documents = (
            select(KnowledgeDocument.id)
            .join(
                KnowledgeBase,
                KnowledgeBase.id == KnowledgeDocument.knowledge_base_id,
            )
            .where(or_(KnowledgeDocument.is_deleted != 0, KnowledgeBase.is_deleted != 0))
        )
        chunk_ids = list(
            (
                await db.scalars(
                    select(KnowledgeChunk.id)
                    .where(
                        KnowledgeChunk.document_id.in_(deleted_documents),
                    )
                    .limit(2000),
                )
            ).all(),
        )
        await remove_keyword_chunks(db, chunk_ids)
        version_ids = list(
            (
                await db.scalars(
                    select(KnowledgeDocumentVersion.id)
                    .where(
                        KnowledgeDocumentVersion.document_id.in_(deleted_documents),
                        KnowledgeDocumentVersion.extracted_text.is_not(None),
                    )
                    .limit(100),
                )
            ).all(),
        )
        if version_ids:
            await db.execute(delete(KnowledgeEnrichmentCache).where(KnowledgeEnrichmentCache.document_version_id.in_(version_ids)))
            await db.execute(
                update(KnowledgeDocumentVersion)
                .where(KnowledgeDocumentVersion.id.in_(version_ids))
                .values(extracted_text=None, blocks=None, processing_metadata={})
            )
    return removed
