# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 16:14:54
# @Author  : yangyuexiong
# @File    : memory_embeddings.py

"""为已授权的个人记忆生成向量，并隔离嵌入供应商故障。"""

import asyncio
import json
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256

import httpx
from loguru import logger
from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.retrieval_settings import RetrievalSettings
from app.core.custom_exception import CustomException
from app.core.enums import MemoryScope, UpstreamRetryOperation
from app.models.identity.admin import Admin
from app.models.base import shanghai_now
from app.models.models.model_catalog import ModelCatalog
from app.models.memory.personal_memory import MemorySettings, PersonalMemory
from app.models.models.provider_connection import ProviderConnection
from app.services.models.embedding_adapter import EmbeddingTemporaryError, embed_texts, embedding_identity, load_embedding_model
from app.services.knowledge.knowledge_parser import KnowledgeProcessingError
from app.services.memory.personal_memory import active_memory, usable_agent
from app.services.models.provider_retry_cooldown import UpstreamCoolingDown, claim_recovery_probe, finish_recovery_probe, open_cooldown

OPERATION = UpstreamRetryOperation.MEMORY_EMBEDDING
INDEX_TIMEOUT_SECONDS = 10
INDEX_LEASE_SECONDS = 60
INDEX_FAILURE_DELAY_SECONDS = 120
EMBEDDING_ERRORS = (KnowledgeProcessingError, UpstreamCoolingDown, TimeoutError, CustomException, httpx.InvalidURL, SQLAlchemyError)


@dataclass(frozen=True)
class MemoryEmbeddingModel:
    """当前已验证的模型连接及其固定的向量空间。"""

    model: ModelCatalog
    provider: ProviderConnection
    space: str


async def memory_embedding_model(db: AsyncSession, *, settings: RetrievalSettings | None = None) -> MemoryEmbeddingModel | None:
    """仅使用明确配置且已验证维度的嵌入模型。"""
    settings = settings if settings is not None else RetrievalSettings.capture()
    model_id = settings.memory_embedding_model_id
    if model_id is None:
        return None
    try:
        model, provider = await load_embedding_model(db, model_id)
    except KnowledgeProcessingError:
        return None
    identity = json.dumps(embedding_identity(model, provider), sort_keys=True)
    space = sha256(f"personal-memory-v1:{identity}".encode()).hexdigest()
    return MemoryEmbeddingModel(model, provider, space)


async def embed_memory_text(
    sessions: async_sessionmaker[AsyncSession],
    target: MemoryEmbeddingModel,
    text: str,
    *,
    timeout: float,
    settings: RetrievalSettings | None = None,
) -> list[float]:
    """执行一次嵌入请求，短暂故障触发个人记忆独立冷却。"""
    settings = settings if settings is not None else RetrievalSettings.capture()
    provider_id = target.provider.id
    async with sessions.begin() as db:
        probe = await claim_recovery_probe(db, provider_id, OPERATION)
    failure = None
    try:
        async with asyncio.timeout(timeout):
            result = await embed_texts(
                target.model,
                target.provider,
                [text],
                dimensions=target.model.embedding_dimensions,
                timeout_limit=settings.embedding_timeout,
            )
        return result.vectors[0]
    except EmbeddingTemporaryError as exc:
        failure = exc
        raise
    finally:
        if probe is not None or failure is not None:
            async with sessions.begin() as db:
                if probe is not None:
                    await finish_recovery_probe(db, provider_id, OPERATION, probe)
                if failure is not None:
                    await open_cooldown(db, provider_id, OPERATION, failure.status_code, max(5, failure.retry_after))


def _indexable():
    """仅在账号开启使用、记忆有效且指定 Agent 仍授权时生成向量。"""
    return (
        active_memory(),
        select(MemorySettings.owner_id)
        .where(MemorySettings.owner_id == PersonalMemory.owner_id, MemorySettings.allow_use.is_(True))
        .correlate(PersonalMemory)
        .exists(),
        select(Admin.id)
        .where(Admin.id == PersonalMemory.owner_id, Admin.status == 1, Admin.is_deleted == 0)
        .correlate(PersonalMemory)
        .exists(),
        or_(PersonalMemory.scope == MemoryScope.ACCOUNT, usable_agent(PersonalMemory.owner_id, PersonalMemory.agent_id)),
    )


async def _claim_memory(db: AsyncSession, target: MemoryEmbeddingModel, now, lease) -> PersonalMemory | None:
    """以可领取时间做原子领取，避免多个 Worker 重复发出同一条请求。"""
    eligible = (
        *_indexable(),
        or_(PersonalMemory.embedding_space.is_(None), PersonalMemory.embedding_space != target.space, PersonalMemory.embedding.is_(None)),
        or_(PersonalMemory.embedding_available_at.is_(None), PersonalMemory.embedding_available_at <= now),
    )
    row = await db.scalar(select(PersonalMemory).where(*eligible).order_by(PersonalMemory.updated_at.desc(), PersonalMemory.id).limit(1))
    if row is None:
        return None
    claimed = await db.execute(
        update(PersonalMemory)
        .where(PersonalMemory.id == row.id, PersonalMemory.version == row.version, *eligible)
        .values(embedding_available_at=lease)
        .execution_options(synchronize_session=False),
    )
    return row if claimed.rowcount == 1 else None


async def process_next_memory_embedding(sessions: async_sessionmaker[AsyncSession], *, settings: RetrievalSettings | None = None) -> bool:
    """处理一个记忆版本，发布前复核授权、版本、租约及向量空间。"""
    settings = settings if settings is not None else RetrievalSettings.capture()
    if settings.memory_embedding_model_id is None:
        return False
    now = shanghai_now(naive=True)
    lease = now + timedelta(seconds=INDEX_LEASE_SECONDS)
    async with sessions.begin() as db:
        target = await memory_embedding_model(db, settings=settings)
        if target is None:
            return False
        row = await _claim_memory(db, target, now, lease)
        if row is None:
            return False
    held = (
        PersonalMemory.id == row.id,
        PersonalMemory.version == row.version,
        PersonalMemory.embedding_available_at == lease,
    )
    async with sessions() as db:
        current = await memory_embedding_model(db, settings=settings)
        if current is None or current.space != target.space or not await db.scalar(select(PersonalMemory.id).where(*held, *_indexable())):
            return False
    try:
        vector = await embed_memory_text(sessions, current, f"{row.title}\n{row.memory_text}", timeout=INDEX_TIMEOUT_SECONDS, settings=settings)
    except EMBEDDING_ERRORS as exc:
        retry_at = shanghai_now(naive=True) + timedelta(seconds=INDEX_FAILURE_DELAY_SECONDS)
        async with sessions.begin() as db:
            await db.execute(update(PersonalMemory).where(*held).values(embedding_available_at=retry_at))
        logger.info("个人记忆向量生成延后 error_type={}", type(exc).__name__)
        return False
    async with sessions.begin() as db:
        current = await memory_embedding_model(db, settings=settings)
        if current is None or current.space != target.space or shanghai_now(naive=True) >= lease:
            return False
        published = await db.execute(
            update(PersonalMemory)
            .where(*held, *_indexable())
            .values(embedding=vector, embedding_space=target.space, embedding_available_at=None),
        )
        return published.rowcount == 1
