# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 09:34:17
# @Author  : yangyuexiong
# @File    : knowledge_management.py

"""知识库管理、索引任务和文档访问的业务事务。"""

import asyncio
import time
from contextlib import suppress
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from app.core.retrieval_settings import RetrievalSettings
from app.core.custom_exception import CustomException
from app.core.enums import KnowledgeIndexState, KnowledgeJobState, ModelCapability, ToolLeaseKind, KnowledgePdfMode, ArtifactState, KnowledgeSourceKind
from app.models.identity.admin import Admin
from app.models.artifacts.artifact import Artifact
from app.models.base import shanghai_now
from app.models.knowledge.knowledge import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeIndex,
    KnowledgeJob,
    KnowledgeRetrieval,
    KnowledgeShare,
)
from app.schemas.knowledge.knowledge import KnowledgeCreateIn, KnowledgeRevisionIn, KnowledgeSearchIn, KnowledgeShareIn, KnowledgeUpdateIn
from app.services.artifacts.artifact_store import ArtifactValidationError, artifact_read_max_bytes, artifact_root, enforce_owner_quota, save_upload
from app.services.models.embedding_adapter import embed_texts, embedding_identity, load_embedding_model
from app.services.identity.identity import audit
from app.services.knowledge.knowledge import (
    TERMINAL_KNOWLEDGE_JOBS,
    cancel_knowledge_runs,
    enqueue_knowledge_index,
    knowledge_access,
    load_document_processing_preview,
    read_knowledge_citation,
    remove_knowledge_document,
    require_knowledge_base,
    search_knowledge,
    validate_knowledge_configuration,
)
from app.services.knowledge.knowledge_parser import KnowledgeProcessingError, render_pdf_page_isolated
from app.schemas.knowledge.knowledge import KnowledgeDocumentOptions
from pydantic import ValidationError
from app.services.knowledge.knowledge_formats import ROUTED_MEDIA_TYPES
from app.services.artifacts.private_blob_store import delete_blob, read_blob
from app.services.tools.tool_execution import ToolCapacityError, tool_execution_slot
from app.services.runs.run_manager import RunNotFoundError, get_owned_run
from app.services.knowledge.knowledge_jobs import KNOWLEDGE_MAX_ATTEMPTS
from app.services.agents.agent_access import can_access_run_agent
from app.models.models.provider_connection import ProviderConnection
from app.models.models.model_catalog import ModelCatalog
from starlette.datastructures import UploadFile


SUPPORTED_KNOWLEDGE_TYPES = ROUTED_MEDIA_TYPES | frozenset(
    {
        "text/plain",
        "text/markdown",
        "text/csv",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    },
)


async def _owned_job(db: AsyncSession, job_id: int, owner_id: int) -> KnowledgeJob:
    """任务进度和管理只允许所属知识库创建者，未授权统一 404。"""
    job = await db.get(KnowledgeJob, job_id)
    if job is None or job.owner_id != owner_id:
        raise CustomException(status_code=404, custom_code=10002, detail="知识任务不存在")
    return job


async def _cancel_index_jobs(db: AsyncSession, knowledge_base_id: int) -> None:
    """标记资源的未终结任务取消，实际清理由任务收尾执行。"""
    indices = select(KnowledgeIndex.id).where(KnowledgeIndex.knowledge_base_id == knowledge_base_id)
    await db.execute(
        update(KnowledgeJob)
        .where(KnowledgeJob.index_id.in_(indices), KnowledgeJob.state.not_in(TERMINAL_KNOWLEDGE_JOBS))
        .values(state=KnowledgeJobState.CANCEL_REQUESTED),
    )


async def create_knowledge_base(body: KnowledgeCreateIn, actor: Admin, db: AsyncSession):
    """校验分块和嵌入配置，创建默认私有且尚无索引的知识库。"""
    await validate_knowledge_configuration(db, body.model_dump())
    item = KnowledgeBase(owner_id=actor.id, **body.model_dump())
    db.add(item)
    await db.flush()
    audit(db, "knowledge.created", actor_id=actor.id, target_id=item.id)
    await db.commit()
    return item.to_dict()


