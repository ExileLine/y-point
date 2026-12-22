# @Time    : 2026-12-10 16:15:00
# @Author  : yangyuexiong
# @File    : run_service.py

from typing import Any

from loguru import logger
import shortuuid
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.db import redis_client
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.db.session import AsyncSessionLocal
from app.core.enums import (
    InterruptKind,
    InterruptState,
    MessageRole,
    MessageState,
    MessageVisibility,
    RunFailureCode,
    RunKind,
    RunState,
    RunTriggerType,
    ThinkingMode,
)
from app.models.admin import Admin
from app.models.base import shanghai_now
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.runs.run_event import RunEvent
from app.models.runs.run_interrupt import RunInterrupt
from app.models.runs.run_plan_task import RunPlanTask
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage
from app.runtime.engine.pydantic_runner import execute_root_run
from app.runtime.engine.text_sanitizer import sanitize_llm_output_text
from app.runtime.events import ag_ui_mapper
from app.runtime.events.event_bus import run_event_bus
from app.runtime.executor.run_executor import ContextSupplementItem, run_executor
from app.services.agents.agent_service import build_agent_config_snapshot
from app.services.attachments.attachment_service import load_attachments_for_user, serialize_attachment
from app.services.teams.team_service import resolve_team_runtime_context


async def recover_orphaned_runs(*, grace_seconds: int = 0) -> int:
    """扫描并自愈失联的 QUEUED/RUNNING 孤儿 Run（含子 Agent）及悬空会话锁，不影响 WAITING_RESUME 审批态。"""
    now_dt = shanghai_now(naive=True)
    recovered_count = 0
    recovered_root_uids: set[str] = set()
    redis_active = redis_client.redis_pool is not None

    async with AsyncSessionLocal() as db:
        stale_runs = (
            await db.execute(
                select(AgentRun).where(
                    AgentRun.state.in_([RunState.QUEUED, RunState.RUNNING]),
                    AgentRun.is_deleted == 0,
                )
            )
        ).scalars().all()

        alive_cache: dict[str, bool] = {}
        for run in stale_runs:
            root_uid = run.root_run_uid or run.run_uid
            if root_uid not in alive_cache:
                alive_cache[root_uid] = await run_executor.is_run_alive_async(root_uid)
            if alive_cache[root_uid]:
                continue
            ref_time = run.started_at or run.create_time
            if redis_active and grace_seconds > 0 and ref_time is not None:
                if (now_dt - ref_time).total_seconds() < grace_seconds:
                    continue
            run.state = RunState.FAILED
            run.failure_code = RunFailureCode.INTERNAL_ERROR
            run.error_message = "服务重启或后台执行中断，已自动恢复会话状态"
            run.finished_at = now_dt
            recovered_count += 1
            recovered_root_uids.add(root_uid)

        locked_sessions = (
            await db.execute(
                select(AgentSession).where(
                    AgentSession.active_run_uid.is_not(None),
                    AgentSession.is_deleted == 0,
                )
            )
        ).scalars().all()
        if locked_sessions:
            active_uids = {s.active_run_uid for s in locked_sessions if s.active_run_uid}
            run_rows = (
                await db.execute(select(AgentRun).where(AgentRun.run_uid.in_(active_uids)))
            ).scalars().all()
            run_by_uid = {r.run_uid: r for r in run_rows}
            for sess in locked_sessions:
                target_run = run_by_uid.get(sess.active_run_uid or "")
                if (
                    target_run is None
                    or target_run.run_uid in recovered_root_uids
                    or target_run.state not in {RunState.QUEUED, RunState.RUNNING, RunState.WAITING_RESUME}
                ):
                    sess.active_run_uid = None

        await db.commit()

    if recovered_count:
        logger.warning(f">>> 启动自愈：已收敛 {recovered_count} 条失联的 QUEUED/RUNNING 孤儿运行记录并释放会话锁")
    return recovered_count


