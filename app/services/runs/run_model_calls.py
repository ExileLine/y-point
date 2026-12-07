# -*- coding: utf-8 -*-
# @Time    : 2026-12-04 15:12:43
# @Author  : yangyuexiong
# @File    : run_model_calls.py

"""按 Run 读取平台模型尝试，沿用已持久化的租约事件。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import RunEventType, RunModelAttemptStatus, RunState
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.base import shanghai_now
from app.schemas.runs.run import RunModelCallOut, RunModelCallPage


async def list_run_model_calls(db: AsyncSession, run: AgentRun, after: int, limit: int) -> RunModelCallPage:
    """按起始事件序号分页，配对同一次请求的开始与结束事件。"""
    event = AgentRunEvent
    scoped = select(event.sequence, event.create_time, event.event_type, event.details).where(
        event.run_id == run.id,
        event.sequence > after,
        event.sequence <= run.event_seq,
    )
    starts_query = scoped.where(event.event_type == RunEventType.MODEL_ATTEMPT_STARTED).order_by(event.sequence).limit(limit + 1)
    starts = (await db.execute(starts_query)).all()
    if not starts:
        return RunModelCallPage(items=[], model_call_count=run.model_call_count, next_after=None)
    has_more = len(starts) > limit
    end = starts[-1].sequence - 1 if has_more else run.event_seq
    trace_query = scoped.where(
        event.event_type.in_((RunEventType.MODEL_ATTEMPT_RESPONDING, RunEventType.MODEL_ATTEMPT_FINISHED)),
        event.sequence > starts[0].sequence,
        event.sequence <= end,
    )
    finished, first_data = {}, {}
    for row in await db.execute(trace_query):
        details = row.details or {}
        attempt_sequence = details.get("attempt_sequence")
        if row.event_type == RunEventType.MODEL_ATTEMPT_FINISHED:
            finished[attempt_sequence] = row
        else:
            first_data[attempt_sequence] = details.get("trace", {}).get("first_data_ms")
    claim_sequence = None
    if run.state == RunState.RUNNING and run.lease_expires_at and run.lease_expires_at > shanghai_now(naive=True):
        lease_scope = (event.run_id == run.id, event.event_type == RunEventType.STATE, event.state == RunState.RUNNING, event.sequence <= run.event_seq)
        claim_sequence = await db.scalar(select(event.sequence).where(*lease_scope).order_by(event.sequence.desc()).limit(1))
    items = []
    for start in starts[:limit]:
        finish = finished.get(start.sequence)
        trace = (finish.details or {}).get("trace", {}) if finish else {}
        start_trace = (start.details or {}).get("trace", {})
        running = not finish and not has_more and start == starts[-1] and claim_sequence is not None and claim_sequence < start.sequence
        fallback_status = RunModelAttemptStatus.RUNNING if running else RunModelAttemptStatus.UNKNOWN
        item = RunModelCallOut(
            sequence=start.sequence,
            model_id=start_trace.get("model_id") or run.model_id,
            operation=start_trace.get("operation"),
            started_at=start.create_time,
            finished_at=finish.create_time if finish else None,
            status=trace.get("status", fallback_status),
            elapsed_ms=trace.get("elapsed_ms"),
            first_data_ms=first_data.get(start.sequence),
            first_token_ms=trace.get("first_token_ms"),
            total_tokens=trace.get("total_tokens"),
            input_tokens=trace.get("input_tokens"),
            cache_read_tokens=trace.get("cache_read_tokens"),
            output_tokens=trace.get("output_tokens"),
            failure_code=trace.get("failure_code"),
            upstream_status_code=trace.get("upstream_status_code"),
        )
        items.append(item)
    return RunModelCallPage(items=items, model_call_count=run.model_call_count, next_after=items[-1].sequence if has_more else None)
