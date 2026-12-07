# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 21:59:32
# @Author  : yangyuexiong
# @File    : test_run_manager.py

"""验证运行状态、租约和事件持久化的关键边界。"""

import asyncio
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_config
from app.core.enums import RunEventType

from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.runs.run_approval import RunApproval
from app.models.base import Base, shanghai_now
from app.services.runs import run_manager as run_manager_module
from app.services.runs.run_manager import (
    RunConflictError,
    RunNotFoundError,
    acknowledge_cancel,
    append_model_deltas,
    append_text_delta,
    append_tool_event,
    claim_run,
    complete_run,
    create_approval_request,
    create_run,
    decide_approval,
    get_owned_run,
    heartbeat_run,
    expire_approvals,
    expire_queued_runs,
    recover_expired_runs,
    replay_events,
    request_cancel,
    resume_approved_run,
)


def test_stream_cursor_is_transactional_and_uses_current_lease(tmp_path: Path) -> None:
    """增量提交独立游标，回滚复用序号，取消后旧租约不能追加。"""

    async def exercise() -> None:
        """从排队推进到取消，核对主行版本及重新连接的事件序号。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'stream-cursor.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                run = await create_run(db, 1)
                run = await claim_run(db, run.id)
            run_id, token, version = run.id, run.lease_token, run.version
            batch = [(RunEventType.TEXT_DELTA, "正文"), (RunEventType.REASONING_DELTA, "思考")]
            async with sessions() as db:
                await append_model_deltas(db, run_id, token, batch)
                await db.rollback()
            async with sessions.begin() as db:
                await append_model_deltas(db, run_id, token, batch)
            async with sessions.begin() as db:
                current = await get_owned_run(db, run_id, 1)
                assert (current.version, current.event_seq) == (version, 4)
                events = await replay_events(db, run_id, 1, after=2)
                assert [(event.sequence, event.content) for event in events] == [(3, "正文"), (4, "思考")]
                cancelled = await request_cancel(db, run_id, 1)
                assert cancelled.event_seq == 5
            async with sessions.begin() as db:
                with pytest.raises(RunConflictError, match="租约已失效"):
                    await append_model_deltas(db, run_id, token, batch)
                assert (await acknowledge_cancel(db, run_id, token)).event_seq == 6
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_default_runtime_limits_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """固定新运行的预算，并在部署默认值变化后按原始参数核对幂等提交。"""

    async def exercise() -> None:
        """对照省略值、显式值和旧版本持久化记录。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'runtime-limits.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        config = get_config()
        monkeypatch.setattr(config, "AGENT_DEFAULT_MAX_MODEL_CALLS", 30)
        monkeypatch.setattr(config, "AGENT_DEFAULT_MAX_TOOL_CALLS", 50)
        monkeypatch.setattr(config, "AGENT_DEFAULT_RUN_TIMEOUT_SECONDS", 1800)
        monkeypatch.setattr(config, "AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS", 300)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                run = await create_run(db, 1, request_key="defaults")
                assert (run.max_model_calls, run.max_tool_calls, run.execution_timeout_seconds, run.model_timeout_seconds) == (30, 50, 1800, 300)
                assert run.max_total_tokens is None and run.max_estimated_cost is None
                explicit = await create_run(db, 1, request_key="explicit", max_model_calls=2, max_tool_calls=1)
                assert (explicit.max_model_calls, explicit.max_tool_calls) == (2, 1)
                old = await create_run(db, 1, request_key="old", model_timeout_seconds=None)
                old.requested_runtime_limits = None
                old.max_model_calls = old.max_tool_calls = old.execution_timeout_seconds = None

            monkeypatch.setattr(config, "AGENT_DEFAULT_MAX_MODEL_CALLS", None)
            monkeypatch.setattr(config, "AGENT_DEFAULT_MAX_TOOL_CALLS", None)
            monkeypatch.setattr(config, "AGENT_DEFAULT_RUN_TIMEOUT_SECONDS", None)
            monkeypatch.setattr(config, "AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS", 60)
            async with sessions.begin() as db:
                replay = await create_run(db, 1, request_key="defaults")
                assert replay.id == run.id and replay.model_timeout_seconds == 300 and replay.execution_timeout_seconds == 1800
                with pytest.raises(RunConflictError):
                    await create_run(db, 1, request_key="defaults", max_model_calls=30)
                with pytest.raises(RunConflictError):
                    await create_run(db, 1, request_key="explicit")
                assert (await create_run(db, 1, request_key="old")).id == old.id
                uncapped = await create_run(db, 1)
                assert uncapped.max_model_calls is uncapped.max_tool_calls is uncapped.execution_timeout_seconds is None
        finally:
            await engine.dispose()

    asyncio.run(exercise())