async def list_knowledge_bases(page: int, page_size: int, actor: Admin, db: AsyncSession):
    """分页返回实际用户有权访问的知识库，不通过 Agent 共享推导权限。"""
    from sqlalchemy import func

    condition = knowledge_access(actor.id)
    items = (await db.scalars(select(KnowledgeBase).where(condition).order_by(KnowledgeBase.id.desc()).offset((page - 1) * page_size).limit(page_size))).all()
    total = await db.scalar(select(func.count()).select_from(KnowledgeBase).where(condition))
    return {
        "items": [item.to_dict() for item in items],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


async def get_knowledge_job(job_id: int, actor: Admin, db: AsyncSession):
    """返回脱敏阶段、尝试次数及嵌入用量，不返回租约令牌。"""
    job = await _owned_job(db, job_id, actor.id)
    return job.to_dict(exclude={"lease_token"})


async def cancel_knowledge_job(job_id: int, actor: Admin, db: AsyncSession):
    """幂等请求取消任务，保留既有完整活动索引。"""
    await _owned_job(db, job_id, actor.id)
    await db.execute(
        update(KnowledgeJob)
        .where(KnowledgeJob.id == job_id, KnowledgeJob.state.not_in(TERMINAL_KNOWLEDGE_JOBS))
        .values(state=KnowledgeJobState.CANCEL_REQUESTED),
    )
    await db.commit()


async def retry_knowledge_job(job_id: int, expected_attempts: int, actor: Admin, db: AsyncSession):
    """仅重试仍是最新期望代的任务，过期配置必须创建新代，最多三次尝试。"""
    job = await _owned_job(db, job_id, actor.id)
    index = await db.get(KnowledgeIndex, job.index_id)
    kb = await require_knowledge_base(db, index.knowledge_base_id, actor.id, manage=True)
    if index.revision != kb.revision or job.attempts >= KNOWLEDGE_MAX_ATTEMPTS:
        raise CustomException(status_code=409, custom_code=10005, detail="任务已过期或达到重试上限，请重建索引")
    result = await db.execute(
        update(KnowledgeJob)
        .where(
            KnowledgeJob.id == job_id,
            KnowledgeJob.attempts == expected_attempts,
            KnowledgeJob.attempts < KNOWLEDGE_MAX_ATTEMPTS,
            KnowledgeJob.state.in_([KnowledgeJobState.FAILED, KnowledgeJobState.CANCELLED]),
            KnowledgeJob.lease_token.is_(None),
            select(KnowledgeBase.id).where(KnowledgeBase.id == kb.id, KnowledgeBase.revision == index.revision, KnowledgeBase.is_deleted == 0).exists(),
        )
        .values(
            state=KnowledgeJobState.UPLOADED,
            failure_code=None,
            retry_at=None,
            retry_deadline_at=None,
            progress=list(job.progress or [])
            + [
                {
                    "stage": KnowledgeJobState.UPLOADED,
                    "attempt": expected_attempts,
                    "manual_retry": True,
                    "time": shanghai_now().isoformat(),
                },
            ],
        ),
    )
    if result.rowcount != 1:
        raise CustomException(status_code=409, custom_code=10005, detail="任务状态已变化或当前不可重试")
    index.state = KnowledgeIndexState.BUILDING
    audit(db, "knowledge.job.retried", actor_id=actor.id, target_id=job_id)
    await db.commit()


async def get_knowledge_base(knowledge_base_id: int, actor: Admin, db: AsyncSession):
    """返回当前配置及活动代，构建中配置不覆盖可用旧代。"""
    item = await require_knowledge_base(db, knowledge_base_id, actor.id)
    return item.to_dict()


async def update_knowledge_base(knowledge_base_id: int, body: KnowledgeUpdateIn, actor: Admin, db: AsyncSession, *, pdf_runtime: dict | None = None):
    """完整替换配置，模型或维度改变时必须成功构建新代后切换。"""
    item = await require_knowledge_base(db, knowledge_base_id, actor.id, manage=True, lock=True)
    values = body.model_dump(exclude={"expected_revision"})
    await validate_knowledge_configuration(db, values)
    for key, value in values.items():
        setattr(item, key, value)
    job = await enqueue_knowledge_index(db, item, body.expected_revision, pdf_runtime=pdf_runtime)
    audit(db, "knowledge.updated", actor_id=actor.id, target_id=item.id)
    await db.commit()
    return {
        "knowledge_base": item.to_dict(),
        "job_id": job.id,
    }


async def delete_knowledge_base(knowledge_base_id: int, expected_revision: int, actor: Admin, db: AsyncSession):
    """逻辑删除先于后台文件清理，并取消任务和受影响运行。"""
    item = await require_knowledge_base(db, knowledge_base_id, actor.id, manage=True, lock=True)
    changed = await db.execute(
        update(KnowledgeBase)
        .where(KnowledgeBase.id == item.id, KnowledgeBase.revision == expected_revision)
        .values(is_deleted=1, revision=expected_revision + 1),
    )
    if changed.rowcount != 1:
        raise CustomException(status_code=409, custom_code=10005, detail="知识库版本已变化")
    await _cancel_index_jobs(db, item.id)
    await cancel_knowledge_runs(db, item.id)
    audit(db, "knowledge.deleted", actor_id=actor.id, target_id=item.id)
    await db.commit()


async def share_knowledge_base(knowledge_base_id: int, body: KnowledgeShareIn, actor: Admin, db: AsyncSession):
    """共享仅授予知识查询，不授予文档或配置管理权限。"""
    await require_knowledge_base(db, knowledge_base_id, actor.id, manage=True, lock=True)
    user = await db.get(Admin, body.user_id)
    if user is None or user.is_deleted != 0 or user.status != 1 or user.id == actor.id:
        raise CustomException(status_code=400, custom_code=10006, detail="共享用户不可用")
    existing = await db.scalar(select(KnowledgeShare).where(KnowledgeShare.knowledge_base_id == knowledge_base_id, KnowledgeShare.user_id == body.user_id))
    if existing is None:
        db.add(KnowledgeShare(knowledge_base_id=knowledge_base_id, user_id=body.user_id))
    audit(db, "knowledge.shared", actor_id=actor.id, target_id=knowledge_base_id)
    await db.commit()


async def list_knowledge_shares(knowledge_base_id: int, actor: Admin, db: AsyncSession):
    """仅创建者可查看授权名单。"""
    await require_knowledge_base(db, knowledge_base_id, actor.id, manage=True)
    users = list((await db.scalars(select(KnowledgeShare.user_id).where(KnowledgeShare.knowledge_base_id == knowledge_base_id))).all())
    return {
        "user_ids": users,
    }


async def revoke_knowledge_share(knowledge_base_id: int, user_id: int, actor: Admin, db: AsyncSession):
    """当前权限即时生效，旧运行快照不能绕过撤销。"""
    await require_knowledge_base(db, knowledge_base_id, actor.id, manage=True, lock=True)
    await db.execute(delete(KnowledgeShare).where(KnowledgeShare.knowledge_base_id == knowledge_base_id, KnowledgeShare.user_id == user_id))
    await cancel_knowledge_runs(db, knowledge_base_id, actor_id=user_id)
    audit(db, "knowledge.share_revoked", actor_id=actor.id, target_id=knowledge_base_id)
    await db.commit()


async def upload_knowledge_document(
    db,
    actor_id: int,
    knowledge_base_id: int,
    file: UploadFile,
    expected_revision: int,
    document_id: int | None = None,
    processing_options: str | None = None,
    *,
    pdf_runtime: dict | None = None,
):
    """保存原始文件及上传版本和任务，解析与嵌入完全交给独立 worker。"""
    await require_knowledge_base(db, knowledge_base_id, actor_id, manage=True)
    try:
        options = KnowledgeDocumentOptions.model_validate_json(processing_options) if processing_options is not None else None
    except ValidationError:
        raise CustomException(status_code=422, custom_code=10006, detail="文档处理选项无效，请检查策略、工作表名称及表头行数") from None
    saved = None
    try:
        saved = await save_upload(file, actor_id, artifact_root(), max_bytes=10 * 1024 * 1024, allow_csv=True, allow_knowledge=True)
        artifact, _ = saved
        if artifact.media_type not in SUPPORTED_KNOWLEDGE_TYPES:
            raise CustomException(
                status_code=400,
                custom_code=10006,
                detail="知识文档支持 TXT、Markdown、PDF、DOCX、XLSX、CSV、HTML、JSON、YAML、PPTX；文本须使用 UTF-8",
            )
        item = await require_knowledge_base(db, knowledge_base_id, actor_id, manage=True, lock=True)
        if item.revision != expected_revision:
            raise CustomException(status_code=409, custom_code=10005, detail="知识库版本已变化")
        document = await db.get(KnowledgeDocument, document_id) if document_id is not None else None
        if document_id is not None and (document is None or document.knowledge_base_id != item.id or document.is_deleted != 0):
            raise CustomException(status_code=404, custom_code=10002, detail="知识文档不存在")
        if document is None:
            duplicate = await db.scalar(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.knowledge_base_id == item.id,
                    KnowledgeDocument.filename == artifact.filename,
                    KnowledgeDocument.is_deleted == 0,
                ),
            )
            document = duplicate
        if document is not None:
            previous = await db.scalar(
                select(KnowledgeDocumentVersion).where(
                    KnowledgeDocumentVersion.document_id == document.id,
                    KnowledgeDocumentVersion.version == document.current_version,
                ),
            )
            previous_options = KnowledgeDocumentOptions.model_validate(document.processing_options or {})
            if previous.sha256 == artifact.sha256 and (options is None or previous_options == options):
                await delete_blob(artifact_root(), artifact.storage_key)
                saved[1].unlink(missing_ok=True)
                return {
                    "document": document.to_dict(),
                    "revision": item.revision,
                    "deduplicated": True,
                    "job_id": None,
                }
            if document_id is None:
                raise CustomException(status_code=409, custom_code=10005, detail="同名文档已存在，请使用更新接口")
            document.current_version += 1
            document.filename = artifact.filename
        else:
            document = KnowledgeDocument(knowledge_base_id=item.id, filename=artifact.filename)
            db.add(document)
            await db.flush()
        effective_options = options or KnowledgeDocumentOptions.model_validate(document.processing_options or {})
        if artifact.media_type not in {"text/csv", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"} and (
            effective_options.sheet_names or effective_options.header_rows != 1
        ):
            raise CustomException(status_code=422, custom_code=10006, detail="工作表选择和多行表头仅适用于 XLSX / CSV")
        if artifact.media_type == "text/csv" and effective_options.sheet_names:
            raise CustomException(status_code=422, custom_code=10006, detail="CSV 没有工作表，请清空工作表选择")
        if artifact.media_type != "application/pdf" and effective_options.pdf_mode != KnowledgePdfMode.AUTO:
            raise CustomException(status_code=422, custom_code=10006, detail="PDF 提取方式仅适用于 PDF 文件")
        if options is not None:
            document.processing_options = options.model_dump(mode="json")
        await enforce_owner_quota(db, actor_id, add_count=1, add_bytes=artifact.byte_size)
        artifact.expires_at = None
        db.add(artifact)
        db.add(
            KnowledgeDocumentVersion(
                document_id=document.id,
                version=document.current_version,
                artifact_id=artifact.id,
                sha256=artifact.sha256,
                filename=artifact.filename,
                media_type=artifact.media_type,
                byte_size=artifact.byte_size,
            ),
        )
        job = await enqueue_knowledge_index(db, item, expected_revision, pdf_runtime=pdf_runtime)
        audit(db, "knowledge.document_uploaded", actor_id=actor_id, target_id=document.id)
        await db.commit()
        return {
            "document": document.to_dict(),
            "revision": item.revision,
            "job_id": job.id,
            "deduplicated": False,
        }
    except BaseException as exc:
        await db.rollback()
        if saved is not None:
            with suppress(Exception):
                await delete_blob(artifact_root(), saved[0].storage_key)
                saved[1].unlink(missing_ok=True)
        if isinstance(exc, ArtifactValidationError):
            raise CustomException(status_code=400, custom_code=10006, detail=str(exc)) from None
        raise


