# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 22:16:25
# @Author  : yangyuexiong
# @File    : run_dispatcher.py

"""从持久化队列中发现并执行一个待处理运行。"""

import asyncio
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from loguru import logger
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.enums import ApprovalState, HumanPauseStatus, RunState
from app.models.identity.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.base import shanghai_now
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.models.runs.run_approval import RunApproval
from app.services.agents.agent_access import can_access_run_agent
from app.services.models.model_adapter import build_chat_model
from app.services.runs.run_executor import ModelResolver, RunExecutionSettings, ToolResolver, execute_text_run
from app.services.runs.run_manager import RunConflictError, claim_run, resume_approved_run
from app.services.runs.run_policies import DEFAULT_RUN_POLICIES, RunPolicies, run_dependencies_completed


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


@dataclass(frozen=True)
class QueuedRun:
    """保留入队状态，区分全新执行与恢复审批。"""

    id: str
    previous_state: RunState
    claimed: AgentRun | None = None
    request_id: str | None = None


class RunQueue:
    """按数据库能力读取或直接批量领取执行槽。"""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], *, policies: RunPolicies = DEFAULT_RUN_POLICIES):
        """固定会话工厂和调度策略。"""
        self.sessions = sessions
        self.policies = policies

    async def claim_batch(
        self,
        limit: int,
        *,
        include_approved: bool,
        mcp_worker_id: str | None = None,
        exclude_ids: Collection[str] = (),
        lease_seconds: int = 30,
    ) -> list[QueuedRun]:
        """PostgreSQL 在短事务内跳过锁住的行，其他数据库在执行入口用状态比较领取。"""
        if limit < 1:
            return []
        eligible = and_(
            AgentRun.state == RunState.QUEUED,
            or_(AgentRun.queue_expires_at.is_(None), AgentRun.queue_expires_at > shanghai_now(naive=True)),
            run_dependencies_completed(),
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
            human_ready = and_(
                AgentRun.human_pause["status"].as_string() == HumanPauseStatus.READY,
                AgentRun.human_pause["expires_at"].as_string() > shanghai_now(naive=True).isoformat(),
            )
            eligible = or_(eligible, and_(AgentRun.state == RunState.WAITING_FOR_APPROVAL, or_(approved, human_ready)))
        owner = AgentRun.mcp_worker_id.is_(None)
        if mcp_worker_id is not None:
            owner = or_(owner, AgentRun.mcp_worker_id == mcp_worker_id)
        statement = select(AgentRun.id, AgentRun.state, AgentRun.request_id).where(eligible, owner, *(predicate() for predicate in self.policies.queue_filters))
        if exclude_ids:
            statement = statement.where(AgentRun.id.not_in(exclude_ids))
        statement = statement.order_by(AgentRun.create_time, AgentRun.id).limit(limit)
        async with self.sessions.begin() as db:
            postgres = db.bind.dialect.name == "postgresql"
            if postgres:
                statement = statement.with_for_update(of=AgentRun, skip_locked=True)
            rows = (await db.execute(statement)).all()
            if not postgres:
                return [QueuedRun(row.id, RunState(row.state), request_id=row.request_id) for row in rows]
            claimed = []
            for row in rows:
                state = RunState(row.state)
                acquire = resume_approved_run if state == RunState.WAITING_FOR_APPROVAL else claim_run
                try:
                    async with db.begin_nested():
                        run = await acquire(db, row.id, lease_seconds=lease_seconds, policies=self.policies)
                except RunConflictError:
                    continue
                claimed.append(QueuedRun(run.id, state, run, run.request_id))
            return claimed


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
    worker_shutdown: asyncio.Event | None = None,
    claimed_run: AgentRun | None = None,
    request_id: str | None = None,
    settings: RunExecutionSettings | None = None,
) -> AgentRun | None:
    """原子领取或恢复指定运行，由数据库租约解决跨进程竞争。"""
    try:
        with logger.contextualize(run_id=run_id, request_id=request_id):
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
                worker_shutdown=worker_shutdown,
                claimed_run=claimed_run,
                settings=settings,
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
    settings: RunExecutionSettings | None = None,
) -> AgentRun | None:
    """扫描并执行一个待处理运行。"""
    settings = settings if settings is not None else RunExecutionSettings.capture()
    candidates = await RunQueue(sessions, policies=settings.model_retry.run_policies).claim_batch(
        1,
        include_approved=resolve_tools is not None,
        mcp_worker_id=mcp_worker_id,
        lease_seconds=lease_seconds,
    )
    if not candidates:
        return None
    candidate = candidates[0]
    return await dispatch_run(
        sessions,
        checkpoint_path,
        candidate.id,
        candidate.previous_state,
        resolve_model=resolve_model,
        resolve_tools=resolve_tools,
        timeout_seconds=timeout_seconds,
        lease_seconds=lease_seconds,
        poll_seconds=poll_seconds,
        mcp_worker_id=mcp_worker_id,
        claimed_run=candidate.claimed,
        request_id=candidate.request_id,
        settings=settings,
    )
