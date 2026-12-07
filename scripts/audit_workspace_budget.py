# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 14:38:01
# @Author  : yangyuexiong
# @File    : audit_workspace_budget.py

"""按部署有效配置及数据库快照盘点整轮 Token 和成本额度。"""

import asyncio
import json

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import get_config
from app.core.enums import WorkspaceCoordination
from app.models.runs.agent_run import AgentRun
from app.models.sessions.agent_session import AgentSession
from app.models.workspace.workspace_thread import WorkspaceDispatch, WorkspaceModelReservation, WorkspaceTurnBudget
from app.services.runs.run_manager import TERMINAL_STATES


async def inspect_budget_usage(db: AsyncSession) -> dict[str, int]:
    """只统计快照和仍可能消耗额度的任务，不读取用户内容。"""
    budget = WorkspaceTurnBudget
    dispatch = WorkspaceDispatch
    reservation = WorkspaceModelReservation
    capped = or_(budget.max_tokens.is_not(None), budget.max_cost.is_not(None))
    nonterminal = AgentRun.state.not_in(TERMINAL_STATES)
    live_member = (
        select(AgentRun.id)
        .join(AgentSession, AgentSession.id == AgentRun.session_id)
        .where(AgentSession.workspace_thread_id == budget.thread_id, AgentSession.workspace_turn == budget.turn, nonterminal)
        .exists()
    )
    live_dispatch = (
        select(dispatch.thread_id)
        .outerjoin(AgentRun, AgentRun.id == dispatch.fallback_run_id)
        .where(
            dispatch.thread_id == budget.thread_id,
            dispatch.turn == budget.turn,
            or_(dispatch.coordination == WorkspaceCoordination.PENDING, nonterminal),
        )
        .exists()
    )
    pending_reservation = (
        select(reservation.id)
        .where(
            reservation.thread_id == budget.thread_id,
            reservation.turn == budget.turn,
            reservation.settled.is_(False),
            reservation.conservative.is_(False),
        )
        .exists()
    )
    row = (
        await db.execute(
            select(
                func.count().label("snapshots"),
                func.count(budget.max_tokens).label("token_limited"),
                func.count(budget.max_cost).label("cost_limited"),
                func.count(case((capped, 1))).label("limited"),
                func.count(case((and_(capped, or_(live_member, live_dispatch)), 1))).label("active_limited_turns"),
                func.count(case((and_(capped, pending_reservation), 1))).label("limited_turns_with_pending_reservations"),
            ).select_from(budget),
        )
    ).one()
    return dict(row._mapping)


async def main() -> None:
    """读取当前进程的部署配置并输出可跨环境比对的汇总。"""
    config = get_config()
    engine = create_async_engine(config.database_url)
    try:
        async with AsyncSession(engine) as db:
            usage = await inspect_budget_usage(db)
    finally:
        await engine.dispose()
    print(json.dumps({
        "database_backend": config.DB_BACKEND,
        "configured_token_limit": config.WORKSPACE_CHAT_MAX_RESERVED_TOKENS is not None,
        "configured_cost_limit": config.WORKSPACE_CHAT_MAX_RESERVED_COST is not None,
        **usage,
    }, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