async def list_knowledge_documents(knowledge_base_id: int, actor: Admin, db: AsyncSession):
    """知识库最多一百份文档，列表不返回原文或内部文件存储键。"""
    await require_knowledge_base(db, knowledge_base_id, actor.id)
    rows = (
        await db.scalars(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.knowledge_base_id == knowledge_base_id, KnowledgeDocument.is_deleted == 0)
            .order_by(KnowledgeDocument.id),
        )
    ).all()
    return [item.to_dict() for item in rows]


async def read_knowledge_pdf_page(knowledge_base_id: int, chunk_id: int, actor: Admin, db: AsyncSession):
    """按片段定位不可变版本，渲染前后鉴权，不暴露存储键且不缓存图片。"""
    citation = await read_knowledge_citation(db, actor.id, knowledge_base_id, chunk_id)
    if citation["page"] is None or (citation.get("source_locator") or {}).get("kind") != KnowledgeSourceKind.PDF:
        raise CustomException(status_code=404, custom_code=10002, detail="该引用没有 PDF 原页")
    version = await db.scalar(
        select(KnowledgeDocumentVersion).where(
            KnowledgeDocumentVersion.document_id == citation["document_id"],
            KnowledgeDocumentVersion.version == citation["document_version"],
        ),
    )
    artifact = await db.get(Artifact, version.artifact_id) if version is not None else None
    if artifact is None or artifact.is_deleted != 0 or artifact.state != ArtifactState.READY or version.media_type != "application/pdf":
        raise CustomException(status_code=404, custom_code=10002, detail="PDF 原始文件不可用")
    key, actor_id = artifact.storage_key, actor.id
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    await db.rollback()
    try:
        async with tool_execution_slot(sessions, actor_id, None, ToolLeaseKind.CALL, 45):
            content = await read_blob(artifact_root(), key, max_bytes=artifact_read_max_bytes())
            image = await asyncio.wait_for(render_pdf_page_isolated(content, citation["page"]), timeout=40)
    except ToolCapacityError:
        raise CustomException(status_code=429, custom_code=10005, detail="PDF 预览并发已满，请稍后重试") from None
    except (KnowledgeProcessingError, TimeoutError, OSError):
        raise CustomException(status_code=409, custom_code=10005, detail="PDF 原页暂不可读取，请检查文件或稍后重试") from None
    await read_knowledge_citation(db, actor_id, knowledge_base_id, chunk_id)
    return image