def _serialize_run(row: AgentRun) -> dict[str, Any]:
    """序列化单个 Run 实例。"""
    usage = row.usage_json or {}
    return {
        "run_uid": row.run_uid,
        "session_uid": row.session_uid,
        "root_run_uid": row.root_run_uid,
        "parent_run_uid": row.parent_run_uid,
        "parent_tool_call_id": row.parent_tool_call_id,
        "agent_uid": row.agent_uid,
        "agent_name": row.agent_name,
        "run_kind": row.run_kind,
        "depth": row.depth,
        "trigger_type": row.trigger_type,
        "state": row.state,
        "thinking_mode": row.thinking_mode,
        "output_summary": sanitize_llm_output_text(row.output_summary) if row.output_summary else row.output_summary,
        "failure_code": row.failure_code,
        "error_message": row.error_message,
        "step_count": row.step_count,
        "resumed_from_run_uid": row.resumed_from_run_uid,
        "model_code": usage.get("model_code"),
        "model_display_name": usage.get("model_display_name"),
        "fallback_used": bool(usage.get("fallback_used", False)),
        "fallback_from_display_name": usage.get("fallback_from_display_name"),
        "fallback_reason": usage.get("fallback_reason"),
        "started_at": row.started_at.strftime("%Y-%m-%d %H:%M:%S") if row.started_at else None,
        "finished_at": row.finished_at.strftime("%Y-%m-%d %H:%M:%S") if row.finished_at else None,
        "create_time": row.create_time.strftime("%Y-%m-%d %H:%M:%S") if row.create_time else None,
    }


