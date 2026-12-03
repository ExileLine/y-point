# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 22:16:25
# @Author  : yangyuexiong
# @File    : run_dispatcher.py

"""从持久化队列中发现并执行一个待处理运行。"""

from collections.abc import Collection
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.core.enums import ApprovalState, RunState, WorkspaceCoordination
from app.models.admin import Admin
from app.models.agent_run import AgentRun
from app.models.agent_session import AgentSession
from app.models.base import shanghai_now
from app.models.model_catalog import ModelCatalog
from app.models.provider_connection import ProviderConnection
from app.models.run_approval import RunApproval
from app.models.workspace_thread import WorkspaceDispatch
from app.services.agent_access import can_access_run_agent
from app.services.model_adapter import build_chat_model
from app.services.run_executor import ModelResolver, ToolResolver, execute_text_run
from app.services.run_manager import RunConflictError, WORKSPACE_PARALLEL_LIMIT, WORKSPACE_SLOT_STATES


async def resolve_stored_model(db: AsyncSession, run: AgentRun, *, output_cap: int | None = None) -> BaseChatModel:
    """在领取事务中校验用户、模型与供应商状态并构造聊天模型。"""
    user = await db.get(Admin, run.owner_id)
    if user is None or user.status != 1 or user.is_deleted != 0 or run.model_id is None:
        raise RunConflictError("用户或模型不可用")
    if not await can_access_run_agent(db, run.agent_id, run.owner_id):
        raise RunConflictError("智能体授权已撤销")
    model = await db.get(ModelCatalog, run.model_id)
    if model is None or model.status != 1 or model.is_deleted != 0:
        raise RunConflictError("模型不可用")
    provider = await db.get(ProviderConnection, model.provider_id)
    if provider is None or provider.status != 1 or provider.is_deleted != 0:
        raise RunConflictError("供应商连接不可用")
    max_output_tokens = run.agent_max_output_tokens
    if output_cap is not None:
        max_output_tokens = min(max_output_tokens or output_cap, output_cap)
    return build_chat_model(
        model,
        provider,
        temperature=run.agent_temperature,
        max_output_tokens=max_output_tokens,
        thinking_mode=run.agent_thinking_mode,
    )


async def find_next_run(
    sessions: async_sessionmaker[AsyncSession],
    *,
    include_approved: bool,
    mcp_worker_id: str | None = None,
    exclude_ids: Collection[str] = (),
) -> tuple[str, RunState] | None:
    """查找最早可领取的运行，跳过本进程已提交到执行槽的任务。"""
    async with sessions() as db:
        predecessor = aliased(AgentRun)
        predecessor_completed = select(predecessor.id).where(
            predecessor.id == AgentRun.workspace_predecessor_id,
            predecessor.owner_id == AgentRun.owner_id,
            predecessor.state == RunState.COMPLETED,
        ).exists()
        eligible = and_(
            AgentRun.state == RunState.QUEUED,
            or_(AgentRun.queue_expires_at.is_(None), AgentRun.queue_expires_at > shanghai_now(naive=True)),
            or_(AgentRun.workspace_predecessor_id.is_(None), predecessor_completed),
        )
        if include_approved:
            approved = (
                select(RunApproval.id)
                .where(
                    RunApproval.run_id == AgentRun.id,
                    RunApproval.checkpoint_id == AgentRun.checkpoint_id,
                    RunApproval.state.in_((ApprovalState.APPROVED, ApprovalState.RESOLVED)),
                )
                .exists()
            )
            eligible = or_(eligible, and_(AgentRun.state == RunState.WAITING_FOR_APPROVAL, approved))
        eligible = and_(
            eligible, or_(AgentRun.mcp_worker_id.is_(None), AgentRun.mcp_worker_id == mcp_worker_id) if mcp_worker_id else AgentRun.mcp_worker_id.is_(None)
        )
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
                or_(WorkspaceDispatch.coordination != WorkspaceCoordination.PENDING, occupied >= WORKSPACE_PARALLEL_LIMIT),
            )
            .exists()
        )
        statement = select(AgentRun.id, AgentRun.state).where(eligible, ~blocked)
        if exclude_ids:
            statement = statement.where(AgentRun.id.not_in(exclude_ids))
        statement = statement.order_by(AgentRun.create_time, AgentRun.id).limit(1)
        candidate = (await db.execute(statement)).first()
    return (candidate.id, candidate.state) if candidate is not None else None


async def dispatch_run(
    sessions: async_sessionmaker[AsyncSession],
    checkpoint_path: Path,
    run_id: str,
    state: RunState,
    *,
    resolve_model: ModelResolver = resolve_stored_model,
    resolve_tools: ToolResolver | None = None,
    timeout_seconds: float | None = None,
    lease_seconds: int = 30,
    poll_seconds: float = 5,
    mcp_worker_id: str | None = None,
) -> AgentRun | None:
    """原子领取或恢复指定运行，由数据库租约解决跨进程竞争。"""
    try:
        return await execute_text_run(
            sessions,
            run_id,
            None,
            checkpoint_path,
            resolve_model=resolve_model,
            resolve_tools=resolve_tools,
            resume=state == RunState.WAITING_FOR_APPROVAL,
            timeout_seconds=timeout_seconds,
            lease_seconds=lease_seconds,
            poll_seconds=poll_seconds,
            mcp_worker_id=mcp_worker_id,
        )
    except RunConflictError:
        return None


async def dispatch_next_run(
    sessions: async_sessionmaker[AsyncSession],
    checkpoint_path: Path,
    *,
    resolve_model: ModelResolver = resolve_stored_model,
    resolve_tools: ToolResolver | None = None,
    timeout_seconds: float | None = None,
    lease_seconds: int = 30,
    poll_seconds: float = 5,
    mcp_worker_id: str | None = None,
) -> AgentRun | None:
    """扫描并执行一个待处理运行。"""
    candidate = await find_next_run(sessions, include_approved=resolve_tools is not None, mcp_worker_id=mcp_worker_id)
    if candidate is None:
        return None
    return await dispatch_run(
        sessions,
        checkpoint_path,
        *candidate,
        resolve_model=resolve_model,
        resolve_tools=resolve_tools,
        timeout_seconds=timeout_seconds,
        lease_seconds=lease_seconds,
        poll_seconds=poll_seconds,
        mcp_worker_id=mcp_worker_id,
    )