async def preview_knowledge_document(knowledge_base_id: int, document_id: int, after: int, limit: int, actor: Admin, db: AsyncSession):
    """只读取活动代，原文、模型解释和表格来源分别返回，不触发解析或模型请求。"""
    result = await load_document_processing_preview(db, actor.id, knowledge_base_id, document_id, after, limit)
    return result


async def delete_knowledge_document(
    knowledge_base_id: int,
    document_id: int,
    expected_revision: int,
    actor: Admin,
    db: AsyncSession,
    *,
    pdf_runtime: dict | None = None,
):
    """逻辑删除立即阻断旧代访问；模型无效时保留删除结果并提示修复后重建。"""
    item = await require_knowledge_base(db, knowledge_base_id, actor.id, manage=True, lock=True)
    document = await db.get(KnowledgeDocument, document_id)
    if document is None or document.knowledge_base_id != item.id or document.is_deleted != 0:
        raise CustomException(status_code=404, custom_code=10002, detail="知识文档不存在")
    await _cancel_index_jobs(db, item.id)
    job, rebuild_reason = await remove_knowledge_document(db, item, document, expected_revision, pdf_runtime=pdf_runtime)
    await cancel_knowledge_runs(db, item.id)
    audit(db, "knowledge.document_deleted", actor_id=actor.id, target_id=document_id)
    await db.commit()
    return {
        "revision": item.revision,
        "job_id": job.id if job is not None else None,
        "rebuild_required": job is None,
        "rebuild_reason": rebuild_reason,
    }


