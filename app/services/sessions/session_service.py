# @Time    : 2026-12-10 16:15:00
# @Author  : yangyuexiong
# @File    : session_service.py

from typing import Any

import shortuuid
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import InterruptState, MessageRole, MessageVisibility, SessionState
from app.core.telemetry import export_feedback_score_if_enabled
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.base import shanghai_now
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.runs.run_interrupt import RunInterrupt
from app.models.runs.run_plan_task import RunPlanTask
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage
from app.runtime.recovery.context_compactor import clear_session_compaction, compact_session_context
from app.schemas.sessions.session import MessageFeedbackIn, SessionCreateIn, SessionUpdateIn
from app.services.agents.agent_service import assert_can_use_agent, build_agent_config_snapshot


def _serialize_session(item: AgentSession, agent_map: dict[str, AgentProfile] | None = None) -> dict:
    """序列化会话摘要并附带归属 Agent 名称与标识。"""
    owner_agent = (agent_map or {}).get(item.default_agent_uid)
    return {
        "session_uid": item.session_uid,
        "default_agent_uid": item.default_agent_uid,
        "default_agent_name": owner_agent.name if owner_agent else item.default_agent_uid,
        "default_agent_code": owner_agent.code if owner_agent else None,
        "default_agent_is_default": bool(owner_agent.is_default) if owner_agent else False,
        "title": item.title,
        "state": item.state,
        "active_run_uid": item.active_run_uid,
        "last_run_uid": item.last_run_uid,
        "last_message_seq": item.last_message_seq,
        "context_summary": item.context_summary,
        "metadata_json": item.metadata_json or {},
        "create_time": item.create_time.strftime("%Y-%m-%d %H:%M:%S") if item.create_time else None,
        "update_time": item.update_time.strftime("%Y-%m-%d %H:%M:%S") if item.update_time else None,
    }


async def _load_agent_map(db: AsyncSession, agent_uids: set[str]) -> dict[str, AgentProfile]:
    """批量加载会话归属 Agent 摘要，避免列表 N+1 查询。"""
    if not agent_uids:
        return {}
    rows = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid.in_(agent_uids)))).scalars().all()
    return {r.agent_uid: r for r in rows}


async def _load_actor_by_id(db: AsyncSession, user_id: int) -> Admin | None:
    """按用户主键加载操作者实体，供内部调用自动补全权限上下文。"""
    return (await db.execute(select(Admin).where(Admin.id == user_id, Admin.is_deleted == 0))).scalars().first()


async def _resolve_default_agent_uid(db: AsyncSession, explicit_uid: str | None, *, actor: Admin | None = None) -> str:
    """解析目标或系统默认主 Agent UID，并校验非管理员无权绑定他人私有 Agent。"""
    if explicit_uid:
        row = (
            await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == explicit_uid, AgentProfile.is_deleted == 0))
        ).scalars().first()
        if row:
            assert_can_use_agent(row, actor)
            return row.agent_uid
    default_row = (
        await db.execute(
            select(AgentProfile)
            .where(AgentProfile.is_deleted == 0, AgentProfile.is_enabled.is_(True))
            .order_by(AgentProfile.is_default.desc(), AgentProfile.id.asc())
        )
    ).scalars().first()
    if not default_row:
        raise CustomException(status_code=400, detail="系统中尚未配置可用 Agent", custom_code=10005)
    return default_row.agent_uid


def _serialize_session_message(m: SessionMessage, run_usage_map: dict[str, dict]) -> dict[str, Any]:
    """序列化单条公开会话消息，自动回填对应 Run 的 Token 用量。"""
    return {
        "message_uid": m.message_uid,
        "run_uid": m.run_uid,
        "root_run_uid": m.root_run_uid,
        "seq": m.seq,
        "role": m.role,
        "state": m.state,
        "content_text": m.content_text,
        "reasoning_text": m.reasoning_text,
        "parts_json": m.parts_json or [],
        "repair_action": m.repair_action,
        "token_usage": (m.token_usage_json or None)
        or (run_usage_map.get(m.run_uid) if m.role == "assistant" and m.run_uid else None),
        "feedback": m.feedback_json or None,
        "create_time": m.create_time.strftime("%Y-%m-%d %H:%M:%S") if m.create_time else None,
    }


