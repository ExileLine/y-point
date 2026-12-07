# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:37:44
# @Author  : yangyuexiong
# @File    : workspace_process_stream.py

"""在同一工作区连接上分页回放所选轮次的公开运行事件。"""

import asyncio
from contextlib import ExitStack

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import RunEventType, RunState
from app.db.run_event_notifications import RunEventNotifications
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_approval import RunApproval
from app.schemas.runs.run import RunOut
from app.services.ag_ui.ag_ui_projection import RunProjection
from app.services.runs.run_diagnostics import ACTIVITY_EVENTS, read_run_diagnostics
from app.services.runs.run_manager import replay_events

WORKSPACE_RUN_EVENT_BATCH = 32
DIAGNOSTIC_EVENTS = {RunEventType.STATE, *ACTIVITY_EVENTS}


class WorkspaceProcessStream:
    """按运行保存投影状态，并把各运行的通知汇入主对话唤醒信号。"""

    def __init__(self, notifications: RunEventNotifications | None, changed: asyncio.Event | None) -> None:
        """创建当前连接独立的回放位置和通知订阅。"""
        self.notifications = notifications
        self.changed = changed
        self.subscriptions = ExitStack()
        self.run_ids: set[str] = set()
        self.projections: dict[str, RunProjection] = {}
        self.states: dict[str, tuple[str, str | None]] = {}

    def update_scope(self, snapshot: dict, turns: set[int]) -> None:
        """只订阅快照确认可见且当前页面展开的轮次。"""
        displayed_turns = set(snapshot["coordination"]) | {row["turn"] for row in snapshot["turns"]}
        visible_turns = {max(displayed_turns, default=None), snapshot["active_turn"], *turns}
        run_ids = {row["run_id"] for row in snapshot["turns"] if row["turn"] in visible_turns}
        if run_ids == self.run_ids:
            return
        self.subscriptions.close()
        self.run_ids = run_ids
        self.projections = {run_id: value for run_id, value in self.projections.items() if run_id in run_ids}
        self.states = {run_id: value for run_id, value in self.states.items() if run_id in run_ids}
        if self.notifications is not None:
            for run_id in run_ids:
                self.subscriptions.enter_context(self.notifications.subscribe(run_id, self.changed))

    async def read(self, db: AsyncSession, owner_id: int) -> tuple[list[dict], bool]:
        """每次为各运行各读一页源事件，保留线序号和发布通知。"""
        if not self.run_ids:
            return [], False
        approval = (
            select(RunApproval.id + ":" + RunApproval.state)
            .where(RunApproval.run_id == AgentRun.id, RunApproval.owner_id == owner_id)
            .order_by(RunApproval.create_time.desc(), RunApproval.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        runs = await db.execute(
            select(AgentRun, case((AgentRun.state == RunState.WAITING_FOR_APPROVAL, approval)))
            .where(AgentRun.id.in_(self.run_ids), AgentRun.owner_id == owner_id, AgentRun.is_deleted == 0)
            .order_by(AgentRun.id),
        )
        updates = []
        has_more = False
        for run, approval_revision in runs:
            projection = self.projections.get(run.id)
            if projection is None:
                projection = self.projections[run.id] = RunProjection(run)
            frames = []
            resource_sequence = 0
            refresh_diagnostics = False
            if projection.source_sequence < run.event_seq:
                sources = await replay_events(
                    db,
                    run.id,
                    owner_id,
                    after=projection.source_sequence,
                    limit=WORKSPACE_RUN_EVENT_BATCH,
                    through=run.event_seq,
                )
                for source in sources:
                    frames.extend(projection.feed(source))
                    refresh_diagnostics |= source.event_type in DIAGNOSTIC_EVENTS
                    if source.event_type in (RunEventType.ARTIFACT_PUBLISHED, RunEventType.TOOL_COMPLETED, RunEventType.TOOL_FAILED):
                        resource_sequence = source.sequence
                has_more |= bool(sources) and projection.source_sequence < run.event_seq
            state = (run.state, approval_revision)
            state_changed = self.states.get(run.id) != state
            data = None
            if state_changed or refresh_diagnostics:
                data = RunOut.model_validate(run).model_dump(mode="json")
                data["diagnostics"] = (await read_run_diagnostics(db, run)).model_dump(mode="json")
            if frames or resource_sequence or data is not None:
                updates.append({
                    "run_id": run.id,
                    "frames": frames,
                    "run": data,
                    "resource_sequence": resource_sequence,
                    "approval_revision": approval_revision,
                })
                self.states[run.id] = state
        return updates, has_more
