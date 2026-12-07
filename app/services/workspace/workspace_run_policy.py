# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:25:15
# @Author  : yangyuexiong
# @File    : workspace_run_policy.py

"""工作区使用运行生命周期扩展来管理整轮预算、排队和后继步骤。"""

from collections.abc import Awaitable, Callable
from functools import partial

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import get_config
from app.core.workspace_settings import SharedModelLimits
from app.core.enums import RunRuntimeFailureReason, RunState, WorkspaceCoordination
from app.models.runs.agent_run import AgentRun
from app.models.sessions.agent_session import AgentSession
from app.models.models.model_catalog import ModelCatalog
from app.models.workspace.workspace_thread import WorkspaceDispatch
from app.services.workspace.workspace_budget import (
    WorkspaceBudgetExceeded,
    check_run_token_reservation,
    reserve_run_model,
    reserve_workspace_model,
    settle_workspace_model,
)
from app.services.workspace.workspace_handoff import workspace_origin

WORKSPACE_SLOT_STATES = (RunState.RUNNING, RunState.CANCEL_REQUESTED)


async def guard_workspace_model_call(
    db: AsyncSession,
    run: AgentRun,
    estimated_input: int | None,
    *,
    limits: SharedModelLimits | None = None,
):
    """统一记录本次模型预留，工作区调用同时原子占用其主轮次额度。"""
    limits = limits if limits is not None else SharedModelLimits.capture()
    model = await db.get(ModelCatalog, run.model_id) if run.model_id is not None else None
    await check_run_token_reservation(db, run, model, estimated_input)
    identity = await workspace_origin(db, run)
    reservation_id = None
    try:
        if identity is not None:
            reservation_id = await reserve_workspace_model(
                db,
                identity,
                model,
                estimated_input=estimated_input,
                max_output=run.agent_max_output_tokens,
                run=run,
                limits=limits,
            )
        if reservation_id is None:
            reservation_id = await reserve_run_model(db, run, estimated_input, model=model, limits=limits)
    except WorkspaceBudgetExceeded as exc:
        return str(exc)
    return partial(settle_workspace_model, reservation_id=reservation_id) if reservation_id is not None else None


async def cancel_workspace_successors(
    db: AsyncSession,
    run: AgentRun,
    cancel: Callable[[AgentRun, str], Awaitable[None]],
) -> None:
    """前序工作区步骤失败时在同一事务取消排队的后继。"""
    if run.workspace_step is None or run.state == RunState.COMPLETED:
        return
    next_step = await db.scalar(
        select(AgentRun)
        .where(AgentRun.workspace_predecessor_id == run.id, AgentRun.owner_id == run.owner_id, AgentRun.state == RunState.QUEUED)
        .with_for_update(),
    )
    if next_step is not None:
        await cancel(next_step, RunRuntimeFailureReason.WORKSPACE_DEPENDENCY_FAILED)


async def reserve_workspace_slot(db: AsyncSession, run: AgentRun, *, parallel_limit: int | None = None) -> str | None:
    """串行占用主轮次并核对执行槽，审批等待期间归还槽位。"""
    if run.session_id is None:
        return None
    session = await db.get(AgentSession, run.session_id)
    if session is None or session.workspace_thread_id is None or session.workspace_turn is None:
        return None
    conditions = (WorkspaceDispatch.thread_id == session.workspace_thread_id, WorkspaceDispatch.turn == session.workspace_turn)
    dispatch = await db.get(WorkspaceDispatch, (session.workspace_thread_id, session.workspace_turn))
    if dispatch is None or dispatch.coordination is None:
        return None
    locked = await db.execute(
        update(WorkspaceDispatch)
        .where(*conditions, WorkspaceDispatch.coordination == WorkspaceCoordination.PENDING)
        .values(coordination=WorkspaceCoordination.PENDING),
    )
    if not locked.rowcount:
        return "协作轮次已停止"
    siblings = select(AgentSession.id).where(
        AgentSession.workspace_thread_id == session.workspace_thread_id,
        AgentSession.workspace_turn == session.workspace_turn,
        AgentSession.owner_id == run.owner_id,
    )
    limit = parallel_limit if parallel_limit is not None else get_config().WORKSPACE_CHAT_PARALLEL_LIMIT
    occupied = await db.scalars(
        select(AgentRun.id)
        .where(AgentRun.session_id.in_(siblings), AgentRun.state.in_(WORKSPACE_SLOT_STATES))
        .limit(limit)
        .with_for_update(),
    )
    if len(occupied.all()) >= limit:
        return "工作区协作执行槽已满"
    return None


def workspace_dispatch_eligible(*, parallel_limit: int | None = None) -> ColumnElement[bool]:
    """跳过停止或已占满执行槽的工作区轮次。"""
    limit = parallel_limit if parallel_limit is not None else get_config().WORKSPACE_CHAT_PARALLEL_LIMIT
    active_run = aliased(AgentRun)
    sibling = aliased(AgentSession)
    occupied = (
        select(func.count())
        .select_from(sibling)
        .join(active_run, active_run.session_id == sibling.id)
        .where(
            sibling.workspace_thread_id == AgentSession.workspace_thread_id,
            sibling.workspace_turn == AgentSession.workspace_turn,
            sibling.owner_id == AgentSession.owner_id,
            active_run.state.in_(WORKSPACE_SLOT_STATES),
        )
        .correlate(AgentSession)
        .scalar_subquery()
    )
    blocked = (
        select(AgentSession.id)
        .join(WorkspaceDispatch, and_(
            WorkspaceDispatch.thread_id == AgentSession.workspace_thread_id,
            WorkspaceDispatch.turn == AgentSession.workspace_turn,
        ))
        .where(
            AgentSession.id == AgentRun.session_id,
            WorkspaceDispatch.coordination.is_not(None),
            or_(WorkspaceDispatch.coordination != WorkspaceCoordination.PENDING, occupied >= limit),
        )
        .exists()
    )
    return ~blocked