async def submit_or_resume_run(
    db: AsyncSession,
    *,
    user_id: int,
    session_uid: str,
    user_message: str | None,
    agent_uid: str | None = None,
    team_uid: str | None = None,
    model_uid: str | None = None,
    apply_model_to_subagents: bool = False,
    thinking_mode: str = ThinkingMode.AUTO,
    idempotency_key: str | None = None,
    trigger_type: str = RunTriggerType.USER_MESSAGE,
    resumed_from_run_uid: str | None = None,
    requested_run_uid: str | None = None,
    resume_entries: list[dict[str, Any]] | None = None,
    extra_skill_uids: list[str] | None = None,
    extra_mcp_uids: list[str] | None = None,
    extra_kb_uids: list[str] | None = None,
    extra_tool_uids: list[str] | None = None,
    extra_subagent_uids: list[str] | None = None,
    attachment_uids: list[str] | None = None,
    enable_web_search: bool | None = None,
    enable_code_interpreter: bool | None = None,
    scheduled_task_uid: str | None = None,
    auto_submit: bool = True,
    actor: Admin | None = None,
) -> tuple[AgentRun, int]:
    """提交新 Run 或按 AG-UI resume 契约唤醒等待审批的 Run，返回 (root_run, start_after_seq)。"""
    session_row = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == session_uid,
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not session_row:
        raise CustomException(status_code=404, detail="会话不存在", custom_code=10002)

    # 1. 处理 AG-UI resume 恢复分支
    if resume_entries:
        target_run_uid = requested_run_uid or session_row.active_run_uid or session_row.last_run_uid
        if not target_run_uid:
            raise CustomException(status_code=400, detail="当前会话没有待恢复的运行实例", custom_code=10005)
        run_row = (
            await db.execute(select(AgentRun).where(AgentRun.run_uid == target_run_uid, AgentRun.session_uid == session_uid))
        ).scalars().first()
        if not run_row or run_row.state != RunState.WAITING_RESUME:
            raise CustomException(status_code=409, detail="目标运行实例当前未处于等待恢复状态", custom_code=409)

        for entry in resume_entries:
            int_uid = str(entry.get("interruptId") or "")
            int_row = (
                await db.execute(
                    select(RunInterrupt).where(
                        RunInterrupt.interrupt_uid == int_uid,
                        RunInterrupt.root_run_uid == run_row.root_run_uid,
                        RunInterrupt.state == InterruptState.PENDING,
                    )
                )
            ).scalars().first()
            if not int_row:
                raise CustomException(status_code=400, detail=f"无效或已处理的中断 ID: {int_uid}", custom_code=10005)
            payload_obj = entry.get("payload") or {}
            status_val = str(entry.get("status") or "resolved")
            if status_val == "cancelled" or (
                int_row.kind == InterruptKind.USER_INPUT and payload_obj.get("skipped") is True
            ):
                int_row.state = InterruptState.CANCELLED
            elif int_row.kind == InterruptKind.USER_INPUT:
                int_row.state = InterruptState.RESOLVED
            elif payload_obj.get("approved") is True:
                int_row.state = InterruptState.APPROVED
            elif payload_obj.get("approved") is False:
                int_row.state = InterruptState.REJECTED
            else:
                int_row.state = InterruptState.RESOLVED
            int_row.resolution_payload_json = payload_obj
            int_row.resolved_by_user_id = user_id
            int_row.resolved_at = shanghai_now(naive=True)

        await db.flush()
        remaining_pending = (
            await db.execute(
                select(RunInterrupt)
                .where(
                    RunInterrupt.root_run_uid == run_row.root_run_uid,
                    RunInterrupt.state == InterruptState.PENDING,
                    RunInterrupt.is_deleted == 0,
                )
                .order_by(RunInterrupt.id.asc())
            )
        ).scalars().all()

        last_event = (
            await db.execute(
                select(RunEvent.seq).where(RunEvent.root_run_uid == run_row.root_run_uid).order_by(RunEvent.seq.desc()).limit(1)
            )
        ).scalar()
        start_after_seq = int(last_event or 0)

        if remaining_pending:
            run_row.state = RunState.WAITING_RESUME
            await db.commit()
            remaining_payload = [
                {
                    "interrupt_uid": i.interrupt_uid,
                    "run_uid": i.run_uid,
                    "tool_call_id": i.tool_call_id,
                    "kind": i.kind,
                    "state": i.state,
                    "title": i.title,
                    "prompt_text": i.prompt_text,
                    "request_payload": i.request_payload_json or {},
                }
                for i in remaining_pending
            ]
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=run_row.root_run_uid,
                run_uid=run_row.run_uid,
                payload=ag_ui_mapper.state_delta([{"op": "replace", "path": "/interrupts", "value": remaining_payload}]),
            )
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=run_row.root_run_uid,
                run_uid=run_row.run_uid,
                payload=ag_ui_mapper.run_finished(session_uid, run_row.root_run_uid, result={"outcome": "waiting_resume"}),
            )
            return run_row, start_after_seq

        run_row.state = RunState.RUNNING
        await db.commit()

        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=run_row.root_run_uid,
            run_uid=run_row.run_uid,
            payload=ag_ui_mapper.state_delta(
                [
                    {
                        "op": "replace",
                        "path": "/interrupts",
                        "value": [],
                    },
                ]
            ),
        )
        run_executor.submit(
            run_row.root_run_uid,
            lambda: execute_root_run(root_run_uid=run_row.root_run_uid, resume_entries=resume_entries),
        )
        return run_row, start_after_seq

    # 2. 幂等校验
    if idempotency_key:
        existing = (
            await db.execute(
                select(AgentRun).where(
                    AgentRun.session_uid == session_uid,
                    AgentRun.idempotency_key == idempotency_key,
                )
            )
        ).scalars().first()
        if existing:
            return existing, 0

    # 3. 检查会话活跃 Run 互斥锁（遇到已失联的孤儿 QUEUED/RUNNING 运行实例时自动自愈解锁）
    if session_row.active_run_uid:
        active_run = (await db.execute(select(AgentRun).where(AgentRun.run_uid == session_row.active_run_uid))).scalars().first()
        if active_run and active_run.state == RunState.WAITING_RESUME:
            raise CustomException(
                status_code=409,
                detail="当前会话已有正在执行或等待确认的运行实例，请先等待完成、处理确认或取消当前运行",
                custom_code=409,
            )
        if active_run and active_run.state in {RunState.QUEUED, RunState.RUNNING}:
            root_uid_to_check = active_run.root_run_uid or active_run.run_uid
            is_alive = await run_executor.is_run_alive_async(root_uid_to_check)
            now_dt = shanghai_now(naive=True)
            ref_time = active_run.started_at or active_run.create_time
            within_redis_grace = (
                redis_client.redis_pool is not None
                and ref_time is not None
                and (now_dt - ref_time).total_seconds() < 10.0
            )
            if is_alive or within_redis_grace:
                raise CustomException(
                    status_code=409,
                    detail="当前会话已有正在执行或等待确认的运行实例，请先等待完成、处理确认或取消当前运行",
                    custom_code=409,
                )
            # 确认前序 Run 已失联，自愈该根 Run 及名下遗留子 Run 并释放互斥锁
            stuck_family = (
                await db.execute(
                    select(AgentRun).where(
                        AgentRun.root_run_uid == root_uid_to_check,
                        AgentRun.state.in_([RunState.QUEUED, RunState.RUNNING]),
                    )
                )
            ).scalars().all()
            for stuck_row in stuck_family:
                stuck_row.state = RunState.FAILED
                stuck_row.failure_code = RunFailureCode.INTERNAL_ERROR
                stuck_row.error_message = "前序运行实例已失联中断，系统已自动恢复会话锁"
                stuck_row.finished_at = now_dt
            logger.warning(
                f"检测到会话失联互斥锁，已自动收敛孤儿运行并放行新对话: session_uid={session_uid}, orphan_run_uid={active_run.run_uid}"
            )
        session_row.active_run_uid = None

    bound_attachments = await load_attachments_for_user(db, user_id, attachment_uids or [])
    clean_message = (user_message or "").strip()
    if not clean_message and bound_attachments:
        clean_message = "请分析我上传的图片或附件内容。"
    if not clean_message:
        raise CustomException(status_code=400, detail="用户输入消息不能为空", custom_code=10001)

    effective_actor = (
        actor
        if actor is not None
        else (await db.execute(select(Admin).where(Admin.id == user_id, Admin.is_deleted == 0))).scalars().first()
    )
    resolved_team_uid = (team_uid.strip() if isinstance(team_uid, str) and team_uid.strip() else None) or session_row.team_uid
    team_context = (
        await resolve_team_runtime_context(
            db,
            resolved_team_uid,
            actor=effective_actor,
            tolerate_missing=(team_uid is None),
        )
        if resolved_team_uid
        else None
    )
    target_agent_uid = agent_uid or (team_context["coordinator_agent_uid"] if team_context else session_row.default_agent_uid)
    snapshot = await build_agent_config_snapshot(
        db,
        target_agent_uid,
        user_message=clean_message,
        model_uid_override=model_uid,
        extra_skill_uids=extra_skill_uids,
        extra_mcp_uids=extra_mcp_uids,
        extra_kb_uids=extra_kb_uids,
        extra_tool_uids=extra_tool_uids,
        extra_subagent_uids=extra_subagent_uids,
        enable_web_search_override=enable_web_search,
        enable_code_interpreter_override=enable_code_interpreter,
        team_context=team_context,
        actor=effective_actor,
    )
    run_uid = f"run_{shortuuid.uuid()[:16]}"

    session_row.last_message_seq += 1
    if session_row.title in {None, "", "新对话"}:
        session_row.title = clean_message[:32]
    user_msg_uid = f"msg_{shortuuid.uuid()[:16]}"
    msg_parts: list[dict[str, Any]] = [{"type": "text", "content": clean_message}]
    for att in bound_attachments:
        att.session_uid = session_uid
        att.message_uid = user_msg_uid
        msg_parts.append({"type": "attachment", **serialize_attachment(att)})
    user_msg = SessionMessage(
        message_uid=user_msg_uid,
        session_uid=session_uid,
        root_run_uid=run_uid,
        run_uid=run_uid,
        seq=session_row.last_message_seq,
        role=MessageRole.USER,
        state=MessageState.COMPLETED,
        visibility=MessageVisibility.PUBLIC,
        content_text=clean_message,
        parts_json=msg_parts,
    )
    db.add(user_msg)

    run_row = AgentRun(
        run_uid=run_uid,
        session_uid=session_uid,
        root_run_uid=run_uid,
        parent_run_uid=None,
        agent_uid=target_agent_uid,
        agent_name=snapshot["agent"]["name"],
        run_kind=RunKind.ROOT,
        depth=0,
        trigger_type=trigger_type,
        state=RunState.QUEUED,
        idempotency_key=idempotency_key,
        thinking_mode=thinking_mode,
        input_payload_json={
            "message": clean_message,
            "attachment_uids": [a.attachment_uid for a in bound_attachments],
            "extra_subagent_uids": list(extra_subagent_uids or []),
            "team_uid": team_context["team_uid"] if team_context else None,
            "enable_web_search": enable_web_search,
            "enable_code_interpreter": enable_code_interpreter,
            **(
                {"subagent_model_uid_override": model_uid.strip()}
                if (apply_model_to_subagents and isinstance(model_uid, str) and model_uid.strip())
                else {}
            ),
            **({"scheduled_task_uid": scheduled_task_uid} if scheduled_task_uid else {}),
        },
        agent_config_snapshot_json=snapshot,
        resumed_from_run_uid=resumed_from_run_uid,
    )
    db.add(run_row)
    session_row.active_run_uid = run_uid
    session_row.last_run_uid = run_uid
    await db.commit()
    await db.refresh(run_row)

    if auto_submit:
        run_executor.submit(run_uid, lambda: execute_root_run(root_run_uid=run_uid))
    return run_row, 0