async def list_sessions(
    db: AsyncSession,
    user_id: int,
    *,
    agent_uid: str | None = None,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """分页查询当前用户的会话列表，支持按归属 Agent 筛选与标题关键词搜索。"""
    stmt = select(AgentSession).where(AgentSession.user_id == user_id, AgentSession.is_deleted == 0)
    if agent_uid:
        stmt = stmt.where(AgentSession.default_agent_uid == agent_uid)
    keyword = (q or "").strip()
    if keyword:
        stmt = stmt.where(AgentSession.title.ilike(f"%{keyword}%"))
    stmt = stmt.order_by(AgentSession.update_time.desc(), AgentSession.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    agent_map = await _load_agent_map(db, {r.default_agent_uid for r in rows})
    return build_page_result(
        [_serialize_session(r, agent_map) for r in rows],
        total=total,
        page=safe_page,
        page_size=safe_size,
    )


async def create_session(
    db: AsyncSession,
    user_id: int,
    payload: SessionCreateIn,
    *,
    actor: Admin | None = None,
) -> dict:
    """创建新对话会话。"""
    effective_actor = actor if actor is not None else await _load_actor_by_id(db, user_id)
    agent_uid = await _resolve_default_agent_uid(db, payload.default_agent_uid, actor=effective_actor)
    item = AgentSession(
        session_uid=f"sess_{shortuuid.uuid()[:16]}",
        user_id=user_id,
        default_agent_uid=agent_uid,
        title=(payload.title or "新对话").strip(),
        state=SessionState.ACTIVE,
        last_message_seq=0,
        metadata_json={},
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    agent_map = await _load_agent_map(db, {item.default_agent_uid})
    return _serialize_session(item, agent_map)


async def update_session(
    db: AsyncSession,
    user_id: int,
    session_uid: str,
    payload: SessionUpdateIn,
    *,
    actor: Admin | None = None,
) -> dict:
    """更新会话标题、状态或默认 Agent。"""
    item = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == session_uid,
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="会话不存在", custom_code=10002)

    data = payload.model_dump(exclude_unset=True)
    if "default_agent_uid" in data and data["default_agent_uid"]:
        target_agent = (
            await db.execute(
                select(AgentProfile).where(
                    AgentProfile.agent_uid == data["default_agent_uid"],
                    AgentProfile.is_deleted == 0,
                )
            )
        ).scalars().first()
        if not target_agent:
            raise CustomException(status_code=404, detail="目标 Agent 不存在", custom_code=10002)
        effective_actor = actor if actor is not None else await _load_actor_by_id(db, user_id)
        assert_can_use_agent(target_agent, effective_actor)

    for key, value in data.items():
        setattr(item, key, value.value if hasattr(value, "value") else value)

    await db.commit()
    await db.refresh(item)
    agent_map = await _load_agent_map(db, {item.default_agent_uid})
    return _serialize_session(item, agent_map)


async def delete_session(db: AsyncSession, user_id: int, session_uid: str) -> None:
    """逻辑删除指定会话。"""
    item = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == session_uid,
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="会话不存在", custom_code=10002)
    item.is_deleted = 1
    await db.commit()


async def get_session_detail(db: AsyncSession, user_id: int, session_uid: str, *, message_limit: int = 50) -> dict:
    """查询会话快照（默认返回最近 message_limit 条公开消息 + 游标元数据、任务拆解、产物与待处理中断）。"""
    item = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == session_uid,
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="会话不存在", custom_code=10002)

    safe_limit = max(1, min(int(message_limit), 200))
    msg_filter = (
        SessionMessage.session_uid == session_uid,
        SessionMessage.visibility == MessageVisibility.PUBLIC,
        SessionMessage.is_deleted == 0,
    )
    total_messages = int((await db.execute(select(func.count(SessionMessage.id)).where(*msg_filter))).scalar() or 0)
    fetched_msgs = (
        await db.execute(
            select(SessionMessage)
            .where(*msg_filter)
            .order_by(SessionMessage.seq.desc())
            .limit(safe_limit + 1)
        )
    ).scalars().all()
    has_more_messages = len(fetched_msgs) > safe_limit
    msgs = list(reversed(fetched_msgs[:safe_limit]))
    earliest_message_seq = msgs[0].seq if msgs else None

    artifacts = (
        await db.execute(
            select(RunArtifact)
            .where(RunArtifact.session_uid == session_uid, RunArtifact.is_deleted == 0)
            .order_by(RunArtifact.id.asc())
        )
    ).scalars().all()

    interrupts = (
        await db.execute(
            select(RunInterrupt)
            .where(
                RunInterrupt.session_uid == session_uid,
                RunInterrupt.state == InterruptState.PENDING,
                RunInterrupt.is_deleted == 0,
            )
            .order_by(RunInterrupt.id.asc())
        )
    ).scalars().all()

    tool_rows = (
        await db.execute(
            select(RunToolInvocation)
            .where(RunToolInvocation.session_uid == session_uid, RunToolInvocation.is_deleted == 0)
            .order_by(RunToolInvocation.id.asc())
        )
    ).scalars().all()
    tools_by_run: dict[str, list[dict]] = {}
    for t in tool_rows:
        tools_by_run.setdefault(t.run_uid, []).append(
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
        )

    plans_by_run: dict[str, dict] = {}
    target_root_uid = item.active_run_uid or item.last_run_uid
    if target_root_uid:
        run_rows = (await db.execute(select(AgentRun).where(AgentRun.root_run_uid == target_root_uid))).scalars().all()
        name_map = {r.run_uid: r.agent_name for r in run_rows}
        plan_rows = (
            await db.execute(
                select(RunPlanTask)
                .where(RunPlanTask.root_run_uid == target_root_uid, RunPlanTask.is_deleted == 0)
                .order_by(RunPlanTask.sort_order.asc(), RunPlanTask.id.asc())
            )
        ).scalars().all()
        for row in plan_rows:
            bucket = plans_by_run.setdefault(
                row.run_uid,
                {
                    "run_uid": row.run_uid,
                    "agent_name": name_map.get(row.run_uid, "Agent"),
                    "tasks": [],
                },
            )
            bucket["tasks"].append(
                {
                    "task_uid": row.task_uid,
                    "run_uid": row.run_uid,
                    "title": row.title,
                    "state": row.state,
                    "progress_percent": row.progress_percent,
                    "result_summary": row.result_summary,
                }
            )

    root_runs = (
        await db.execute(
            select(AgentRun)
            .where(
                AgentRun.session_uid == session_uid,
                AgentRun.run_kind == "root",
                AgentRun.is_deleted == 0,
            )
            .order_by(AgentRun.id.asc())
        )
    ).scalars().all()
    run_usage_map: dict[str, dict] = {}
    total_duration_ms = 0
    total_input_tokens = 0
    total_output_tokens = 0
    total_tokens = 0
    for r in root_runs:
        u = r.usage_json or {}
        if u:
            run_usage_map[r.run_uid] = u
        dur = int(u.get("duration_ms") or 0)
        if dur <= 0 and r.started_at and r.finished_at:
            dur = max(0, int((r.finished_at - r.started_at).total_seconds() * 1000))
        total_duration_ms += dur
        in_tok = int(u.get("input_tokens") or 0)
        out_tok = int(u.get("output_tokens") or 0)
        tot_tok = int(u.get("total_tokens") or (in_tok + out_tok))
        total_input_tokens += in_tok
        total_output_tokens += out_tok
        total_tokens += tot_tok

    agent_map = await _load_agent_map(db, {item.default_agent_uid})
    data = _serialize_session(item, agent_map)
    data["metrics"] = {
        "turn_count": len(root_runs),
        "total_duration_ms": total_duration_ms,
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_tokens": total_tokens,
    }
    data["messages"] = [_serialize_session_message(m, run_usage_map) for m in msgs]
    data["has_more_messages"] = has_more_messages
    data["earliest_message_seq"] = earliest_message_seq
    data["total_messages"] = total_messages
    data["artifacts"] = [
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
    ]
    data["pending_interrupts"] = [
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
        for i in interrupts
    ]
    data["plans"] = plans_by_run
    data["tool_invocations"] = tools_by_run
    data["context_summary"] = item.context_summary
    data["compaction"] = (item.metadata_json or {}).get("compaction")
    return data


