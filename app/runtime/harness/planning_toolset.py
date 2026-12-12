# @Time    : 2026-12-10 16:08:00
# @Author  : yangyuexiong
# @File    : planning_toolset.py

from typing import Any

import shortuuid
from sqlalchemy import select

from app.core.enums import PlanTaskState
from app.db.session import AsyncSessionLocal
from app.models.base import shanghai_now
from app.models.runs.run_plan_task import RunPlanTask
from app.runtime.events import ag_ui_mapper
from app.runtime.events.event_bus import run_event_bus


def _serialize_plan_task(row: RunPlanTask) -> dict[str, Any]:
    """序列化任务拆解记录用于 AG-UI 状态同步。"""
    return {
        "task_uid": row.task_uid,
        "run_uid": row.run_uid,
        "parent_task_uid": row.parent_task_uid,
        "sort_order": row.sort_order,
        "title": row.title,
        "description": row.description,
        "state": row.state,
        "progress_percent": row.progress_percent,
        "assigned_subagent_run_uid": row.assigned_subagent_run_uid,
        "result_summary": row.result_summary,
    }


async def emit_plan_state(
    *,
    session_uid: str,
    root_run_uid: str,
    run_uid: str,
    agent_name: str,
) -> list[dict[str, Any]]:
    """读取指定 Run 的最新任务列表并推送 AG-UI STATE_DELTA。"""
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(RunPlanTask)
                .where(RunPlanTask.run_uid == run_uid, RunPlanTask.is_deleted == 0)
                .order_by(RunPlanTask.sort_order.asc(), RunPlanTask.id.asc())
            )
        ).scalars().all()
    tasks = [_serialize_plan_task(r) for r in rows]
    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        payload=ag_ui_mapper.state_delta(
            [
                {
                    "op": "add",
                    "path": f"/plans/{run_uid}",
                    "value": {
                        "run_uid": run_uid,
                        "agent_name": agent_name,
                        "tasks": tasks,
                    },
                },
            ]
        ),
    )
    return tasks


async def create_plan_tasks(
    *,
    session_uid: str,
    root_run_uid: str,
    run_uid: str,
    agent_name: str,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """为指定主或子 Run 持久化任务拆解清单并广播进度状态。"""
    async with AsyncSessionLocal() as db:
        created: list[RunPlanTask] = []
        for idx, spec in enumerate(items):
            task = RunPlanTask(
                task_uid=spec.get("task_uid") or f"task_{shortuuid.uuid()[:12]}",
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                parent_task_uid=spec.get("parent_task_uid"),
                sort_order=spec.get("sort_order", idx),
                title=str(spec.get("title") or f"步骤 {idx + 1}"),
                description=spec.get("description"),
                state=str(spec.get("state") or PlanTaskState.PENDING),
                progress_percent=int(spec.get("progress_percent", 0)),
                assigned_subagent_run_uid=spec.get("assigned_subagent_run_uid"),
                result_summary=spec.get("result_summary"),
                started_at=shanghai_now(naive=True) if spec.get("state") == PlanTaskState.IN_PROGRESS else None,
            )
            db.add(task)
            created.append(task)
        await db.commit()
    return await emit_plan_state(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        agent_name=agent_name,
    )


async def update_plan_task(
    *,
    session_uid: str,
    root_run_uid: str,
    run_uid: str,
    agent_name: str,
    task_uid: str,
    state: PlanTaskState,
    progress_percent: int | None = None,
    assigned_subagent_run_uid: str | None = None,
    result_summary: str | None = None,
) -> list[dict[str, Any]]:
    """更新单个任务拆解项的状态与进度并实时同步 AG-UI STATE_DELTA；若任务不存在则不覆盖空状态。"""
    async with AsyncSessionLocal() as db:
        row = (await db.execute(select(RunPlanTask).where(RunPlanTask.task_uid == task_uid, RunPlanTask.is_deleted == 0))).scalars().first()
        if not row:
            existing_rows = (
                await db.execute(
                    select(RunPlanTask)
                    .where(RunPlanTask.run_uid == run_uid, RunPlanTask.is_deleted == 0)
                    .order_by(RunPlanTask.sort_order.asc(), RunPlanTask.id.asc())
                )
            ).scalars().all()
            return [_serialize_plan_task(r) for r in existing_rows]

        row.state = state.value
        if progress_percent is not None:
            row.progress_percent = progress_percent
        elif state == PlanTaskState.COMPLETED:
            row.progress_percent = 100
        elif state == PlanTaskState.IN_PROGRESS and row.progress_percent == 0:
            row.progress_percent = 30
        if assigned_subagent_run_uid is not None:
            row.assigned_subagent_run_uid = assigned_subagent_run_uid
        if result_summary is not None:
            row.result_summary = result_summary
        now = shanghai_now(naive=True)
        if state == PlanTaskState.IN_PROGRESS and row.started_at is None:
            row.started_at = now
        if state in {PlanTaskState.COMPLETED, PlanTaskState.FAILED, PlanTaskState.SKIPPED, PlanTaskState.CANCELLED}:
            row.finished_at = now
        await db.commit()
    return await emit_plan_state(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        agent_name=agent_name,
    )