async def list_runs(
    db: AsyncSession,
    user_id: int,
    *,
    state: str | None = None,
    session_uid: str | None = None,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """分页查询当前用户的顶层运行实例列表，支持状态、会话与关键词筛选。"""
    stmt = (
        select(AgentRun)
        .join(AgentSession, AgentRun.session_uid == AgentSession.session_uid)
        .where(
            AgentSession.user_id == user_id,
            AgentSession.is_deleted == 0,
            AgentRun.run_kind == RunKind.ROOT,
            AgentRun.is_deleted == 0,
        )
    )
    if state:
        stmt = stmt.where(AgentRun.state == state)
    if session_uid:
        stmt = stmt.where(AgentRun.session_uid == session_uid)
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                AgentRun.run_uid.ilike(pat),
                AgentRun.agent_name.ilike(pat),
                AgentRun.output_summary.ilike(pat),
            )
        )
    stmt = stmt.order_by(AgentRun.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    return build_page_result([_serialize_run(r) for r in rows], total=total, page=safe_page, page_size=safe_size)


async def get_run_tree(db: AsyncSession, user_id: int, run_uid: str) -> dict[str, Any]:
    """查询指定 Run 所属的完整主/子 Run 树、任务拆解、工具调用与产物。"""
    target = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid, AgentRun.is_deleted == 0))).scalars().first()
    if not target:
        raise CustomException(status_code=404, detail="运行实例不存在", custom_code=10002)

    sess = (
        await db.execute(select(AgentSession).where(AgentSession.session_uid == target.session_uid, AgentSession.user_id == user_id))
    ).scalars().first()
    if not sess:
        raise CustomException(status_code=403, detail="无权查看该运行实例", custom_code=403)

    root_uid = target.root_run_uid
    runs = (
        await db.execute(
            select(AgentRun).where(AgentRun.root_run_uid == root_uid, AgentRun.is_deleted == 0).order_by(AgentRun.depth.asc(), AgentRun.id.asc())
        )
    ).scalars().all()
    plans = (
        await db.execute(
            select(RunPlanTask)
            .where(RunPlanTask.root_run_uid == root_uid, RunPlanTask.is_deleted == 0)
            .order_by(RunPlanTask.sort_order.asc(), RunPlanTask.id.asc())
        )
    ).scalars().all()
    tools = (
        await db.execute(
            select(RunToolInvocation).where(RunToolInvocation.root_run_uid == root_uid, RunToolInvocation.is_deleted == 0).order_by(RunToolInvocation.id.asc())
        )
    ).scalars().all()
    artifacts = (
        await db.execute(
            select(RunArtifact).where(RunArtifact.root_run_uid == root_uid, RunArtifact.is_deleted == 0).order_by(RunArtifact.id.asc())
        )
    ).scalars().all()

    root_run_obj = next((r for r in runs if r.run_uid == root_uid), runs[0] if runs else target)
    root_snapshot = root_run_obj.agent_config_snapshot_json or {}

    return {
        "root_run_uid": root_uid,
        "session_uid": target.session_uid,
        "team": root_snapshot.get("team"),
        "subagent_routing": root_snapshot.get("subagent_routing"),
        "mcp_routing": root_snapshot.get("mcp_routing"),
        "kb_routing": root_snapshot.get("kb_routing"),
        "skill_routing": root_snapshot.get("skill_routing"),
        "tool_routing": root_snapshot.get("tool_routing"),
        "runs": [_serialize_run(r) for r in runs],
        "plan_tasks": [
            {
                "task_uid": p.task_uid,
                "run_uid": p.run_uid,
                "title": p.title,
                "state": p.state,
                "progress_percent": p.progress_percent,
                "result_summary": p.result_summary,
            }
            for p in plans
        ],
        "tool_invocations": [
            {
                "invocation_uid": t.invocation_uid,
                "tool_call_id": t.tool_call_id,
                "run_uid": t.run_uid,
                "tool_name": t.tool_name,
                "tool_source": t.tool_source,
                "state": t.state,
                "arguments_json": t.arguments_json or {},
                "result_preview": t.result_preview,
                "duration_ms": t.duration_ms,
                "error_message": t.error_message,
            }
            for t in tools
        ],
        "artifacts": [
            {
                "artifact_uid": a.artifact_uid,
                "run_uid": a.run_uid,
                "name": a.name,
                "kind": a.kind,
                "mime_type": a.mime_type,
                "size_bytes": a.size_bytes,
                "state": a.state,
            }
            for a in artifacts
        ],
    }