async def list_session_messages(
    db: AsyncSession,
    user_id: int,
    session_uid: str,
    *,
    before_seq: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """按 seq 游标分页向上加载更早公开会话消息，返回按 seq 升序排列的列表与下一页游标。"""
    item = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == session_uid,
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="会话不存在", custom_code=10002)

    safe_limit = max(1, min(int(limit), 200))
    stmt = select(SessionMessage).where(
        SessionMessage.session_uid == session_uid,
        SessionMessage.visibility == MessageVisibility.PUBLIC,
        SessionMessage.is_deleted == 0,
    )
    if before_seq is not None:
        stmt = stmt.where(SessionMessage.seq < before_seq)
    fetched = (await db.execute(stmt.order_by(SessionMessage.seq.desc()).limit(safe_limit + 1))).scalars().all()
    has_more = len(fetched) > safe_limit
    page_rows = list(reversed(fetched[:safe_limit]))

    run_uids = {m.run_uid for m in page_rows if m.role == "assistant" and m.run_uid and not m.token_usage_json}
    run_usage_map: dict[str, dict] = {}
    if run_uids:
        run_rows = (
            await db.execute(select(AgentRun).where(AgentRun.run_uid.in_(run_uids), AgentRun.is_deleted == 0))
        ).scalars().all()
        for r in run_rows:
            if r.usage_json:
                run_usage_map[r.run_uid] = r.usage_json

    return {
        "items": [_serialize_session_message(m, run_usage_map) for m in page_rows],
        "has_more": has_more,
        "next_before_seq": page_rows[0].seq if (has_more and page_rows) else None,
    }