async def rebuild_knowledge_index(knowledge_base_id: int, body: KnowledgeRevisionIn, actor: Admin, db: AsyncSession, *, pdf_runtime: dict | None = None):
    """保存当前配置和完整文档版本清单，构建失败不替换既有活动代。"""
    item = await require_knowledge_base(db, knowledge_base_id, actor.id, manage=True, lock=True)
    job = await enqueue_knowledge_index(db, item, body.expected_revision, pdf_runtime=pdf_runtime)
    await db.commit()
    return {
        "revision": item.revision,
        "job_id": job.id,
    }


async def list_knowledge_jobs(knowledge_base_id: int, actor: Admin, db: AsyncSession):
    """只向创建者返回最近五十项脱敏任务状态。"""
    await require_knowledge_base(db, knowledge_base_id, actor.id, manage=True)
    indices = select(KnowledgeIndex.id).where(KnowledgeIndex.knowledge_base_id == knowledge_base_id)
    jobs = (await db.scalars(select(KnowledgeJob).where(KnowledgeJob.index_id.in_(indices)).order_by(KnowledgeJob.id.desc()).limit(50))).all()
    return [job.to_dict(exclude={"lease_token"}) for job in jobs]


async def search_knowledge_base(
    knowledge_base_id: int, body: KnowledgeSearchIn, actor: Admin, db: AsyncSession, *, settings: RetrievalSettings | None = None,
):
    """按当前活动代查询，混合检索失败时可显式选择只用关键词，不静默改变策略。"""
    item = await require_knowledge_base(db, knowledge_base_id, actor.id)
    indices = [item.active_index_id] if item.active_index_id is not None else []
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    try:
        settings = settings if settings is not None else RetrievalSettings.capture()
        timeout = settings.search_timeout
        async with tool_execution_slot(sessions, actor.id, None, ToolLeaseKind.CALL, timeout):
            result = await asyncio.wait_for(search_knowledge(sessions, actor.id, indices, body, settings=settings), timeout=timeout)
    except ToolCapacityError:
        raise CustomException(status_code=429, custom_code=10005, detail="知识检索资源并发已满") from None
    except TimeoutError:
        raise CustomException(status_code=504, custom_code=10005, detail="知识检索超时") from None
    except ValueError:
        raise CustomException(status_code=409, custom_code=10005, detail="知识检索后端不可用或超过预算") from None
    return result