async def exercise_run_manager(database_path: Path) -> None:
    """在独立数据库中验证状态转换、隔离和事件补发。"""
    engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            first = await create_run(db, 1, request_key="submit-1", model_id=7)
            duplicate = await create_run(db, 1, request_key="submit-1", model_id=7)
            assert duplicate.id == first.id and duplicate.model_id == 7
            with pytest.raises(RunConflictError):
                await create_run(db, 1, request_key="submit-1", model_id=99)
            with pytest.raises(RunConflictError):
                await create_run(db, 1, request_key="submit-1", model_id=7, model_timeout_seconds=60)
            with pytest.raises(RunConflictError):
                await create_run(db, 1, thread_id=first.thread_id, model_id=7)
            run_id = first.id
        async with sessions.begin() as db:
            with pytest.raises(RunNotFoundError):
                await get_owned_run(db, run_id, 2)
            with pytest.raises(RunNotFoundError):
                await replay_events(db, run_id, 2)
            claimed = await claim_run(db, run_id)
            token = claimed.lease_token
            assert token and claimed.state == "running"
            assert claimed.execution_deadline_at is not None
            with pytest.raises(RunConflictError):
                await claim_run(db, run_id)
            with pytest.raises(RunConflictError):
                await complete_run(db, run_id, "wrong-token")
            with pytest.raises(RunConflictError):
                await append_text_delta(db, run_id, "wrong-token", "private")
            heartbeat = await heartbeat_run(db, run_id, token)
            assert heartbeat.version == 2
            await create_approval_request(
                db,
                run_id,
                token,
                "checkpoint-1",
                [
                    {
                        "name": "search",
                        "arguments_hash": "a" * 64,
                    },
                ],
            )
            paused = await get_owned_run(db, run_id, 1)
            assert paused.state == "waiting_for_approval" and paused.lease_token is None
            assert paused.execution_deadline_at is None
            remaining_ms = paused.execution_remaining_ms
            assert 0 < remaining_ms <= first.execution_timeout_seconds * 1000
            with pytest.raises(RunConflictError):
                await complete_run(db, run_id, token)
        async with sessions.begin() as db:
            with pytest.raises(RunConflictError):
                await resume_approved_run(db, run_id)
            assert (await decide_approval(db, run_id, 1, "approve")).state == "approved"
            resumed = await resume_approved_run(db, run_id)
            assert resumed.thread_id == first.thread_id and resumed.lease_token != token
            assert resumed.execution_remaining_ms is None
            assert resumed.execution_deadline_at == resumed.heartbeat_at + timedelta(milliseconds=remaining_ms)
            completed = await complete_run(db, run_id, resumed.lease_token, checkpoint_id="checkpoint-2")
            assert completed.state == "completed" and completed.checkpoint_id == "checkpoint-2"
            assert completed.active_thread_id is None
        async with sessions.begin() as db:
            events = await replay_events(db, run_id, 1, after=2, limit=20)
            assert [event.state for event in events] == ["waiting_for_approval", "running", "completed", "completed"]
            assert [event.sequence for event in events] == [3, 4, 5, 6]
            assert events[-1].event_type == "delivery_completed"
            assert await replay_events(db, run_id, 1, after=6) == []
            assert (await request_cancel(db, run_id, 1)).state == "completed"
            assert len((await db.scalars(select(AgentRunEvent).where(AgentRunEvent.run_id == run_id))).all()) == 6
            next_run = await create_run(db, 1, thread_id=first.thread_id, model_id=7)
            assert next_run.id != first.id and next_run.thread_id == first.thread_id
            assert next_run.active_thread_id == first.thread_id
            with pytest.raises(RunConflictError):
                await create_run(db, 2, thread_id=first.thread_id)
    finally:
        await engine.dispose()