async def update_message_feedback(
    db: AsyncSession,
    user_id: int,
    session_uid: str,
    message_uid: str,
    payload: MessageFeedbackIn,
) -> dict:
    """保存或清除用户对指定助手回复的点赞/点踩反馈。"""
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

    msg = (
        await db.execute(
            select(SessionMessage).where(
                SessionMessage.session_uid == session_uid,
                SessionMessage.message_uid == message_uid,
                SessionMessage.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not msg:
        raise CustomException(status_code=404, detail="消息不存在", custom_code=10002)

    if msg.role != MessageRole.ASSISTANT:
        raise CustomException(status_code=400, detail="仅支持对助手回复提交反馈", custom_code=10005)

    if payload.rating == "none":
        msg.feedback_json = None
    else:
        clean_tags = [str(t).strip()[:32] for t in (payload.tags or []) if str(t).strip()][:6]
        clean_reason = (payload.reason or "").strip()[:500] or None
        msg.feedback_json = {
            "rating": payload.rating,
            "tags": clean_tags,
            "reason": clean_reason,
            "updated_at": shanghai_now(naive=True).strftime("%Y-%m-%d %H:%M:%S"),
        }

    await db.commit()
    if payload.rating in {"like", "dislike"}:
        await export_feedback_score_if_enabled(
            run_uid=msg.root_run_uid or msg.run_uid,
            message_uid=msg.message_uid,
            rating=payload.rating,
            tags=list((msg.feedback_json or {}).get("tags") or []),
            reason=(msg.feedback_json or {}).get("reason"),
        )
    return {
        "message_uid": msg.message_uid,
        "feedback": msg.feedback_json,
    }


async def compact_session(
    db: AsyncSession,
    user_id: int,
    session_uid: str,
    *,
    keep_recent_turns: int = 2,
) -> dict:
    """校验归属权并手动触发长会话上下文压缩。"""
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

    snapshot: dict | None = None
    try:
        effective_actor = await _load_actor_by_id(db, user_id)
        snapshot = await build_agent_config_snapshot(db, session_row.default_agent_uid, actor=effective_actor)
    except Exception:
        snapshot = None

    return await compact_session_context(
        db,
        session_uid=session_uid,
        snapshot=snapshot,
        keep_recent_turns=keep_recent_turns,
        force=True,
        exclude_latest_user=False,
    )


async def clear_compaction(db: AsyncSession, user_id: int, session_uid: str) -> None:
    """校验归属权并清除会话压缩摘要与锚点，恢复全文上下文。"""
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
    await clear_session_compaction(db, session_uid)