async def cancel_run(db: AsyncSession, user_id: int, run_uid: str) -> dict[str, Any]:
    """取消指定根 Run 及全部活跃子 Run。"""
    target = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid, AgentRun.is_deleted == 0))).scalars().first()
    if not target:
        raise CustomException(status_code=404, detail="运行实例不存在", custom_code=10002)

    sess = (
        await db.execute(select(AgentSession).where(AgentSession.session_uid == target.session_uid, AgentSession.user_id == user_id))
    ).scalars().first()
    if not sess:
        raise CustomException(status_code=403, detail="无权操作该运行实例", custom_code=403)

    root_uid = target.root_run_uid
    had_local_task = run_executor.has_active_local_task(root_uid)
    await run_executor.request_cancel_async(root_uid)
    now_dt = shanghai_now(naive=True)
    rows = (await db.execute(select(AgentRun).where(AgentRun.root_run_uid == root_uid))).scalars().all()
    for row in rows:
        if row.state in {RunState.QUEUED, RunState.RUNNING, RunState.WAITING_RESUME}:
            row.state = RunState.CANCELLED
            row.failure_code = RunFailureCode.CANCELLED_BY_USER
            row.error_message = "运行已被用户取消"
            row.finished_at = now_dt
    pending_ints = (
        await db.execute(
            select(RunInterrupt).where(
                RunInterrupt.root_run_uid == root_uid,
                RunInterrupt.state == InterruptState.PENDING,
                RunInterrupt.is_deleted == 0,
            )
        )
    ).scalars().all()
    for intr in pending_ints:
        intr.state = InterruptState.CANCELLED
        intr.resolved_at = now_dt

    # 清理该 Run 下尚未进入模型上下文的补充消息，避免取消后残留在历史记录中
    queued_supplements = (
        await db.execute(
            select(SessionMessage).where(
                SessionMessage.root_run_uid == root_uid,
                SessionMessage.role == MessageRole.USER,
                SessionMessage.is_deleted == 0,
            )
        )
    ).scalars().all()
    cancelled_supplement_ids: list[tuple[str, str | None]] = []
    for sm in queued_supplements:
        supp_part = _find_supplement_part(sm.parts_json)
        if supp_part and supp_part.get("status") == "queued":
            sm.parts_json = _replace_supplement_part(sm.parts_json, status="cancelled")
            sm.is_deleted = 1
            cancelled_supplement_ids.append((sm.message_uid, supp_part.get("enqueue_id")))

    if sess.active_run_uid == root_uid:
        sess.active_run_uid = None
    await db.commit()

    for sm_uid, enq_id in cancelled_supplement_ids:
        try:
            await run_event_bus.publish(
                session_uid=sess.session_uid,
                root_run_uid=root_uid,
                run_uid=root_uid,
                payload=ag_ui_mapper.context_supplement_cancelled(
                    message_id=sm_uid,
                    enqueue_id=enq_id,
                    reason="run_cancelled",
                ),
            )
        except Exception:
            pass

    if not had_local_task:
        try:
            if pending_ints:
                await run_event_bus.publish(
                    session_uid=sess.session_uid,
                    root_run_uid=root_uid,
                    run_uid=root_uid,
                    payload=ag_ui_mapper.state_delta([{"op": "replace", "path": "/interrupts", "value": []}]),
                )
            await run_event_bus.publish(
                session_uid=sess.session_uid,
                root_run_uid=root_uid,
                run_uid=root_uid,
                payload=ag_ui_mapper.run_error("运行已被用户取消", code=RunFailureCode.CANCELLED_BY_USER),
            )
        except Exception:
            pass

    return {
        "run_uid": root_uid,
        "state": RunState.CANCELLED,
    }