def test_heartbeat_survives_concurrent_text_event(tmp_path: Path) -> None:
    """文本事件推进版本后，有效租约仍应能够续期。"""

    async def exercise() -> None:
        """在隔离环境执行异步场景：文本事件推进版本后，有效租约仍应能够续期。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'heartbeat-race.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                run = await create_run(db, 1, input_text="race")
            async with sessions.begin() as db:
                claimed = await claim_run(db, run.id)
                token = claimed.lease_token
            async with sessions() as watcher_db:
                stale = await watcher_db.get(AgentRun, run.id)
                assert stale.version == 1
                async with sessions.begin() as stream_db:
                    await append_text_delta(stream_db, run.id, token, "hello")
                renewed = await heartbeat_run(watcher_db, run.id, token)
                assert renewed.version == 3
                assert renewed.lease_token == token
                await watcher_db.commit()
        finally:
            await engine.dispose()

    asyncio.run(exercise())


async def exercise_cancel_and_recovery(database_path: Path) -> None:
    """验证取消确认、租约过期回收和旧执行器失效。"""
    engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            queued = await create_run(db, 1)
            active = await create_run(db, 1)
            lost = await create_run(db, 1)
            assert (await request_cancel(db, queued.id, 1)).state == "cancelled"
            active_token = (await claim_run(db, active.id)).lease_token
            lost_token = (await claim_run(db, lost.id)).lease_token
            assert active_token and lost_token
            assert (await request_cancel(db, active.id, 1)).state == "cancel_requested"
            assert (await acknowledge_cancel(db, active.id, active_token)).state == "cancelled"
        async with sessions.begin() as db:
            await db.execute(update(AgentRun).where(AgentRun.id == lost.id).values(lease_expires_at=shanghai_now(naive=True) - timedelta(seconds=1)))
        async with sessions.begin() as db:
            assert await recover_expired_runs(db) == 1
            assert (await get_owned_run(db, lost.id, 1)).failure_code == "lease_expired"
            with pytest.raises(RunConflictError):
                await complete_run(db, lost.id, lost_token)
            events = await replay_events(db, lost.id, 1)
            assert [event.state for event in events] == ["queued", "running", "failed"]
            assert events[-1].failure_code == "lease_expired"
            assert await recover_expired_runs(db) == 0
    finally:
        await engine.dispose()


async def exercise_atomic_submit_and_claim(database_path: Path) -> None:
    """验证未提交的调度意图不会留下记录，竞争领取只成功一次。"""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{database_path}",
        connect_args={
            "timeout": 10,
        },
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            rolled_back = await create_run(db, 1, request_key="rollback")
            await db.rollback()
        async with sessions.begin() as db:
            assert await db.get(AgentRun, rolled_back.id) is None
            assert (await db.scalars(select(AgentRunEvent).where(AgentRunEvent.run_id == rolled_back.id))).all() == []
            run = await create_run(db, 1, request_key="claim-once")

        async def try_claim() -> str:
            """使用独立会话模拟一个执行器争抢任务。"""
            async with sessions.begin() as db:
                try:
                    await claim_run(db, run.id)
                    return "claimed"
                except RunConflictError:
                    return "conflict"

        outcomes = await asyncio.gather(try_claim(), try_claim())
        assert sorted(outcomes) == ["claimed", "conflict"]
        async with sessions.begin() as db:
            assert [event.state for event in await replay_events(db, run.id, 1)] == ["queued", "running"]
    finally:
        await engine.dispose()


async def exercise_concurrent_tool_events(database_path: Path) -> None:
    """验证并发工具事件共享运行内连续游标且受租约约束。"""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{database_path}",
        connect_args={
            "timeout": 10,
        },
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            run = await create_run(db, 1)
            token = (await claim_run(db, run.id)).lease_token

        async def publish() -> None:
            """使用独立事务追加一个脱敏工具开始事件。"""
            async with sessions.begin() as db:
                await append_tool_event(db, run.id, token, "tool_started", str(uuid4()), "echo_approved")

        await asyncio.gather(*(publish() for _ in range(5)))
        async with sessions.begin() as db:
            with pytest.raises(RunConflictError):
                await append_tool_event(db, run.id, "wrong-token", "tool_completed", str(uuid4()), "echo_approved")
            await complete_run(db, run.id, token)
        async with sessions() as db:
            events = await replay_events(db, run.id, 1)
            assert [event.sequence for event in events] == list(range(1, 10))
            assert [event.event_type for event in events[2:7]] == ["tool_started"] * 5
            assert len({event.tool_call_id for event in events[2:7]}) == 5
    finally:
        await engine.dispose()


def test_run_lifecycle_and_replay(tmp_path: Path) -> None:
    """验证运行生命周期与断线游标回放。"""
    asyncio.run(exercise_run_manager(tmp_path / "lifecycle.db"))


def test_active_thread_unique_constraint(tmp_path: Path) -> None:
    """并发请求越过预检查后，数据库仍只允许一个活动运行占用线程。"""

    async def exercise() -> None:
        """在隔离环境执行异步场景：并发请求越过预检查后，数据库仍只允许一个活动运行占用线程。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'active-thread.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                first = await create_run(db, 1)
                thread_id = first.thread_id
                first_id = first.id
            async with sessions() as db:
                db.add(AgentRun(id=str(uuid4()), owner_id=1, thread_id=thread_id, active_thread_id=thread_id, state="queued", version=0))
                with pytest.raises(IntegrityError):
                    await db.commit()
                await db.rollback()
            async with sessions.begin() as db:
                assert (await get_owned_run(db, first_id, 1)).active_thread_id == thread_id
                assert (await request_cancel(db, first_id, 1)).active_thread_id is None
                second = await create_run(db, 1, thread_id=thread_id)
                assert second.active_thread_id == thread_id
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_run_cancel_and_expired_lease(tmp_path: Path) -> None:
    """验证取消流程和进程遗留租约回收。"""
    asyncio.run(exercise_cancel_and_recovery(tmp_path / "recovery.db"))


