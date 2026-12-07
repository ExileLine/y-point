# -*- coding: utf-8 -*-
# @Time    : 2026-12-04 15:13:18
# @Author  : yangyuexiong
# @File    : platform_runs.py

"""平台执行统计与最小化的运维列表。"""

from datetime import datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import PlatformRunWindow, RunState
from app.models.runs.agent_run import AgentRun
from app.models.base import TZ, shanghai_now
from app.schemas.runs.run import PlatformRunOut, PlatformRunPage, PlatformRunTotals


async def list_platform_runs(
    db: AsyncSession,
    actor_id: int,
    window: PlatformRunWindow,
    state: RunState | None,
    page: int,
    size: int,
    through: int | None,
) -> PlatformRunPage:
    """返回时间窗口内的汇总及按指定运行状态筛选的列表页。"""
    run = AgentRun
    now_ms = int(shanghai_now().timestamp() * 1000)
    through = min(through, now_ms) if through is not None else now_ms
    observed = datetime.fromtimestamp(through / 1000, TZ)
    started = observed - timedelta(days=1 if window == PlatformRunWindow.DAY else 7)
    scope = (run.is_deleted == 0, run.create_time >= started, run.create_time <= observed)
    complete = run.state == RunState.COMPLETED
    eligible = run.state.in_((RunState.COMPLETED, RunState.FAILED, RunState.TIMED_OUT))
    selected = run.state == state if state else True
    totals_query = select(
        func.count(),
        func.coalesce(func.sum(case((complete, 1), else_=0)), 0),
        func.coalesce(func.sum(case((eligible, 1), else_=0)), 0),
        func.sum(case((run.reported_total_tokens > 0, run.reported_total_tokens))),
        func.coalesce(func.sum(case((selected, 1), else_=0)), 0),
    ).where(*scope)
    count, successes, sample, tokens, total = (await db.execute(totals_query)).one()
    query = select(run.id, run.state, run.create_time, run.owner_id).where(*scope)
    if state is not None:
        query = query.where(run.state == state)
    rows = (await db.execute(query.order_by(run.create_time.desc(), run.id.desc()).offset((page - 1) * size).limit(size))).all()
    return PlatformRunPage(
        window_started_at=started,
        window_ended_at=observed,
        through=through,
        page=page,
        size=size,
        total=total,
        totals=PlatformRunTotals(runs=count, successes=successes, eligible=sample, reported_tokens=tokens),
        items=[PlatformRunOut(id=row.id, state=row.state, create_time=row.create_time, owned=row.owner_id == actor_id) for row in rows],
    )