async def get_knowledge_citation(knowledge_base_id: int, chunk_id: int, index_id: int | None, actor: Admin, db: AsyncSession):
    """每次读取重新验证当前权限和文档删除状态。"""
    result = await read_knowledge_citation(db, actor.id, knowledge_base_id, chunk_id, index_id=index_id)
    return result


async def verify_embedding_model(model_id: int, actor: Admin, db: AsyncSession, *, settings: RetrievalSettings | None = None):
    """文本能力不能替代嵌入验证，只保存实际通过的维度，不返回向量或凭据。"""
    started, failure, dimensions = time.monotonic(), None, None
    probed_identity = None
    try:
        model, provider = await load_embedding_model(db, model_id, verified=False)
        probed_identity = embedding_identity(model, provider)
        sessions = async_sessionmaker(db.bind, expire_on_commit=False)
        async with tool_execution_slot(sessions, actor.id, None, ToolLeaseKind.CALL, 60):
            settings = settings if settings is not None else RetrievalSettings.capture()
            result = await embed_texts(model, provider, ["知识检索验证", "文档引用核对"], dimensions=None, timeout_limit=settings.embedding_timeout)
        dimensions = len(result.vectors[0])
    except KnowledgeProcessingError as exc:
        failure = exc.code
    except ToolCapacityError:
        raise CustomException(status_code=429, custom_code=10005, detail="嵌入探测资源并发已满") from None
    model = await db.scalar(select(ModelCatalog).where(ModelCatalog.id == model_id).with_for_update().execution_options(populate_existing=True))
    if probed_identity is not None:
        provider = (
            await db.scalar(
                select(ProviderConnection).where(ProviderConnection.id == model.provider_id).with_for_update().execution_options(populate_existing=True),
            )
            if model is not None
            else None
        )
        if (
            model is None
            or provider is None
            or embedding_identity(model, provider) != probed_identity
            or model.status != 1
            or provider.status != 1
            or provider.is_deleted != 0
        ):
            raise CustomException(status_code=409, custom_code=10005, detail="探测期间模型配置已变化，请重新验证")
    if model is None or model.is_deleted != 0:
        raise CustomException(status_code=404, custom_code=10002, detail="模型不存在")
    verified = set(model.verified_capabilities or []) - {ModelCapability.EMBEDDING}
    if failure is None:
        verified.add(ModelCapability.EMBEDDING)
        model.capabilities = list(dict.fromkeys([*(model.capabilities or []), ModelCapability.EMBEDDING]))
    model.verified_capabilities = sorted(verified)
    model.embedding_dimensions = dimensions
    model.capabilities_verified = bool(model.capabilities) and set(model.capabilities).issubset(verified)
    audit(db, "model.embedding_tested", actor_id=actor.id, target_id=model_id)
    await db.commit()
    return {
        "success": failure is None,
        "failure_code": failure,
        "dimensions": dimensions,
        "latency_ms": round((time.monotonic() - started) * 1000),
    }


async def list_run_knowledge_retrievals(run_id: str, after_id: int, actor: Admin, db: AsyncSession):
    """仅运行所有者读取有界审计，不返回查询正文、向量、文档原文或凭据。"""
    try:
        run = await get_owned_run(db, run_id, actor.id)
    except RunNotFoundError:
        raise CustomException(status_code=404, custom_code=10002, detail="运行不存在") from None
    if not await can_access_run_agent(db, run.agent_id, actor.id):
        raise CustomException(status_code=404, custom_code=10002, detail="运行不存在")
    rows = (
        await db.scalars(
            select(KnowledgeRetrieval)
            .where(
                KnowledgeRetrieval.run_id == run_id,
                KnowledgeRetrieval.owner_id == actor.id,
                KnowledgeRetrieval.id > after_id,
            )
            .order_by(KnowledgeRetrieval.id)
            .limit(50),
        )
    ).all()
    return [row.to_dict() for row in rows]
