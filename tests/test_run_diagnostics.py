# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 09:47:10
# @Author  : yangyuexiong
# @File    : test_run_diagnostics.py

"""验证运行阶段的证据、事件上界及窗口汇总。"""

import asyncio
import os
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_config
from app.core.enums import RunDiagnosticPhase as Phase
from app.core.enums import RunDiagnosticReason as Reason
from app.core.enums import RunEventType as Event
from app.core.enums import RunState
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.base import Base, shanghai_datetime, shanghai_now
from app.services.runs.run_diagnostics import ACTIVE_EVENT_LIMIT, read_run_diagnostics
from app.services.runs.run_manager import (
    acknowledge_cancel,
    append_model_attempt,
    append_tool_event,
    claim_run,
    create_approval_request,
    create_run,
    decide_approval,
    expire_queued_runs,
    request_cancel,
    resume_approved_run,
)
from app.services.runs.worker_monitor import inspect_worker_status, register_worker


def test_run_diagnostics_phases(tmp_path: Path) -> None:
    """按真实运行转换验证等待、领取、重试、并行调用、审批及取消。"""

    async def exercise() -> None:
        """从已提交的运行和事件读取各阶段诊断。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'phases.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                run = await create_run(db, 1)
                timed_out = await create_run(db, 1)
                created = shanghai_datetime(run.create_time)
                runs = AgentRun.__table__
                await db.execute(update(runs).where(runs.c.id == timed_out.id).values(queue_expires_at=shanghai_now(naive=True) - timedelta(seconds=1)))

            async def diagnostic(run_id: str = run.id, *, now: datetime | None = None):
                """从独立事务读取当前诊断。"""
                async with sessions() as db:
                    return await read_run_diagnostics(db, await db.get(AgentRun, run_id), now=now)

            assert (await diagnostic(now=created + timedelta(seconds=1))).queue_wait_ms == 1000
            assert (await diagnostic(now=created + timedelta(seconds=15))).queue_wait_ms == 15000
            assert (await diagnostic(timed_out.id)).reason_code == Reason.QUEUE_DEADLINE_REACHED
            async with sessions.begin() as db:
                assert await expire_queued_runs(db) == 1
                active = await claim_run(db, run.id)
                token = active.lease_token
                await register_worker(db, "diagnostics-worker")
            expired_queue = await diagnostic(timed_out.id)
            assert expired_queue.phase == Phase.TERMINAL and expired_queue.queue_wait_ms is not None
            first_claim = await diagnostic()
            assert first_claim.phase == Phase.UNKNOWN and first_claim.reason_code == Reason.INSUFFICIENT_EVIDENCE
            assert first_claim.queue_wait_ms is not None
            async with sessions() as previous_view:
                before_attempt = await previous_view.get(AgentRun, run.id)
                async with sessions.begin() as db:
                    attempt = await append_model_attempt(db, run.id, token, Event.MODEL_ATTEMPT_STARTED)
                assert (await read_run_diagnostics(previous_view, before_attempt)).phase == Phase.UNKNOWN
            waiting = await diagnostic()
            assert waiting.phase == Phase.WAITING_FOR_MODEL
            async with sessions.begin() as db:
                await append_model_attempt(db, run.id, token, Event.MODEL_ATTEMPT_RESPONDING, attempt)
            responding = await diagnostic()
            assert responding.phase == Phase.MODEL_RESPONDING and responding.phase_started_at >= waiting.phase_started_at
            async with sessions.begin() as db:
                await append_model_attempt(db, run.id, token, Event.MODEL_ATTEMPT_FINISHED, attempt)
            assert (await diagnostic()).phase == Phase.UNKNOWN
            call_a, call_b = str(uuid4()), str(uuid4())
            async with sessions.begin() as db:
                for call in (call_a, call_b):
                    await append_tool_event(db, run.id, token, Event.TOOL_STARTED, call, "tool")
                await append_tool_event(db, run.id, token, Event.TOOL_COMPLETED, call_a, "tool")
            assert (await diagnostic()).phase == Phase.EXECUTING_TOOL
            async with sessions.begin() as db:
                expires_after = shanghai_now(naive=True) + timedelta(seconds=get_config().AGENT_APPROVAL_TTL_SECONDS)
                approval = await create_approval_request(
                    db,
                    run.id,
                    token,
                    "checkpoint",
                    [
                        {
                            "name": "tool",
                            "arguments_hash": "a" * 64,
                        },
                    ],
                )
                assert approval.expires_at >= expires_after
            assert (await diagnostic()).phase == Phase.WAITING_FOR_APPROVAL
            async with sessions.begin() as db:
                await decide_approval(db, run.id, 1, "approve")
                resumed = await resume_approved_run(db, run.id)
            assert resumed is not None
            assert (await diagnostic()).phase == Phase.UNKNOWN
            assert (await diagnostic()).queue_wait_ms == first_claim.queue_wait_ms
            lease_deadline = shanghai_datetime(resumed.lease_expires_at)
            async with sessions() as db:
                assert (await inspect_worker_status(db))["worker_available"]
            assert (await diagnostic(now=lease_deadline)).phase == Phase.EXECUTOR_LEASE_EXPIRED
            async with sessions.begin() as db:
                await request_cancel(db, run.id, 1)
            cancelling = await diagnostic(now=lease_deadline)
            assert cancelling.phase == Phase.CANCELLING and cancelling.reason_code == Reason.LEASE_EXPIRED
            async with sessions.begin() as db:
                await acknowledge_cancel(db, run.id, resumed.lease_token)
            assert (await diagnostic()).phase == Phase.TERMINAL
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_worker_metrics_window(tmp_path: Path) -> None:
    """以固定时刻验证半开窗口、去重、无样本及工具证据配对。"""

    async def exercise() -> None:
        """可选使用已迁移的独立 PostgreSQL 测试库执行相同查询。"""
        test_url = os.environ.get("IT01_METRICS_TEST_URL")
        engine = create_async_engine(test_url or f"sqlite+aiosqlite:///{tmp_path / 'metrics.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        end = datetime(2026, 12, 1, 9, 30)
        start = end - timedelta(minutes=15)
        try:
            if not test_url:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
            async with sessions() as db:
                empty = await inspect_worker_status(db, now=end)
                assert empty["run_sample_count"] == 0 and empty["run_failure_rate"] is None
                assert empty["tool_sample_count"] == 0 and empty["avg_tool_duration_ms"] is None
                events = []

                def event(run_id, sequence, timestamp, *, state=RunState.RUNNING, kind=Event.STATE, call_id=None):
                    """构造固定时间的历史源事件。"""
                    events.append(
                        AgentRunEvent(run_id=run_id, sequence=sequence, create_time=timestamp, state=state, event_type=kind, tool_call_id=call_id),
                    )

                event("completed", 1, start, state=RunState.COMPLETED)
                event("duplicate", 1, start, state=RunState.FAILED)
                event("duplicate", 2, start, state=RunState.FAILED)
                event("timeout", 1, start, state=RunState.TIMED_OUT)
                event("cancelled", 1, start, state=RunState.CANCELLED)
                event("outside", 1, end, state=RunState.COMPLETED)
                event("tool", 1, start - timedelta(seconds=2), kind=Event.TOOL_STARTED, call_id="a")
                event("tool", 2, start, kind=Event.TOOL_FAILED, call_id="a")
                event("tool", 3, start + timedelta(seconds=1), kind=Event.TOOL_FAILED, call_id="a")
                event("tool", 4, start, kind=Event.TOOL_STARTED, call_id="b")
                event("tool", 5, end, kind=Event.TOOL_COMPLETED, call_id="b")
                event("tool", 6, start, kind=Event.TOOL_FAILED, call_id="missing")
                event("tool", 7, start, kind=Event.TOOL_STARTED, call_id="missing")
                for sequence in range(8, ACTIVE_EVENT_LIMIT + 19):
                    event("tool", sequence, start, kind=Event.TEXT_DELTA)
                db.add_all(events)
                await db.flush()
                status = await inspect_worker_status(db, now=shanghai_datetime(end))
                assert status["run_sample_count"] == 3 and status["run_failure_rate"] == 2 / 3
                assert status["tool_sample_count"] == 1 and status["avg_tool_duration_ms"] == 2000
                assert status["window_started_at"] == shanghai_datetime(start)
                assert status["window_ended_at"] == shanghai_datetime(end)
        finally:
            await engine.dispose()

    asyncio.run(exercise())