def _find_supplement_part(parts: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """从 SessionMessage.parts_json 中提取 context_supplement 元数据项。"""
    for item in parts or []:
        if isinstance(item, dict) and item.get("type") == "context_supplement":
            return item
    return None


def _replace_supplement_part(
    parts: list[dict[str, Any]] | None,
    *,
    status: str | None = None,
    enqueue_id: str | None = None,
) -> list[dict[str, Any]]:
    """生成更新后的 parts_json 新列表拷贝，确保 SQLAlchemy 捕获 JSON 字段变更。"""
    next_parts: list[dict[str, Any]] = []
    for item in parts or []:
        if isinstance(item, dict) and item.get("type") == "context_supplement":
            updated = dict(item)
            if status is not None:
                updated["status"] = status
            if enqueue_id is not None:
                updated["enqueue_id"] = enqueue_id
            next_parts.append(updated)
        else:
            next_parts.append(dict(item) if isinstance(item, dict) else item)
    return next_parts


async def append_run_context(
    db: AsyncSession,
    *,
    user_id: int,
    run_uid: str,
    message: str,
    attachment_uids: list[str] | None = None,
    mode: str = "steer",
) -> dict[str, Any]:
    """在 Run 执行中或等待审批期间动态补充上下文；若 Run 已结束则返回 run_already_finished 供前端无感转新轮次。"""
    target = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid, AgentRun.is_deleted == 0))).scalars().first()
    if not target:
        raise CustomException(status_code=404, detail="运行实例不存在", custom_code=10002)

    sess = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == target.session_uid,
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not sess:
        raise CustomException(status_code=403, detail="无权操作该运行实例", custom_code=403)

    root_uid = target.root_run_uid
    root_run = (
        target
        if target.run_uid == root_uid
        else (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_uid, AgentRun.is_deleted == 0))).scalars().first()
    )
    if not root_run:
        raise CustomException(status_code=404, detail="根运行实例不存在", custom_code=10002)

    active_states = {RunState.QUEUED, RunState.RUNNING, RunState.WAITING_RESUME}
    if root_run.state not in active_states:
        return {
            "action": "run_already_finished",
            "run_uid": root_uid,
            "run_state": root_run.state,
        }

    bound_attachments = await load_attachments_for_user(db, user_id, attachment_uids or [])
    clean_message = (message or "").strip()
    if not clean_message and bound_attachments:
        clean_message = "请结合我补充上传的附件内容继续处理。"
    if not clean_message:
        raise CustomException(status_code=400, detail="补充上下文内容不能为空", custom_code=10001)

    normalized_mode = "when_idle" if mode == "when_idle" else "steer"
    sess.last_message_seq += 1
    msg_uid = f"msg_{shortuuid.uuid()[:16]}"
    serialized_atts: list[dict[str, Any]] = []
    msg_parts: list[dict[str, Any]] = [
        {
            "type": "context_supplement",
            "mode": normalized_mode,
            "status": "queued",
            "enqueue_id": None,
        },
        {"type": "text", "content": clean_message},
    ]
    for att in bound_attachments:
        att.session_uid = sess.session_uid
        att.message_uid = msg_uid
        ser = serialize_attachment(att)
        serialized_atts.append(ser)
        msg_parts.append({"type": "attachment", **ser})

    user_msg = SessionMessage(
        message_uid=msg_uid,
        session_uid=sess.session_uid,
        root_run_uid=root_uid,
        run_uid=root_uid,
        seq=sess.last_message_seq,
        role=MessageRole.USER,
        state=MessageState.COMPLETED,
        visibility=MessageVisibility.PUBLIC,
        content_text=clean_message,
        parts_json=msg_parts,
    )
    db.add(user_msg)
    await db.commit()

    enq_id: str | None = None
    if root_run.state in {RunState.QUEUED, RunState.RUNNING}:
        item = ContextSupplementItem(
            message_uid=msg_uid,
            content=clean_message,
            attachment_uids=[a.attachment_uid for a in bound_attachments],
            mode=normalized_mode,
        )
        dispatched, enq_id = await run_executor.push_supplement_async(root_uid, item)
        if not dispatched:
            await db.refresh(root_run)
            if root_run.state not in active_states:
                user_msg.parts_json = _replace_supplement_part(user_msg.parts_json, status="cancelled")
                user_msg.is_deleted = 1
                await db.commit()
                return {
                    "action": "run_already_finished",
                    "run_uid": root_uid,
                    "run_state": root_run.state,
                }
        elif enq_id:
            user_msg.parts_json = _replace_supplement_part(user_msg.parts_json, enqueue_id=enq_id)
            await db.commit()

    await run_event_bus.publish(
        session_uid=sess.session_uid,
        root_run_uid=root_uid,
        run_uid=root_uid,
        payload=ag_ui_mapper.context_supplement_queued(
            message_id=msg_uid,
            content=clean_message,
            attachments=serialized_atts,
            mode=normalized_mode,
            enqueue_id=enq_id,
        ),
    )

    return {
        "action": "queued",
        "run_uid": root_uid,
        "message_uid": msg_uid,
        "enqueue_id": enq_id,
        "mode": normalized_mode,
        "status": "queued",
        "content": clean_message,
        "attachments": serialized_atts,
    }