def test_cancel_retries_heartbeat_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证心跳先推进版本号时取消仍能形成单个状态事件。"""

    async def exercise() -> None:
        """在独立事务中模拟取消与租约心跳竞争。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cancel-race.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        original_change_state = run_manager_module.change_run_state
        attempts = 0

        async def racing_change_state(db, run, state, **kwargs):
            """第一次取消写入前模拟已有心跳推进版本号。"""
            nonlocal attempts
            if state == "cancel_requested" and attempts == 0:
                attempts += 1
                await db.execute(
                    update(AgentRun).where(AgentRun.id == run.id).values(version=AgentRun.version + 1).execution_options(synchronize_session=False),
                )
            return await original_change_state(db, run, state, **kwargs)

        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                run = await create_run(db, 1)
                await claim_run(db, run.id)
            monkeypatch.setattr(run_manager_module, "change_run_state", racing_change_state)
            async with sessions.begin() as db:
                cancelled = await request_cancel(db, run.id, 1)
                assert cancelled.state == "cancel_requested" and attempts == 1
            async with sessions() as db:
                events = await replay_events(db, run.id, 1)
                assert [event.state for event in events] == ["queued", "running", "cancel_requested"]
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_run_atomic_submit_and_claim(tmp_path: Path) -> None:
    """验证提交回滚和并发领取不会产生重复执行意图。"""
    asyncio.run(exercise_atomic_submit_and_claim(tmp_path / "atomic.db"))


def test_concurrent_tool_events(tmp_path: Path) -> None:
    """验证并发工具事件不会丢失或复用运行内序号。"""
    asyncio.run(exercise_concurrent_tool_events(tmp_path / "tool-events.db"))


async def exercise_approval_expiry(database_path: Path) -> None:
    """验证默认限期、到期审计、公开事件及运行线程释放。"""
    from app.models.identity.audit_event import AuditEvent

    engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            run = await create_run(db, 1)
            token = (await claim_run(db, run.id)).lease_token
            approval = await create_approval_request(
                db,
                run.id,
                token,
                "checkpoint-1",
                [
                    {
                        "name": "search",
                        "arguments_hash": "a" * 64,
                    },
                ],
            )
            approval_id = approval.id
            assert (approval.expires_at - approval.create_time).total_seconds() == pytest.approx(86400, abs=2)
            with pytest.raises(RunConflictError):
                await resume_approved_run(db, run.id)
        async with sessions.begin() as db:
            await db.execute(update(RunApproval).where(RunApproval.id == approval_id).values(expires_at=shanghai_now(naive=True) - timedelta(seconds=1)))
            with pytest.raises(RunConflictError, match="已过期"):
                await decide_approval(db, run.id, 1, "approve")
            assert await expire_approvals(db) == 1
        async with sessions.begin() as db:
            assert (await db.get(RunApproval, approval_id)).state == "expired"
            timed_out = await get_owned_run(db, run.id, 1)
            assert timed_out.state == "timed_out" and timed_out.failure_code == "approval_expired"
            assert timed_out.active_thread_id is None
            assert (await replay_events(db, run.id, 1))[-1].failure_code == "approval_expired"
            event = await db.scalar(select(AuditEvent).where(AuditEvent.action == "approval.expired"))
            assert event.target_id == 1 and event.actor_id is None
            assert await expire_approvals(db) == 0
            assert (await create_run(db, 1, thread_id=run.thread_id)).active_thread_id == run.thread_id
    finally:
        await engine.dispose()


