# @Time    : 2026-12-10 16:15:00
# @Author  : yangyuexiong
# @File    : session_service.py

import asyncio
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import re
from typing import Any
import zipfile

import shortuuid
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import ArtifactKind, InterruptState, MessageRole, MessageState, MessageVisibility, SessionState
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
from app.models.teams.agent_team import AgentTeam
from app.runtime.engine.text_sanitizer import sanitize_llm_output_text
from app.runtime.harness.artifact_toolset import resolve_artifact_file_path
from app.runtime.recovery.context_compactor import clear_session_compaction, compact_session_context
from app.schemas.sessions.session import MessageFeedbackIn, SessionCreateIn, SessionForkIn, SessionUpdateIn
from app.services.agents.agent_service import assert_can_use_agent, build_agent_config_snapshot
from app.services.system.storage_gc_service import execute_storage_cleanup_plan, prepare_session_storage_cleanup
from app.services.teams.team_service import assert_can_use_team


def _serialize_session(
    item: AgentSession,
    agent_map: dict[str, AgentProfile] | None = None,
    team_map: dict[str, AgentTeam] | None = None,
    *,
    active_run_state_map: dict[str, str] | None = None,
    pending_interrupt_sessions: set[str] | None = None,
) -> dict:
    """序列化会话摘要并附带归属 Agent、绑定智能体团队与运行/待确认实时状态。"""
    owner_agent = (agent_map or {}).get(item.default_agent_uid)
    bound_team = (team_map or {}).get(item.team_uid) if item.team_uid else None
    active_run_state = (active_run_state_map or {}).get(item.active_run_uid) if item.active_run_uid else None
    has_pending_interrupt = bool(pending_interrupt_sessions and item.session_uid in pending_interrupt_sessions)
    return {
        "session_uid": item.session_uid,
        "default_agent_uid": item.default_agent_uid,
        "default_agent_name": owner_agent.name if owner_agent else item.default_agent_uid,
        "default_agent_code": owner_agent.code if owner_agent else None,
        "default_agent_is_default": bool(owner_agent.is_default) if owner_agent else False,
        "team_uid": item.team_uid if (item.team_uid and (bound_team is None or bound_team.is_deleted == 0)) else None,
        "team_name": bound_team.name if bound_team and bound_team.is_deleted == 0 else None,
        "team_collaboration_mode": bound_team.collaboration_mode if bound_team and bound_team.is_deleted == 0 else None,
        "team_member_count": len(bound_team.members_json or []) if bound_team and bound_team.is_deleted == 0 else 0,
        "title": item.title,
        "state": item.state,
        "active_run_uid": item.active_run_uid,
        "active_run_state": active_run_state,
        "has_pending_interrupt": has_pending_interrupt,
        "last_run_uid": item.last_run_uid,
        "last_message_seq": item.last_message_seq,
        "context_summary": item.context_summary,
        "metadata_json": item.metadata_json or {},
        "create_time": item.create_time.strftime("%Y-%m-%d %H:%M:%S") if item.create_time else None,
        "update_time": item.update_time.strftime("%Y-%m-%d %H:%M:%S") if item.update_time else None,
    }


async def _load_session_live_flags(
    db: AsyncSession,
    rows: list[AgentSession],
) -> tuple[dict[str, str], set[str]]:
    """批量加载会话活跃运行状态与是否存在待处理人工中断，避免列表 N+1 查询。"""
    if not rows:
        return {}, set()
    active_run_uids = {r.active_run_uid for r in rows if r.active_run_uid}
    session_uids = {r.session_uid for r in rows}
    active_run_state_map: dict[str, str] = {}
    if active_run_uids:
        run_rows = (
            await db.execute(
                select(AgentRun.run_uid, AgentRun.state).where(
                    AgentRun.run_uid.in_(active_run_uids),
                    AgentRun.is_deleted == 0,
                )
            )
        ).all()
        active_run_state_map = {str(uid): str(state) for uid, state in run_rows}

    pending_interrupt_sessions: set[str] = set()
    if session_uids:
        intr_rows = (
            await db.execute(
                select(RunInterrupt.session_uid)
                .where(
                    RunInterrupt.session_uid.in_(session_uids),
                    RunInterrupt.state == InterruptState.PENDING,
                    RunInterrupt.is_deleted == 0,
                )
                .distinct()
            )
        ).scalars().all()
        pending_interrupt_sessions = {str(uid) for uid in intr_rows}
    return active_run_state_map, pending_interrupt_sessions