async def cancel_run_context(
    db: AsyncSession,
    *,
    user_id: int,
    run_uid: str,
    message_uid: str,
) -> dict[str, Any]:
    """撤回指定 Run 中尚未进入模型上下文的补充消息。"""
    target = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid, AgentRun.is_deleted == 0))).scalars().first()
    if not target:
        raise CustomException(status_code=404, detail="运行实例不存在", custom_code=10002)

    sess = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == target.session_uid,
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not sess:
        raise CustomException(status_code=403, detail="无权操作该运行实例", custom_code=403)

    root_uid = target.root_run_uid
    root_run = (
        target
        if target.run_uid == root_uid
        else (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_uid, AgentRun.is_deleted == 0))).scalars().first()
    )
    if not root_run:
        raise CustomException(status_code=404, detail="根运行实例不存在", custom_code=10002)

    msg = (
        await db.execute(
            select(SessionMessage).where(
                SessionMessage.message_uid == message_uid,
                SessionMessage.root_run_uid == root_uid,
                SessionMessage.role == MessageRole.USER,
                SessionMessage.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not msg:
        raise CustomException(status_code=404, detail="补充消息不存在或已撤回", custom_code=10002)

    supp_part = _find_supplement_part(msg.parts_json)
    if not supp_part:
        raise CustomException(status_code=400, detail="目标消息不是运行中补充上下文", custom_code=10005)

    if supp_part.get("status") == "injected":
        return {
            "cancelled": False,
            "already_injected": True,
            "message_uid": message_uid,
            "content": msg.content_text,
        }

    if root_run.state == RunState.WAITING_RESUME:
        cancelled = True
    else:
        cancelled = await run_executor.cancel_supplement_async(root_uid, message_uid)

    await db.refresh(msg)
    refreshed_part = _find_supplement_part(msg.parts_json)
    if refreshed_part and refreshed_part.get("status") == "injected":
        return {
            "cancelled": False,
            "already_injected": True,
            "message_uid": message_uid,
            "content": msg.content_text,
        }

    if not cancelled and root_run.state in {RunState.QUEUED, RunState.RUNNING}:
        return {
            "cancelled": False,
            "already_injected": True,
            "message_uid": message_uid,
            "content": msg.content_text,
        }

    enq_id = (refreshed_part or supp_part).get("enqueue_id")
    msg.parts_json = _replace_supplement_part(msg.parts_json, status="cancelled")
    msg.is_deleted = 1
    await db.commit()

    await run_event_bus.publish(
        session_uid=sess.session_uid,
        root_run_uid=root_uid,
        run_uid=root_uid,
        payload=ag_ui_mapper.context_supplement_cancelled(
            message_id=message_uid,
            enqueue_id=enq_id,
            reason="withdrawn_by_user",
        ),
    )
    return {
        "cancelled": True,
        "already_injected": False,
        "message_uid": message_uid,
        "content": msg.content_text,
    }
