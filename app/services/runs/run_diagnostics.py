# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 09:38:32
# @Author  : yangyuexiong
# @File    : run_diagnostics.py

"""从运行及当前租约对应的有界事件读取诊断证据。"""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import RunDiagnosticPhase, RunDiagnosticReason, RunEventType, RunState
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.base import shanghai_datetime, shanghai_now
from app.schemas.runs.run import RunDiagnosticsOut
from app.services.runs.run_manager import TERMINAL_STATES

ACTIVE_EVENT_LIMIT = 256
ACTIVITY_EVENTS = (
    RunEventType.MODEL_ATTEMPT_STARTED,
    RunEventType.MODEL_ATTEMPT_RESPONDING,
    RunEventType.MODEL_ATTEMPT_FINISHED,
    RunEventType.TOOL_STARTED,
    RunEventType.TOOL_COMPLETED,
    RunEventType.TOOL_FAILED,
)


async def _active_phase(db: AsyncSession, run: AgentRun, since_sequence: int) -> tuple[RunDiagnosticPhase, datetime | None]:
    """仅配对当前执行阶段的事件，证据超限或冲突时返回未知。"""
    event = AgentRunEvent
    rows = (
        await db.execute(
            select(event.sequence, event.event_type, event.create_time, event.tool_call_id, event.details)
            .where(event.run_id == run.id, event.sequence > since_sequence, event.sequence <= run.event_seq, event.event_type.in_(ACTIVITY_EVENTS))
            .order_by(event.sequence.desc())
            .limit(ACTIVE_EVENT_LIMIT + 1),
        )
    ).all()
    if len(rows) > ACTIVE_EVENT_LIMIT:
        return RunDiagnosticPhase.UNKNOWN, None

    model: dict[int, tuple[RunDiagnosticPhase, datetime]] = {}
    tools: dict[str, datetime] = {}
    for sequence, event_type, created, call_id, details in reversed(rows):
        if event_type == RunEventType.MODEL_ATTEMPT_STARTED:
            model[sequence] = (RunDiagnosticPhase.WAITING_FOR_MODEL, created)
        elif event_type in (RunEventType.MODEL_ATTEMPT_RESPONDING, RunEventType.MODEL_ATTEMPT_FINISHED):
            attempt = (details or {}).get("attempt_sequence")
            if type(attempt) is not int or attempt not in model:
                continue
            if event_type == RunEventType.MODEL_ATTEMPT_FINISHED:
                del model[attempt]
            else:
                model[attempt] = (RunDiagnosticPhase.MODEL_RESPONDING, created)
        elif call_id:
            if event_type == RunEventType.TOOL_STARTED:
                tools.setdefault(call_id, created)
            else:
                tools.pop(call_id, None)

    if len(model) == 1 and not tools:
        return next(iter(model.values()))
    if tools and not model:
        return RunDiagnosticPhase.EXECUTING_TOOL, min(tools.values())
    return RunDiagnosticPhase.UNKNOWN, None


async def read_run_diagnostics(db: AsyncSession, run: AgentRun, *, now: datetime | None = None) -> RunDiagnosticsOut:
    """从已授权运行的状态和同一源事件上界计算诊断快照。"""
    observed = shanghai_datetime(now) if now is not None else shanghai_now()
    event = AgentRunEvent
    state_events = select(event.sequence, event.state, event.create_time).where(
        event.run_id == run.id,
        event.event_type == RunEventType.STATE,
        event.sequence <= run.event_seq,
    )
    latest_states = (await db.execute(state_events.order_by(event.sequence.desc()).limit(2))).all()
    latest = latest_states[0] if latest_states and latest_states[0].state == run.state else None
    first_claim = await db.scalar(state_events.with_only_columns(event.create_time).where(event.state == RunState.RUNNING).order_by(event.sequence).limit(1))
    expires = shanghai_datetime(run.lease_expires_at)
    expired_lease = expires is not None and expires <= observed
    reason = None
    started = latest.create_time if latest else None
    wait_ended = first_claim

    if run.state in TERMINAL_STATES:
        phase = RunDiagnosticPhase.TERMINAL
        if wait_ended is None and latest and len(latest_states) == 2 and latest_states[1].state == RunState.QUEUED:
            wait_ended = started
    elif run.state == RunState.CANCEL_REQUESTED:
        phase = RunDiagnosticPhase.CANCELLING
        reason = RunDiagnosticReason.LEASE_EXPIRED if expired_lease else None
    elif run.state == RunState.WAITING_FOR_APPROVAL:
        phase = RunDiagnosticPhase.WAITING_FOR_APPROVAL
    elif run.state == RunState.QUEUED:
        phase = RunDiagnosticPhase.QUEUED
        started = run.create_time
        wait_ended = observed
        if run.queue_expires_at is not None and shanghai_datetime(run.queue_expires_at) <= observed:
            reason = RunDiagnosticReason.QUEUE_DEADLINE_REACHED
    elif run.state == RunState.RUNNING and expired_lease:
        phase = RunDiagnosticPhase.EXECUTOR_LEASE_EXPIRED
        reason = RunDiagnosticReason.LEASE_EXPIRED
        started = expires
    elif run.state == RunState.RUNNING and expires is not None and latest:
        phase, started = await _active_phase(db, run, latest.sequence)
    else:
        phase, started = RunDiagnosticPhase.UNKNOWN, None

    if phase == RunDiagnosticPhase.UNKNOWN:
        reason = RunDiagnosticReason.INSUFFICIENT_EVIDENCE
    waited = None
    if wait_ended is not None:
        waited = max(0, (shanghai_datetime(wait_ended) - shanghai_datetime(run.create_time)) // timedelta(milliseconds=1))
    return RunDiagnosticsOut(phase=phase, reason_code=reason, observed_at=observed, phase_started_at=shanghai_datetime(started), queue_wait_ms=waited)