async def _load_agent_map(db: AsyncSession, agent_uids: set[str]) -> dict[str, AgentProfile]:
    """批量加载会话归属 Agent 摘要，避免列表 N+1 查询。"""
    if not agent_uids:
        return {}
    rows = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid.in_(agent_uids)))).scalars().all()
    return {r.agent_uid: r for r in rows}


async def _load_team_map(db: AsyncSession, team_uids: set[str]) -> dict[str, AgentTeam]:
    """批量加载会话绑定的智能体团队摘要。"""
    clean = {u for u in team_uids if u}
    if not clean:
        return {}
    rows = (await db.execute(select(AgentTeam).where(AgentTeam.team_uid.in_(clean), AgentTeam.is_deleted == 0))).scalars().all()
    return {r.team_uid: r for r in rows}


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
    team_uid: str | None = None,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """分页查询当前用户的会话列表，支持按归属 Agent、绑定团队与标题关键词筛选。"""
    stmt = select(AgentSession).where(AgentSession.user_id == user_id, AgentSession.is_deleted == 0)
    if agent_uid:
        stmt = stmt.where(AgentSession.default_agent_uid == agent_uid)
    if team_uid:
        stmt = stmt.where(AgentSession.team_uid == team_uid)
    keyword = (q or "").strip()
    if keyword:
        stmt = stmt.where(AgentSession.title.ilike(f"%{keyword}%"))
    stmt = stmt.order_by(AgentSession.update_time.desc(), AgentSession.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    agent_map = await _load_agent_map(db, {r.default_agent_uid for r in rows})
    team_map = await _load_team_map(db, {r.team_uid for r in rows if r.team_uid})
    active_run_state_map, pending_interrupt_sessions = await _load_session_live_flags(db, rows)
    return build_page_result(
        [
            _serialize_session(
                r,
                agent_map,
                team_map,
                active_run_state_map=active_run_state_map,
                pending_interrupt_sessions=pending_interrupt_sessions,
            )
            for r in rows
        ],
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
    """创建新对话会话（支持绑定智能体团队）。"""
    effective_actor = actor if actor is not None else await _load_actor_by_id(db, user_id)
    resolved_team_uid: str | None = None
    explicit_agent_uid = payload.default_agent_uid
    if payload.team_uid and payload.team_uid.strip():
        team_row = (
            await db.execute(
                select(AgentTeam).where(
                    AgentTeam.team_uid == payload.team_uid.strip(),
                    AgentTeam.is_deleted == 0,
                    AgentTeam.is_enabled.is_(True),
                )
            )
        ).scalars().first()
        if not team_row:
            raise CustomException(status_code=404, detail="目标智能体团队不存在或已停用", custom_code=10002)
        assert_can_use_team(team_row, effective_actor)
        resolved_team_uid = team_row.team_uid
        if not explicit_agent_uid:
            explicit_agent_uid = team_row.coordinator_agent_uid

    agent_uid = await _resolve_default_agent_uid(db, explicit_agent_uid, actor=effective_actor)
    item = AgentSession(
        session_uid=f"sess_{shortuuid.uuid()[:16]}",
        user_id=user_id,
        default_agent_uid=agent_uid,
        team_uid=resolved_team_uid,
        title=(payload.title or "新对话").strip(),
        state=SessionState.ACTIVE,
        last_message_seq=0,
        metadata_json={},
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    agent_map = await _load_agent_map(db, {item.default_agent_uid})
    team_map = await _load_team_map(db, {item.team_uid} if item.team_uid else set())
    return _serialize_session(item, agent_map, team_map)


async def update_session(
    db: AsyncSession,
    user_id: int,
    session_uid: str,
    payload: SessionUpdateIn,
    *,
    actor: Admin | None = None,
) -> dict:
    """更新会话标题、状态、默认 Agent 或绑定的智能体团队。"""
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
    effective_actor = actor if actor is not None else await _load_actor_by_id(db, user_id)

    if "team_uid" in data:
        raw_team_uid = data["team_uid"]
        if raw_team_uid and str(raw_team_uid).strip():
            team_row = (
                await db.execute(
                    select(AgentTeam).where(
                        AgentTeam.team_uid == str(raw_team_uid).strip(),
                        AgentTeam.is_deleted == 0,
                        AgentTeam.is_enabled.is_(True),
                    )
                )
            ).scalars().first()
            if not team_row:
                raise CustomException(status_code=404, detail="目标智能体团队不存在或已停用", custom_code=10002)
            assert_can_use_team(team_row, effective_actor)
            data["team_uid"] = team_row.team_uid
            if "default_agent_uid" not in data:
                data["default_agent_uid"] = team_row.coordinator_agent_uid
        else:
            data["team_uid"] = None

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
        assert_can_use_agent(target_agent, effective_actor)

    for key, value in data.items():
        setattr(item, key, value.value if hasattr(value, "value") else value)

    await db.commit()
    await db.refresh(item)
    agent_map = await _load_agent_map(db, {item.default_agent_uid})
    team_map = await _load_team_map(db, {item.team_uid} if item.team_uid else set())
    return _serialize_session(item, agent_map, team_map)


async def delete_session(db: AsyncSession, user_id: int, session_uid: str) -> None:
    """逻辑删除指定会话，并级联回收其附件、产物、分享链接与持久化沙箱工作区。"""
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
    gc_plan = await prepare_session_storage_cleanup(db, user_id=user_id, session_uid=session_uid)
    await db.commit()
    await asyncio.to_thread(execute_storage_cleanup_plan, gc_plan)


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
    team_map = await _load_team_map(db, {item.team_uid} if item.team_uid else set())
    active_run_state_map: dict[str, str] = {}
    if item.active_run_uid:
        active_run = next((r for r in root_runs if r.run_uid == item.active_run_uid), None)
        if active_run:
            active_run_state_map[item.active_run_uid] = str(active_run.state)
        else:
            active_state = (
                await db.execute(
                    select(AgentRun.state).where(AgentRun.run_uid == item.active_run_uid, AgentRun.is_deleted == 0)
                )
            ).scalar()
            if active_state:
                active_run_state_map[item.active_run_uid] = str(active_state)
    pending_interrupt_sessions = {item.session_uid} if interrupts else set()
    data = _serialize_session(
        item,
        agent_map,
        team_map,
        active_run_state_map=active_run_state_map,
        pending_interrupt_sessions=pending_interrupt_sessions,
    )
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
            "root_run_uid": a.root_run_uid,
            "message_uid": a.message_uid,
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


def _is_cancelled_supplement(parts_json: list[dict[str, Any]] | None) -> bool:
    """判断消息是否为已撤回/取消的运行中补充上下文。"""
    for p in parts_json or []:
        if isinstance(p, dict) and p.get("type") == "context_supplement" and p.get("status") == "cancelled":
            return True
    return False


def _build_fork_title(source_title: str | None, explicit_title: str | None) -> str:
    """生成清晰且不重复叠加后缀的分支会话标题。"""
    if explicit_title and explicit_title.strip():
        return explicit_title.strip()[:255]
    base = (source_title or "新对话").strip()
    if base.endswith(" · 分支"):
        base = base[: -len(" · 分支")].strip()
    base = base[:42] or "新对话"
    return f"{base} · 分支"


async def fork_session(
    db: AsyncSession,
    user_id: int,
    session_uid: str,
    payload: SessionForkIn,
    *,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """从指定消息节点无损分叉新建分支会话（不修改原会话，支持截断至锚点前以配合编辑重发）。"""
    source = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == session_uid,
                AgentSession.user_id == user_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not source:
        raise CustomException(status_code=404, detail="会话不存在", custom_code=10002)

    target_msg: SessionMessage | None = None
    target_attachment_uids: list[str] = []
    if payload.up_to_message_uid:
        target_msg = (
            await db.execute(
                select(SessionMessage).where(
                    SessionMessage.session_uid == session_uid,
                    SessionMessage.message_uid == payload.up_to_message_uid,
                    SessionMessage.visibility == MessageVisibility.PUBLIC,
                    SessionMessage.is_deleted == 0,
                )
            )
        ).scalars().first()
        if not target_msg:
            raise CustomException(status_code=404, detail="分叉锚点消息不存在", custom_code=10002)
        cutoff_seq = target_msg.seq if payload.include_target else (target_msg.seq - 1)
        if not payload.include_target:
            for part in target_msg.parts_json or []:
                if isinstance(part, dict) and part.get("type") == "attachment" and part.get("attachment_uid"):
                    uid = str(part["attachment_uid"]).strip()
                    if uid and uid not in target_attachment_uids:
                        target_attachment_uids.append(uid)
    else:
        max_seq = (
            await db.execute(
                select(func.max(SessionMessage.seq)).where(
                    SessionMessage.session_uid == session_uid,
                    SessionMessage.visibility == MessageVisibility.PUBLIC,
                    SessionMessage.is_deleted == 0,
                )
            )
        ).scalar()
        cutoff_seq = int(max_seq or 0)

    source_msgs: list[SessionMessage] = []
    if cutoff_seq > 0:
        raw_msgs = (
            await db.execute(
                select(SessionMessage)
                .where(
                    SessionMessage.session_uid == session_uid,
                    SessionMessage.visibility == MessageVisibility.PUBLIC,
                    SessionMessage.is_deleted == 0,
                    SessionMessage.seq <= cutoff_seq,
                )
                .order_by(SessionMessage.seq.asc(), SessionMessage.id.asc())
            )
        ).scalars().all()
        source_msgs = [m for m in raw_msgs if not _is_cancelled_supplement(m.parts_json)]

    effective_actor = actor if actor is not None else await _load_actor_by_id(db, user_id)
    agent_uid = await _resolve_default_agent_uid(db, source.default_agent_uid, actor=effective_actor)

    new_session_uid = f"sess_{shortuuid.uuid()[:16]}"
    now_str = shanghai_now(naive=True).strftime("%Y-%m-%d %H:%M:%S")

    # 收集被复制历史中引用的文档类附件 UID（叠加源会话已有继承列表），供分支内文档检索工具复用
    inherited_file_uids: list[str] = []
    source_meta = source.metadata_json or {}
    for prev_uid in source_meta.get("forked_attachment_uids") or []:
        u = str(prev_uid).strip()
        if u and u not in inherited_file_uids:
            inherited_file_uids.append(u)
    for m in source_msgs:
        for p in m.parts_json or []:
            if isinstance(p, dict) and p.get("type") == "attachment" and p.get("kind") == "file" and p.get("attachment_uid"):
                u = str(p["attachment_uid"]).strip()
                if u and u not in inherited_file_uids:
                    inherited_file_uids.append(u)

    old_to_new_seq: dict[int, int] = {}
    new_msg_rows: list[SessionMessage] = []
    for idx, src_msg in enumerate(source_msgs, start=1):
        old_to_new_seq[src_msg.seq] = idx
        new_msg_rows.append(
            SessionMessage(
                message_uid=f"msg_{shortuuid.uuid()[:16]}",
                session_uid=new_session_uid,
                root_run_uid=None,
                run_uid=None,
                parent_message_uid=None,
                seq=idx,
                role=src_msg.role,
                state=MessageState.COMPLETED,
                visibility=MessageVisibility.PUBLIC,
                content_text=src_msg.content_text,
                reasoning_text=src_msg.reasoning_text,
                parts_json=deepcopy(src_msg.parts_json) if src_msg.parts_json else None,
                token_usage_json=deepcopy(src_msg.token_usage_json) if src_msg.token_usage_json else None,
                feedback_json=None,
                repair_action=None,
            )
        )

    new_meta: dict[str, Any] = {
        "forked_from": {
            "session_uid": source.session_uid,
            "session_title": source.title or "原对话",
            "message_uid": target_msg.message_uid if target_msg else None,
            "include_target": bool(payload.include_target),
            "forked_at": now_str,
        }
    }
    if inherited_file_uids:
        new_meta["forked_attachment_uids"] = inherited_file_uids[:50]

    new_context_summary: str | None = None
    src_compaction = source_meta.get("compaction")
    if (
        source.context_summary
        and isinstance(src_compaction, dict)
        and int(src_compaction.get("compacted_up_to_seq") or 0) > 0
        and int(src_compaction.get("compacted_up_to_seq") or 0) <= cutoff_seq
    ):
        old_anchor = int(src_compaction["compacted_up_to_seq"])
        mapped_anchor = old_to_new_seq.get(old_anchor)
        if mapped_anchor is None:
            lower_seqs = [old_to_new_seq[s] for s in old_to_new_seq if s <= old_anchor]
            mapped_anchor = max(lower_seqs) if lower_seqs else None
        if mapped_anchor:
            new_context_summary = source.context_summary
            new_meta["compaction"] = {**deepcopy(src_compaction), "compacted_up_to_seq": mapped_anchor}

    new_session = AgentSession(
        session_uid=new_session_uid,
        user_id=user_id,
        default_agent_uid=agent_uid,
        team_uid=source.team_uid,
        title=_build_fork_title(source.title, payload.title),
        state=SessionState.ACTIVE,
        last_message_seq=len(new_msg_rows),
        context_summary=new_context_summary,
        metadata_json=new_meta,
    )
    db.add(new_session)
    for row in new_msg_rows:
        db.add(row)
    await db.commit()
    await db.refresh(new_session)

    agent_map = await _load_agent_map(db, {new_session.default_agent_uid})
    team_map = await _load_team_map(db, {new_session.team_uid} if new_session.team_uid else set())
    result = _serialize_session(new_session, agent_map, team_map)
    result["copied_message_count"] = len(new_msg_rows)
    result["target_attachment_uids"] = target_attachment_uids
    return result


async def export_session_markdown(
    db: AsyncSession,
    user_id: int,
    session_uid: str,
    *,
    include_reasoning: bool = True,
    include_tools: bool = False,
) -> tuple[str, str]:
    """将整段会话（全部公开消息、可选思考过程/工具摘要与关联产物）导出为结构化 Markdown。"""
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

    all_msgs = (
        await db.execute(
            select(SessionMessage)
            .where(
                SessionMessage.session_uid == session_uid,
                SessionMessage.visibility == MessageVisibility.PUBLIC,
                SessionMessage.is_deleted == 0,
            )
            .order_by(SessionMessage.seq.asc(), SessionMessage.id.asc())
        )
    ).scalars().all()
    visible_msgs = [m for m in all_msgs if not _is_cancelled_supplement(m.parts_json)]

    agent_map = await _load_agent_map(db, {session_row.default_agent_uid})
    owner_agent = agent_map.get(session_row.default_agent_uid)
    agent_name = owner_agent.name if owner_agent else session_row.default_agent_uid

    root_runs = (
        await db.execute(
            select(AgentRun)
            .where(AgentRun.session_uid == session_uid, AgentRun.run_kind == "root", AgentRun.is_deleted == 0)
            .order_by(AgentRun.id.asc())
        )
    ).scalars().all()
    run_usage_map = {r.run_uid: (r.usage_json or {}) for r in root_runs if r.usage_json}
    total_tokens = sum(int((r.usage_json or {}).get("total_tokens") or 0) for r in root_runs)

    tools_by_run: dict[str, list[RunToolInvocation]] = {}
    if include_tools:
        tool_rows = (
            await db.execute(
                select(RunToolInvocation)
                .where(RunToolInvocation.session_uid == session_uid, RunToolInvocation.is_deleted == 0)
                .order_by(RunToolInvocation.id.asc())
            )
        ).scalars().all()
        for t in tool_rows:
            tools_by_run.setdefault(t.run_uid, []).append(t)

    artifacts = (
        await db.execute(
            select(RunArtifact)
            .where(RunArtifact.session_uid == session_uid, RunArtifact.is_deleted == 0)
            .order_by(RunArtifact.id.asc())
        )
    ).scalars().all()

    title = (session_row.title or "Y-Point 对话记录").strip()
    exported_at = shanghai_now(naive=True).strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = [f"# {title}", ""]

    meta_lines = [
        f"> **Agent**：{agent_name}",
        f"> **导出时间**：{exported_at}",
        f"> **消息数**：{len(visible_msgs)} 条" + (f" · **累计 Token**：{total_tokens:,}" if total_tokens > 0 else ""),
    ]
    forked_from = (session_row.metadata_json or {}).get("forked_from")
    if isinstance(forked_from, dict) and forked_from.get("session_title"):
        meta_lines.append(f"> **分支来源**：{forked_from['session_title']} (`{forked_from.get('session_uid', '')}`)")
    lines.extend(meta_lines)
    lines.append("")

    if session_row.context_summary and session_row.context_summary.strip():
        lines.extend(
            [
                "<details>",
                "<summary>历史上下文压缩摘要</summary>",
                "",
                session_row.context_summary.strip(),
                "",
                "</details>",
                "",
            ]
        )

    lines.append("---")
    lines.append("")

    for msg in visible_msgs:
        ts_str = msg.create_time.strftime("%Y-%m-%d %H:%M:%S") if msg.create_time else ""
        parts = msg.parts_json or []

        if msg.role == MessageRole.USER:
            is_supp = any(isinstance(p, dict) and p.get("type") == "context_supplement" for p in parts)
            role_label = "用户（补充上下文）" if is_supp else "用户"
            header = f"## {role_label}" + (f" · `{ts_str}`" if ts_str else "")
            lines.append(header)
            lines.append("")
            att_names = [
                str(p.get("filename") or p.get("attachment_uid") or "附件")
                for p in parts
                if isinstance(p, dict) and p.get("type") == "attachment"
            ]
            if att_names:
                lines.append(f"*附件：{'、'.join(att_names)}*")
                lines.append("")
            lines.append((msg.content_text or "").strip())
            lines.append("")
        elif msg.role == MessageRole.ASSISTANT:
            usage = (msg.token_usage_json or None) or (run_usage_map.get(msg.run_uid) if msg.run_uid else None) or {}
            model_name = usage.get("model_display_name") or usage.get("model_code") or ""
            dur_ms = usage.get("duration_ms")
            tok = usage.get("total_tokens")
            meta_bits = [b for b in [model_name, f"{dur_ms} ms" if dur_ms else "", f"{int(tok):,} tok" if tok else ""] if b]
            header = "## 助手" + (f" · `{ts_str}`" if ts_str else "")
            lines.append(header)
            if meta_bits:
                lines.append("")
                lines.append(f"> {' · '.join(meta_bits)}")
            lines.append("")

            if include_reasoning and msg.reasoning_text and sanitize_llm_output_text(msg.reasoning_text).strip():
                lines.extend(
                    [
                        "<details>",
                        "<summary>思考过程</summary>",
                        "",
                        sanitize_llm_output_text(msg.reasoning_text).strip(),
                        "",
                        "</details>",
                        "",
                    ]
                )

            if include_tools and msg.run_uid and tools_by_run.get(msg.run_uid):
                lines.append("**工具调用记录**：")
                lines.append("")
                for inv in tools_by_run[msg.run_uid]:
                    preview = (inv.result_preview or inv.error_message or "").replace("\n", " ").strip()[:160]
                    dur_txt = f" ({inv.duration_ms} ms)" if inv.duration_ms is not None else ""
                    lines.append(f"- `{inv.tool_name}` [{inv.state}]{dur_txt}" + (f"：{preview}" if preview else ""))
                lines.append("")

            lines.append(sanitize_llm_output_text(msg.content_text or "").strip())
            lines.append("")

            citations: list[dict[str, Any]] = []
            for p in parts:
                if isinstance(p, dict) and p.get("type") == "kb_citations" and isinstance(p.get("items"), list):
                    citations.extend(item for item in p["items"] if isinstance(item, dict))
            if citations:
                lines.append("**参考文档**：")
                for c in citations:
                    idx_n = c.get("citation_index", "")
                    doc_t = c.get("doc_title") or c.get("filename") or "文档"
                    sec_t = f" · {c['section_title']}" if c.get("section_title") else ""
                    lines.append(f"- [{idx_n}] 《{doc_t}》{sec_t}")
                lines.append("")

        lines.append("---")
        lines.append("")

    if artifacts:
        lines.extend(
            [
                "## 关联产物",
                "",
                "| 名称 | 类型 | 大小 | 状态 |",
                "| :--- | :--- | :---: | :---: |",
            ]
        )
        for art in artifacts:
            size_label = f"{art.size_bytes / 1024:.1f} KB" if art.size_bytes >= 1024 else f"{art.size_bytes} B"
            lines.append(f"| `{art.name}` | {art.kind} | {size_label} | {art.state} |")
        lines.append("")

    safe_title = re.sub(r'[\\/:*?"<>|\r\n]+', "_", title).strip("._ ")[:48] or "y-point-chat"
    filename = f"{safe_title}_{session_uid[-6:]}.md"
    return filename, "\n".join(lines).strip() + "\n"


async def export_session_artifacts_zip(
    db: AsyncSession,
    user_id: int,
    session_uid: str,
) -> tuple[str, bytes]:
    """将指定会话下的全部未删除产物打包为 ZIP 字节流返回，并自动去重同名文件。"""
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

    artifacts = (
        await db.execute(
            select(RunArtifact)
            .where(RunArtifact.session_uid == session_uid, RunArtifact.is_deleted == 0)
            .order_by(RunArtifact.id.asc())
        )
    ).scalars().all()
    if not artifacts:
        raise CustomException(status_code=400, detail="当前会话暂无可打包下载的产物", custom_code=10005)

    buf = BytesIO()
    used_names: dict[str, int] = {}
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for art in artifacts:
            raw_name = Path(str(art.name or art.artifact_uid)).name
            clean_name = re.sub(r'[\\/:*?"<>|\r\n]+', "_", raw_name).strip(" .") or f"{art.artifact_uid}.txt"
            if "." not in clean_name and art.kind == ArtifactKind.MARKDOWN:
                clean_name = f"{clean_name}.md"
            lower_key = clean_name.lower()
            count = used_names.get(lower_key, 0) + 1
            used_names[lower_key] = count
            if count > 1:
                p = Path(clean_name)
                entry_name = f"{p.stem} ({count}){p.suffix}"
            else:
                entry_name = clean_name

            file_path = resolve_artifact_file_path(art.storage_uri)
            if file_path is not None:
                payload = file_path.read_bytes()
            else:
                payload = (art.content_text or "").encode("utf-8")
            zf.writestr(entry_name, payload)

    title = (session_row.title or "y-point-artifacts").strip()
    safe_title = re.sub(r'[\\/:*?"<>|\r\n]+', "_", title).strip("._ ")[:48] or "y-point-artifacts"
    filename = f"{safe_title}-artifacts.zip"
    return filename, buf.getvalue()
