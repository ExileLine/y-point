# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 20:21:00
# @Author  : yangyuexiong
# @File    : workspace_retention.py

"""已删除工作区的派发与预算记录保留期。"""

from datetime import timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_config
from app.models.runs.agent_run import AgentRun
from app.models.base import shanghai_now
from app.models.workspace.workspace_thread import (
    WorkspaceDispatch,
    WorkspaceDispatchProjection,
    WorkspaceModelReservation,
    WorkspacePageProjection,
    WorkspaceSnapshotRevision,
    WorkspaceThread,
    WorkspaceTurnBudget,
    WorkspaceTurnProjection,
)

WORKSPACE_RETENTION_BATCH_SIZE = 100


async def prune_deleted_workspace_threads(session_factory: async_sessionmaker[AsyncSession], *, retention_days: int | None = None) -> int:
    """在同一事务保留文件授权所需的轮次归属，再回收过期元数据。"""
    if retention_days is None:
        retention_days = get_config().WORKSPACE_DELETED_THREAD_RETENTION_DAYS
    cutoff = shanghai_now() - timedelta(days=retention_days)
    models = (WorkspaceDispatch, WorkspaceDispatchProjection, WorkspaceTurnBudget, WorkspaceModelReservation, WorkspaceTurnProjection, WorkspacePageProjection)
    async with session_factory.begin() as db:
        thread_ids = list(await db.scalars(
            select(WorkspaceThread.id)
            .where(
                WorkspaceThread.is_deleted == 1,
                WorkspaceThread.updated_at < cutoff,
                or_(
                    *(select(model.thread_id).where(model.thread_id == WorkspaceThread.id).exists() for model in models),
                    select(WorkspaceSnapshotRevision.scope).where(WorkspaceSnapshotRevision.scope == WorkspaceThread.id).exists(),
                ),
            )
            .order_by(WorkspaceThread.updated_at, WorkspaceThread.id)
            .limit(WORKSPACE_RETENTION_BATCH_SIZE)
            .with_for_update(skip_locked=True),
        ))
        if not thread_ids:
            return 0
        dispatches = select(WorkspaceDispatch).where(WorkspaceDispatch.thread_id.in_(thread_ids))
        origin = dispatches.where(WorkspaceDispatch.fallback_run_id == AgentRun.id)
        await db.execute(
            update(AgentRun)
            .where(AgentRun.id.in_(dispatches.with_only_columns(WorkspaceDispatch.fallback_run_id)))
            .values(
                workspace_fallback_thread_id=origin.with_only_columns(WorkspaceDispatch.thread_id).scalar_subquery(),
                workspace_fallback_turn=origin.with_only_columns(WorkspaceDispatch.turn).scalar_subquery(),
                update_time=AgentRun.update_time,
                update_timestamp=AgentRun.update_timestamp,
            )
            .execution_options(synchronize_session=False),
        )
        for model in models:
            await db.execute(delete(model).where(model.thread_id.in_(thread_ids)))
        await db.execute(delete(WorkspaceSnapshotRevision).where(WorkspaceSnapshotRevision.scope.in_(thread_ids)))
        return len(thread_ids)