def test_approval_expiry(tmp_path: Path) -> None:
    """运行审批到期与运行终态一致性测试。"""
    asyncio.run(exercise_approval_expiry(tmp_path / "approval-expiry.db"))


def test_approval_wait_has_no_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """用户长时间未决定时保持待审批，且之后仍可批准并恢复。"""
    from app.core.enums import ApprovalState, RunState

    async def exercise() -> None:
        """模拟等待一年后回收巡检与用户批准，覆盖真实审批状态转换。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'approval-no-deadline.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                run = await create_run(db, 1, require_mcp_approval=True)
                token = (await claim_run(db, run.id)).lease_token
                approval = await create_approval_request(
                    db,
                    run.id,
                    token,
                    "checkpoint-no-deadline",
                    [
                        {
                            "name": "mcp:search",
                            "arguments_hash": "a" * 64,
                        },
                    ],
                    ttl_seconds=None,
                )
                run_id, approval_id = run.id, approval.id
            future = shanghai_now(naive=True) + timedelta(days=365)
            monkeypatch.setattr(run_manager_module, "shanghai_now", lambda **kwargs: future)
            async with sessions.begin() as db:
                assert await expire_approvals(db) == 0
                waiting = await db.get(AgentRun, run_id)
                pending = await db.get(RunApproval, approval_id)
                assert waiting.state == RunState.WAITING_FOR_APPROVAL
                assert pending.state == ApprovalState.PENDING and pending.expires_at is None
                await decide_approval(db, run_id, 1, "approve")
                resumed = await resume_approved_run(db, run_id)
                assert resumed.state == RunState.RUNNING
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_queue_wait_timeout(tmp_path: Path) -> None:
    """排队期限只约束尚未领取的运行，并生成可回放的单一终态。"""

    async def exercise() -> None:
        """在隔离环境执行异步场景：排队期限只约束尚未领取的运行，并生成可回放的单一终态。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'queue-timeout.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                due = await create_run(db, 1, request_key="due", max_queue_wait_seconds=30)
                active = await create_run(db, 1, max_queue_wait_seconds=30)
                cancelled = await create_run(db, 1, max_queue_wait_seconds=30)
                unlimited = await create_run(db, 1)
                assert due.queue_expires_at == due.create_time + timedelta(seconds=30)
                assert (await create_run(db, 1, request_key="due", max_queue_wait_seconds=30)).id == due.id
                with pytest.raises(RunConflictError):
                    await create_run(db, 1, request_key="due", max_queue_wait_seconds=60)
                for invalid in (0, 86401):
                    with pytest.raises(ValueError):
                        await create_run(db, 1, max_queue_wait_seconds=invalid)
                await claim_run(db, active.id)
                await request_cancel(db, cancelled.id, 1)
                ids = (due.id, active.id, cancelled.id)
            async with sessions.begin() as db:
                await db.execute(update(AgentRun).where(AgentRun.id.in_(ids)).values(queue_expires_at=shanghai_now(naive=True) - timedelta(seconds=1)))
            async with sessions.begin() as db:
                with pytest.raises(RunConflictError):
                    await claim_run(db, due.id)
                assert await expire_queued_runs(db) == 1
                assert await expire_queued_runs(db) == 0
            async with sessions.begin() as db:
                expired = await get_owned_run(db, due.id, 1)
                assert expired.state == "timed_out" and expired.failure_code == "queue_timeout"
                assert [(event.state, event.failure_code) for event in await replay_events(db, due.id, 1)] == [
                    ("queued", None),
                    ("timed_out", "queue_timeout"),
                ]
                assert (await get_owned_run(db, active.id, 1)).state == "running"
                assert (await get_owned_run(db, cancelled.id, 1)).state == "cancelled"
                assert (await get_owned_run(db, unlimited.id, 1)).state == "queued"
        finally:
            await engine.dispose()

    asyncio.run(exercise())
