# @Time    : 2026-12-22 21:42:00
# @Author  : yangyuexiong
# @File    : inbox_service.py

from datetime import datetime, timedelta
import re
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import InterruptKind, InterruptState, MessageRole, MessageVisibility, RunKind, RunState, RunTriggerType
from app.core.security import decrypt_secret
from app.db.pagination import build_page_result
from app.models.admin import Admin
from app.models.automations.scheduled_task import ScheduledTask
from app.models.base import shanghai_now
from app.models.inbox.inbox_item_state import InboxItemState
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.runs.run_interrupt import RunInterrupt
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage
from app.models.sessions.session_share import SessionShare
from app.models.teams.agent_team import AgentTeam
from app.runtime.engine.text_sanitizer import sanitize_llm_output_text
from app.services.runs import run_service

_DELIVERY_WINDOW_DAYS = 30
_ALERT_WINDOW_DAYS = 14
_RESOLVED_INTERRUPT_WINDOW_DAYS = 14
_ITEM_KEY_RE = re.compile(r"^(delivery|alert):([A-Za-z0-9_-]{4,80})$")


def _fmt_dt(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else None


def _detect_action_subtype(intr: RunInterrupt) -> str:
    """识别待批拍板子类型：sop_confirmation / user_question / tool_approval / subagent_escalation。"""
    req = intr.request_payload_json or {}
    if intr.kind == InterruptKind.USER_INPUT:
        if "_sop_stage_result" in req or str(intr.title or "").startswith("SOP 阶段确认"):
            return "sop_confirmation"
        return "user_question"
    if intr.kind == InterruptKind.TOOL_APPROVAL:
        return "tool_approval"
    return "subagent_escalation"


def _sanitize_request_payload(raw_payload: dict[str, Any] | None) -> dict[str, Any]:
    """清理内部字段（如 _sop_stage_result），仅向前端暴露安全的交互与展示信息。"""
    if not isinstance(raw_payload, dict):
        return {}
    return {k: v for k, v in raw_payload.items() if not str(k).startswith("_")}


async def _load_state_map(db: AsyncSession, user_id: int) -> dict[str, InboxItemState]:
    rows = (
        await db.execute(
            select(InboxItemState).where(
                InboxItemState.user_id == user_id,
                InboxItemState.is_deleted == 0,
            )
        )
    ).scalars().all()
    return {r.item_key: r for r in rows}


async def _query_pending_interrupt_rows(
    db: AsyncSession,
    user_id: int,
) -> list[tuple[RunInterrupt, AgentRun, AgentSession]]:
    rows = (
        await db.execute(
            select(RunInterrupt, AgentRun, AgentSession)
            .join(AgentRun, RunInterrupt.root_run_uid == AgentRun.run_uid)
            .join(AgentSession, RunInterrupt.session_uid == AgentSession.session_uid)
            .where(
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
                AgentRun.is_deleted == 0,
                AgentRun.state == RunState.WAITING_RESUME,
                RunInterrupt.is_deleted == 0,
                RunInterrupt.state == InterruptState.PENDING,
            )
            .order_by(desc(RunInterrupt.create_time), desc(RunInterrupt.id))
            .limit(100)
        )
    ).all()
    return [(r[0], r[1], r[2]) for r in rows]


async def _query_resolved_interrupt_rows(
    db: AsyncSession,
    user_id: int,
    *,
    cutoff: datetime,
) -> list[tuple[RunInterrupt, AgentRun, AgentSession]]:
    rows = (
        await db.execute(
            select(RunInterrupt, AgentRun, AgentSession)
            .join(AgentRun, RunInterrupt.root_run_uid == AgentRun.run_uid)
            .join(AgentSession, RunInterrupt.session_uid == AgentSession.session_uid)
            .where(
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
                AgentRun.is_deleted == 0,
                RunInterrupt.is_deleted == 0,
                RunInterrupt.state != InterruptState.PENDING,
                RunInterrupt.resolved_at.is_not(None),
                RunInterrupt.resolved_at >= cutoff,
            )
            .order_by(desc(RunInterrupt.resolved_at), desc(RunInterrupt.id))
            .limit(60)
        )
    ).all()
    return [(r[0], r[1], r[2]) for r in rows]


async def _query_delivery_run_rows(
    db: AsyncSession,
    user_id: int,
    *,
    cutoff: datetime,
    limit: int = 120,
) -> list[tuple[AgentRun, AgentSession]]:
    rows = (
        await db.execute(
            select(AgentRun, AgentSession)
            .join(AgentSession, AgentRun.session_uid == AgentSession.session_uid)
            .where(
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
                AgentRun.is_deleted == 0,
                AgentRun.run_kind == RunKind.ROOT,
                AgentRun.trigger_type.in_([RunTriggerType.SCHEDULED, RunTriggerType.WEBHOOK, RunTriggerType.WORKSHOP]),
                AgentRun.state == RunState.COMPLETED,
                AgentRun.create_time >= cutoff,
            )
            .order_by(desc(AgentRun.finished_at), desc(AgentRun.id))
            .limit(limit)
        )
    ).all()
    return [(r[0], r[1]) for r in rows]


async def _query_alert_run_rows(
    db: AsyncSession,
    user_id: int,
    *,
    cutoff: datetime,
    limit: int = 120,
) -> list[tuple[AgentRun, AgentSession]]:
    rows = (
        await db.execute(
            select(AgentRun, AgentSession)
            .join(AgentSession, AgentRun.session_uid == AgentSession.session_uid)
            .where(
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
                AgentRun.is_deleted == 0,
                AgentRun.run_kind == RunKind.ROOT,
                AgentRun.state.in_([RunState.FAILED, RunState.TIMED_OUT]),
                AgentRun.create_time >= cutoff,
            )
            .order_by(desc(AgentRun.finished_at), desc(AgentRun.id))
            .limit(limit)
        )
    ).all()
    return [(r[0], r[1]) for r in rows]


async def get_inbox_summary(db: AsyncSession, user_id: int) -> dict[str, Any]:
    """轻量统计当前用户的待批拍板数、未读自动化早报数、未读异常告警数与侧边栏角标总数。"""
    now = shanghai_now(naive=True)
    delivery_cutoff = now - timedelta(days=_DELIVERY_WINDOW_DAYS)
    alert_cutoff = now - timedelta(days=_ALERT_WINDOW_DAYS)

    state_map = await _load_state_map(db, user_id)
    pending_rows = await _query_pending_interrupt_rows(db, user_id)
    delivery_rows = await _query_delivery_run_rows(db, user_id, cutoff=delivery_cutoff, limit=200)
    alert_rows = await _query_alert_run_rows(db, user_id, cutoff=alert_cutoff, limit=200)

    pending_actions = len(pending_rows)
    unread_deliveries = 0
    for run, _sess in delivery_rows:
        st = state_map.get(f"delivery:{run.run_uid}")
        if st and (st.is_archived or st.is_read):
            continue
        unread_deliveries += 1

    unread_alerts = 0
    for run, _sess in alert_rows:
        st = state_map.get(f"alert:{run.run_uid}")
        if st and (st.is_archived or st.is_read):
            continue
        unread_alerts += 1

    unread_total = unread_deliveries + unread_alerts
    badge_total = pending_actions + unread_total
    return {
        "pending_actions": pending_actions,
        "unread_deliveries": unread_deliveries,
        "unread_alerts": unread_alerts,
        "unread_total": unread_total,
        "badge_total": badge_total,
        "has_urgent": pending_actions > 0,
    }


async def list_inbox_items(
    db: AsyncSession,
    user_id: int,
    *,
    tab: str = "all",
    unread_only: bool = False,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """分页聚合返回跨会话待批拍板、自动化早报交付、异常告警及已归档/已处理记录。"""
    safe_tab = (tab or "all").strip().lower()
    if safe_tab not in {"all", "pending_action", "automation_delivery", "run_alert", "archived"}:
        safe_tab = "all"
    safe_page = max(1, int(page or 1))
    safe_size = max(1, min(int(page_size or 20), 100))
    keyword = (q or "").strip().lower()

    now = shanghai_now(naive=True)
    delivery_cutoff = now - timedelta(days=_DELIVERY_WINDOW_DAYS)
    alert_cutoff = now - timedelta(days=_ALERT_WINDOW_DAYS)
    resolved_cutoff = now - timedelta(days=_RESOLVED_INTERRUPT_WINDOW_DAYS)

    state_map = await _load_state_map(db, user_id)
    pending_rows = await _query_pending_interrupt_rows(db, user_id)
    delivery_rows = await _query_delivery_run_rows(db, user_id, cutoff=delivery_cutoff)
    alert_rows = await _query_alert_run_rows(db, user_id, cutoff=alert_cutoff)
    resolved_rows = await _query_resolved_interrupt_rows(db, user_id, cutoff=resolved_cutoff) if safe_tab == "archived" else []

    # 同步计算实时 summary 避免前端重复往返
    unread_deliveries = 0
    for run, _sess in delivery_rows:
        st = state_map.get(f"delivery:{run.run_uid}")
        if not (st and (st.is_archived or st.is_read)):
            unread_deliveries += 1
    unread_alerts = 0
    for run, _sess in alert_rows:
        st = state_map.get(f"alert:{run.run_uid}")
        if not (st and (st.is_archived or st.is_read)):
            unread_alerts += 1
    summary = {
        "pending_actions": len(pending_rows),
        "unread_deliveries": unread_deliveries,
        "unread_alerts": unread_alerts,
        "unread_total": unread_deliveries + unread_alerts,
        "badge_total": len(pending_rows) + unread_deliveries + unread_alerts,
        "has_urgent": len(pending_rows) > 0,
    }

    # 收集需要批量富化的关联实体 ID（零 N+1 查询）
    all_runs: list[AgentRun] = (
        [r for _i, r, _s in pending_rows]
        + [r for _i, r, _s in resolved_rows]
        + [r for r, _s in delivery_rows]
        + [r for r, _s in alert_rows]
    )
    all_sessions: list[AgentSession] = (
        [s for _i, _r, s in pending_rows]
        + [s for _i, _r, s in resolved_rows]
        + [s for _r, s in delivery_rows]
        + [s for _r, s in alert_rows]
    )

    team_uids = {s.team_uid for s in all_sessions if s.team_uid}
    team_map: dict[str, AgentTeam] = {}
    if team_uids:
        team_rows = (
            await db.execute(select(AgentTeam).where(AgentTeam.team_uid.in_(list(team_uids)), AgentTeam.is_deleted == 0))
        ).scalars().all()
        team_map = {t.team_uid: t for t in team_rows}

    task_uids = {
        str((r.input_payload_json or {}).get("scheduled_task_uid") or "").strip()
        for r in all_runs
        if (r.input_payload_json or {}).get("scheduled_task_uid")
    }
    task_map: dict[str, ScheduledTask] = {}
    if task_uids:
        task_rows = (
            await db.execute(
                select(ScheduledTask).where(
                    ScheduledTask.task_uid.in_(list(task_uids)),
                    ScheduledTask.is_deleted == 0,
                )
            )
        ).scalars().all()
        task_map = {t.task_uid: t for t in task_rows}

    delivery_run_uids = [r.run_uid for r, _s in delivery_rows]
    artifacts_by_root: dict[str, list[dict[str, Any]]] = {}
    full_md_by_run: dict[str, str] = {}
    share_by_session: dict[str, dict[str, str]] = {}

    if delivery_run_uids:
        art_rows = (
            await db.execute(
                select(RunArtifact)
                .where(RunArtifact.root_run_uid.in_(delivery_run_uids), RunArtifact.is_deleted == 0)
                .order_by(RunArtifact.id.asc())
            )
        ).scalars().all()
        for art in art_rows:
            artifacts_by_root.setdefault(art.root_run_uid, []).append(
                {
                    "artifact_uid": art.artifact_uid,
                    "run_uid": art.run_uid,
                    "root_run_uid": art.root_run_uid,
                    "message_uid": art.message_uid,
                    "name": art.name,
                    "kind": art.kind,
                    "mime_type": art.mime_type,
                    "size_bytes": art.size_bytes,
                    "state": art.state,
                }
            )

        msg_rows = (
            await db.execute(
                select(SessionMessage)
                .where(
                    SessionMessage.run_uid.in_(delivery_run_uids),
                    SessionMessage.role == MessageRole.ASSISTANT,
                    SessionMessage.visibility == MessageVisibility.PUBLIC,
                    SessionMessage.is_deleted == 0,
                )
                .order_by(SessionMessage.seq.asc(), SessionMessage.id.asc())
            )
        ).scalars().all()
        for m in msg_rows:
            if m.run_uid and m.content_text:
                full_md_by_run[m.run_uid] = sanitize_llm_output_text(m.content_text)

        delivery_sess_uids = list({s.session_uid for _r, s in delivery_rows})
        if delivery_sess_uids:
            share_rows = (
                await db.execute(
                    select(SessionShare)
                    .where(
                        SessionShare.session_uid.in_(delivery_sess_uids),
                        SessionShare.owner_id == user_id,
                        SessionShare.is_revoked.is_(False),
                        SessionShare.is_deleted == 0,
                    )
                    .order_by(desc(SessionShare.id))
                )
            ).scalars().all()
            pub_base = (get_config().PUBLIC_BASE_URL or "").strip().rstrip("/")
            for sh in share_rows:
                if sh.session_uid in share_by_session:
                    continue
                if sh.expires_at and sh.expires_at <= now:
                    continue
                try:
                    raw_tok = decrypt_secret(sh.share_token_encrypted)
                except Exception:
                    continue
                if raw_tok:
                    share_path = f"/s/{raw_tok}"
                    share_by_session[sh.session_uid] = {
                        "share_uid": sh.share_uid,
                        "share_path": share_path,
                        "share_url": f"{pub_base}{share_path}" if pub_base else share_path,
                    }

    def _serialize_interrupt_item(
        intr: RunInterrupt,
        run: AgentRun,
        sess: AgentSession,
        *,
        is_resolved_archive: bool = False,
    ) -> dict[str, Any]:
        team_obj = team_map.get(sess.team_uid) if sess.team_uid else None
        subtype = _detect_action_subtype(intr)
        safe_req = _sanitize_request_payload(intr.request_payload_json)
        ts = (intr.resolved_at if is_resolved_archive and intr.resolved_at else intr.create_time) or now
        return {
            "item_key": f"interrupt:{intr.interrupt_uid}",
            "category": "pending_action",
            "action_subtype": subtype,
            "is_read": is_resolved_archive,
            "is_archived": is_resolved_archive,
            "is_resolved": is_resolved_archive,
            "interrupt_state": intr.state,
            "title": intr.title,
            "summary": intr.prompt_text or str(safe_req.get("question") or safe_req.get("context") or ""),
            "session_uid": sess.session_uid,
            "session_title": sess.title or "未命名会话",
            "run_uid": run.run_uid,
            "root_run_uid": run.root_run_uid,
            "agent_uid": run.agent_uid,
            "agent_name": run.agent_name,
            "team_uid": sess.team_uid,
            "team_name": team_obj.name if team_obj else None,
            "trigger_type": run.trigger_type,
            "created_at": _fmt_dt(ts),
            "_sort_ts": ts.timestamp(),
            "_pin_priority": 0 if not is_resolved_archive else 1,
            "interrupt": {
                "interrupt_uid": intr.interrupt_uid,
                "run_uid": intr.run_uid,
                "tool_call_id": intr.tool_call_id,
                "kind": intr.kind,
                "state": intr.state,
                "title": intr.title,
                "prompt_text": intr.prompt_text,
                "request_payload": safe_req,
                "resolution_payload": intr.resolution_payload_json,
                "resolved_at": _fmt_dt(intr.resolved_at),
            },
            "artifacts": [],
        }

    def _serialize_delivery_item(run: AgentRun, sess: AgentSession) -> dict[str, Any]:
        item_key = f"delivery:{run.run_uid}"
        st = state_map.get(item_key)
        task_uid = str((run.input_payload_json or {}).get("scheduled_task_uid") or "").strip() or None
        workshop_project_uid = str((run.input_payload_json or {}).get("workshop_project_uid") or "").strip() or None
        workshop_title = str((run.input_payload_json or {}).get("workshop_title") or "").strip() or None
        task_obj = task_map.get(task_uid) if task_uid else None
        team_obj = team_map.get(sess.team_uid) if sess.team_uid else None
        usage = run.usage_json or {}
        clean_summary = sanitize_llm_output_text(run.output_summary or "")
        full_md = full_md_by_run.get(run.run_uid) or clean_summary
        ts = run.finished_at or run.create_time or now
        if workshop_title:
            title = f"长文工坊交付：《{workshop_title}》"
        elif task_obj:
            title = task_obj.name
        else:
            title = sess.title or f"{run.agent_name} 自动化报告"
        return {
            "item_key": item_key,
            "category": "automation_delivery",
            "is_read": bool(st and (st.is_read or st.is_archived)),
            "is_archived": bool(st and st.is_archived),
            "title": title,
            "summary": clean_summary[:320] if clean_summary else full_md[:320],
            "full_markdown": full_md,
            "session_uid": sess.session_uid,
            "session_title": sess.title or title,
            "run_uid": run.run_uid,
            "root_run_uid": run.root_run_uid,
            "agent_uid": run.agent_uid,
            "agent_name": run.agent_name,
            "team_uid": sess.team_uid,
            "team_name": team_obj.name if team_obj else None,
            "trigger_type": run.trigger_type,
            "scheduled_task_uid": task_uid,
            "workshop_project_uid": workshop_project_uid,
            "task_name": task_obj.name if task_obj else None,
            "schedule_trigger_type": task_obj.trigger_type if task_obj else None,
            "model_display_name": usage.get("model_display_name") or usage.get("model_code"),
            "duration_ms": usage.get("duration_ms"),
            "total_tokens": usage.get("total_tokens"),
            "artifacts": artifacts_by_root.get(run.run_uid, []),
            "share": share_by_session.get(sess.session_uid),
            "created_at": _fmt_dt(ts),
            "_sort_ts": ts.timestamp(),
            "_pin_priority": 1,
        }

    def _serialize_alert_item(run: AgentRun, sess: AgentSession) -> dict[str, Any]:
        item_key = f"alert:{run.run_uid}"
        st = state_map.get(item_key)
        task_uid = str((run.input_payload_json or {}).get("scheduled_task_uid") or "").strip() or None
        workshop_project_uid = str((run.input_payload_json or {}).get("workshop_project_uid") or "").strip() or None
        workshop_title = str((run.input_payload_json or {}).get("workshop_title") or "").strip() or None
        task_obj = task_map.get(task_uid) if task_uid else None
        team_obj = team_map.get(sess.team_uid) if sess.team_uid else None
        ts = run.finished_at or run.create_time or now
        if workshop_title:
            title = f"长文工坊异常：《{workshop_title}》"
        elif task_obj:
            title = f"自动化任务异常：{task_obj.name}"
        else:
            title = f"运行异常：{sess.title or run.agent_name}"
        return {
            "item_key": item_key,
            "category": "run_alert",
            "is_read": bool(st and (st.is_read or st.is_archived)),
            "is_archived": bool(st and st.is_archived),
            "title": title,
            "summary": run.error_message or "执行过程中发生异常或超时，请排查后重试",
            "failure_code": run.failure_code,
            "run_state": run.state,
            "session_uid": sess.session_uid,
            "session_title": sess.title or "未命名会话",
            "run_uid": run.run_uid,
            "root_run_uid": run.root_run_uid,
            "agent_uid": run.agent_uid,
            "agent_name": run.agent_name,
            "team_uid": sess.team_uid,
            "team_name": team_obj.name if team_obj else None,
            "trigger_type": run.trigger_type,
            "scheduled_task_uid": task_uid,
            "workshop_project_uid": workshop_project_uid,
            "task_name": task_obj.name if task_obj else None,
            "can_retry_task": bool(task_obj is not None),
            "artifacts": [],
            "created_at": _fmt_dt(ts),
            "_sort_ts": ts.timestamp(),
            "_pin_priority": 1,
        }

    items: list[dict[str, Any]] = []
    if safe_tab in {"all", "pending_action"}:
        for intr, run, sess in pending_rows:
            items.append(_serialize_interrupt_item(intr, run, sess, is_resolved_archive=False))

    if safe_tab in {"all", "automation_delivery"}:
        for run, sess in delivery_rows:
            item = _serialize_delivery_item(run, sess)
            if item["is_archived"]:
                continue
            if unread_only and item["is_read"]:
                continue
            items.append(item)

    if safe_tab in {"all", "run_alert"}:
        for run, sess in alert_rows:
            item = _serialize_alert_item(run, sess)
            if item["is_archived"]:
                continue
            if unread_only and item["is_read"]:
                continue
            items.append(item)

    if safe_tab == "archived":
        for intr, run, sess in resolved_rows:
            items.append(_serialize_interrupt_item(intr, run, sess, is_resolved_archive=True))
        for run, sess in delivery_rows:
            item = _serialize_delivery_item(run, sess)
            if item["is_archived"]:
                items.append(item)
        for run, sess in alert_rows:
            item = _serialize_alert_item(run, sess)
            if item["is_archived"]:
                items.append(item)

    if keyword:
        filtered: list[dict[str, Any]] = []
        for it in items:
            haystack = " ".join(
                str(x or "")
                for x in (
                    it.get("title"),
                    it.get("summary"),
                    it.get("session_title"),
                    it.get("agent_name"),
                    it.get("team_name"),
                    it.get("task_name"),
                    it.get("failure_code"),
                )
            ).lower()
            if keyword in haystack:
                filtered.append(it)
        items = filtered

    # 待批拍板永远置顶，其余按最新时间降序
    items.sort(key=lambda x: (x["_pin_priority"], -x["_sort_ts"]))

    total = len(items)
    offset = (safe_page - 1) * safe_size
    page_items = items[offset : offset + safe_size]
    for it in page_items:
        it.pop("_sort_ts", None)
        it.pop("_pin_priority", None)

    result = build_page_result(page_items, total=total, page=safe_page, page_size=safe_size)
    result["summary"] = summary
    return result


async def resolve_inbox_interrupt(
    db: AsyncSession,
    *,
    user_id: int,
    actor: Admin,
    interrupt_uid: str,
    payload: dict[str, Any],
    status: str = "resolved",
) -> dict[str, Any]:
    """在收件箱中原地批复挂起中断，并复用标准运行引擎在后台异步唤醒继续执行。"""
    clean_uid = (interrupt_uid or "").strip()
    row = (
        await db.execute(
            select(RunInterrupt, AgentSession)
            .join(AgentSession, RunInterrupt.session_uid == AgentSession.session_uid)
            .where(
                RunInterrupt.interrupt_uid == clean_uid,
                RunInterrupt.is_deleted == 0,
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).first()
    if not row:
        raise CustomException(status_code=404, detail="待处理中断不存在或无权访问", custom_code=10002)

    int_row, session_row = row[0], row[1]
    if int_row.state != InterruptState.PENDING:
        raise CustomException(status_code=409, detail="该中断已被处理，请刷新收件箱列表", custom_code=409)

    resume_entries = [
        {
            "interruptId": int_row.interrupt_uid,
            "toolCallId": int_row.tool_call_id,
            "payload": payload or {},
            "status": status,
        }
    ]
    run_row, _start_seq = await run_service.submit_or_resume_run(
        db,
        user_id=user_id,
        session_uid=session_row.session_uid,
        user_message=None,
        requested_run_uid=int_row.root_run_uid,
        resume_entries=resume_entries,
        actor=actor,
    )
    summary = await get_inbox_summary(db, user_id)
    return {
        "interrupt_uid": int_row.interrupt_uid,
        "session_uid": session_row.session_uid,
        "root_run_uid": run_row.root_run_uid,
        "run_state": run_row.state,
        "resumed_in_background": run_row.state == RunState.RUNNING,
        "summary": summary,
    }


async def _upsert_item_states(
    db: AsyncSession,
    *,
    user_id: int,
    entries: list[tuple[str, str]],
    is_read: bool | None,
    is_archived: bool | None,
) -> int:
    if not entries:
        return 0
    now = shanghai_now(naive=True)
    keys = [k for k, _cat in entries]
    existing_rows = (
        await db.execute(
            select(InboxItemState).where(
                InboxItemState.user_id == user_id,
                InboxItemState.item_key.in_(keys),
                InboxItemState.is_deleted == 0,
            )
        )
    ).scalars().all()
    existing_map = {r.item_key: r for r in existing_rows}

    updated = 0
    for item_key, category in entries:
        row = existing_map.get(item_key)
        if row is None:
            eff_archived = bool(is_archived) if is_archived is not None else False
            eff_read = True if eff_archived else (bool(is_read) if is_read is not None else False)
            row = InboxItemState(
                user_id=user_id,
                item_key=item_key,
                category=category,
                is_read=eff_read,
                is_archived=eff_archived,
                read_at=now if eff_read else None,
                archived_at=now if eff_archived else None,
            )
            db.add(row)
            existing_map[item_key] = row
            updated += 1
        else:
            changed = False
            if is_archived is not None and row.is_archived != is_archived:
                row.is_archived = is_archived
                row.archived_at = now if is_archived else None
                changed = True
                if is_archived and not row.is_read:
                    row.is_read = True
                    row.read_at = now
            if is_read is not None and row.is_read != is_read:
                row.is_read = is_read
                row.read_at = now if is_read else None
                changed = True
            if changed:
                updated += 1
    await db.commit()
    return updated


async def update_inbox_items_state(
    db: AsyncSession,
    *,
    user_id: int,
    item_keys: list[str],
    is_read: bool | None = None,
    is_archived: bool | None = None,
) -> dict[str, Any]:
    """校验归属权限后批量更新早报与告警事项的已读/归档状态。"""
    if is_read is None and is_archived is None:
        raise CustomException(status_code=400, detail="请至少指定 is_read 或 is_archived 状态", custom_code=10001)

    parsed: dict[str, tuple[str, str]] = {}
    run_uids: set[str] = set()
    for raw_key in item_keys:
        clean = (raw_key or "").strip()
        m = _ITEM_KEY_RE.match(clean)
        if not m:
            raise CustomException(status_code=400, detail=f"非法或不支持状态切换的收件箱事项键：{clean}", custom_code=10005)
        prefix, run_uid = m.group(1), m.group(2)
        category = "automation_delivery" if prefix == "delivery" else "run_alert"
        parsed[clean] = (run_uid, category)
        run_uids.add(run_uid)

    # 校验所有目标 run_uid 均归属当前用户的未删除会话，防止跨用户写入状态
    owned_run_uids = set(
        (
            await db.execute(
                select(AgentRun.run_uid)
                .join(AgentSession, AgentRun.session_uid == AgentSession.session_uid)
                .where(
                    AgentRun.run_uid.in_(list(run_uids)),
                    AgentRun.is_deleted == 0,
                    AgentSession.user_id == user_id,
                    AgentSession.is_deleted == 0,
                )
            )
        )
        .scalars()
        .all()
    )
    missing = [k for k, (ruid, _cat) in parsed.items() if ruid not in owned_run_uids]
    if missing:
        raise CustomException(status_code=404, detail="目标收件箱事项不存在或无权操作", custom_code=10002)

    entries = [(k, cat) for k, (_ruid, cat) in parsed.items()]
    updated_count = await _upsert_item_states(
        db,
        user_id=user_id,
        entries=entries,
        is_read=is_read,
        is_archived=is_archived,
    )
    summary = await get_inbox_summary(db, user_id)
    return {"updated_count": updated_count, "summary": summary}


async def mark_all_inbox_read(
    db: AsyncSession,
    *,
    user_id: int,
    category: str = "all",
    archive: bool = False,
) -> dict[str, Any]:
    """一键将当前未读的早报和/或告警事项标记为已读（可选同步归档）。"""
    now = shanghai_now(naive=True)
    state_map = await _load_state_map(db, user_id)
    entries: list[tuple[str, str]] = []

    if category in {"all", "automation_delivery"}:
        delivery_rows = await _query_delivery_run_rows(db, user_id, cutoff=now - timedelta(days=_DELIVERY_WINDOW_DAYS), limit=300)
        for run, _sess in delivery_rows:
            k = f"delivery:{run.run_uid}"
            st = state_map.get(k)
            if st and st.is_archived:
                continue
            if not (st and st.is_read) or archive:
                entries.append((k, "automation_delivery"))

    if category in {"all", "run_alert"}:
        alert_rows = await _query_alert_run_rows(db, user_id, cutoff=now - timedelta(days=_ALERT_WINDOW_DAYS), limit=300)
        for run, _sess in alert_rows:
            k = f"alert:{run.run_uid}"
            st = state_map.get(k)
            if st and st.is_archived:
                continue
            if not (st and st.is_read) or archive:
                entries.append((k, "run_alert"))

    updated_count = await _upsert_item_states(
        db,
        user_id=user_id,
        entries=entries,
        is_read=True,
        is_archived=True if archive else None,
    )
    summary = await get_inbox_summary(db, user_id)
    return {"updated_count": updated_count, "summary": summary}
