# @Time    : 2026-12-18 15:50:00
# @Author  : yangyuexiong
# @File    : share_service.py

"""会话只读分享链接管理与免登录脱敏公开读取服务。"""

from datetime import datetime, timedelta
import secrets
from typing import Any

import shortuuid
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import MessageVisibility
from app.core.permissions import is_platform_admin
from app.core.security import decrypt_secret, encrypt_secret, hash_token
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.base import shanghai_now
from app.models.runs.run_artifact import RunArtifact
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage
from app.models.sessions.session_share import SessionShare
from app.models.teams.agent_team import AgentTeam
from app.runtime.engine.text_sanitizer import sanitize_llm_output_text
from app.schemas.sessions.share import SessionShareCreateIn

_MAX_SHARED_MESSAGES = 500
_SHARE_NOT_FOUND_MSG = "分享链接不存在、已过期或已被撤销"


def _fmt_dt(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _naive_dt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


def _share_status(row: SessionShare, now: datetime) -> str:
    if row.is_revoked:
        return "revoked"
    exp = _naive_dt(row.expires_at)
    if exp is not None and exp <= now:
        return "expired"
    return "active"


def _serialize_share_item(row: SessionShare, *, include_token: bool = True) -> dict[str, Any]:
    now = shanghai_now(naive=True)
    raw_token = decrypt_secret(row.share_token_encrypted) if (include_token and row.share_token_encrypted) else ""
    return {
        "share_uid": row.share_uid,
        "session_uid": row.session_uid,
        "title": row.title,
        "share_token": raw_token or None,
        "share_path": f"/s/{raw_token}" if raw_token else None,
        "status": _share_status(row, now),
        "max_message_seq": row.max_message_seq,
        "is_locked_snapshot": row.max_message_seq is not None,
        "include_reasoning": bool(row.include_reasoning),
        "include_tools": bool(row.include_tools),
        "expires_at": _fmt_dt(row.expires_at),
        "is_revoked": bool(row.is_revoked),
        "revoked_at": _fmt_dt(row.revoked_at),
        "view_count": int(row.view_count or 0),
        "last_viewed_at": _fmt_dt(row.last_viewed_at),
        "create_time": _fmt_dt(row.create_time),
    }


async def _load_owned_session(db: AsyncSession, session_uid: str, actor: Admin) -> AgentSession:
    stmt = select(AgentSession).where(
        AgentSession.session_uid == session_uid,
        AgentSession.is_deleted == 0,
    )
    sess = (await db.execute(stmt)).scalars().first()
    if not sess:
        raise CustomException(status_code=404, detail="会话不存在", custom_code=10002)
    if not is_platform_admin(actor) and int(sess.user_id) != int(actor.id):
        raise CustomException(status_code=403, detail="无权管理该会话的分享链接", custom_code=403)
    return sess


async def list_session_shares(
    db: AsyncSession,
    session_uid: str,
    actor: Admin,
) -> dict[str, Any]:
    """查询指定会话已生成的全部只读分享链接。"""
    await _load_owned_session(db, session_uid, actor)
    rows = (
        await db.execute(
            select(SessionShare)
            .where(
                SessionShare.session_uid == session_uid,
                SessionShare.is_deleted == 0,
            )
            .order_by(SessionShare.id.desc())
        )
    ).scalars().all()
    items = [_serialize_share_item(r, include_token=True) for r in rows]
    return {"items": items, "total": len(items)}


async def create_session_share(
    db: AsyncSession,
    session_uid: str,
    payload: SessionShareCreateIn,
    actor: Admin,
) -> dict[str, Any]:
    """为指定会话创建一条新的高熵只读分享链接。"""
    sess = await _load_owned_session(db, session_uid, actor)

    max_seq: int | None = None
    if payload.lock_to_current_messages:
        max_public_seq = (
            await db.execute(
                select(func.max(SessionMessage.seq)).where(
                    SessionMessage.session_uid == session_uid,
                    SessionMessage.visibility == MessageVisibility.PUBLIC,
                    SessionMessage.is_deleted == 0,
                )
            )
        ).scalar_one_or_none()
        max_seq = int(max_public_seq) if max_public_seq is not None else 0

    raw_token = secrets.token_urlsafe(24)
    now = shanghai_now(naive=True)
    expires_at = (now + timedelta(days=int(payload.expires_in_days))) if payload.expires_in_days is not None else None
    display_title = (payload.title or (sess.title or "").strip() or "Y-Point 共享对话")[:255]

    row = SessionShare(
        share_uid=f"shr_{shortuuid.uuid()[:14]}",
        share_token_hash=hash_token(raw_token),
        share_token_encrypted=encrypt_secret(raw_token),
        session_uid=session_uid,
        owner_id=int(actor.id),
        title=display_title,
        max_message_seq=max_seq,
        include_reasoning=bool(payload.include_reasoning),
        include_tools=bool(payload.include_tools),
        expires_at=expires_at,
        is_revoked=False,
        view_count=0,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _serialize_share_item(row, include_token=True)


async def revoke_session_share(
    db: AsyncSession,
    session_uid: str,
    share_uid: str,
    actor: Admin,
) -> dict[str, Any]:
    """主动撤销一条只读分享链接（立即失效，不可恢复）。"""
    await _load_owned_session(db, session_uid, actor)
    row = (
        await db.execute(
            select(SessionShare).where(
                SessionShare.share_uid == share_uid,
                SessionShare.session_uid == session_uid,
                SessionShare.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="分享链接不存在", custom_code=10002)

    if not row.is_revoked:
        row.is_revoked = True
        row.revoked_at = shanghai_now(naive=True)
        await db.commit()
        await db.refresh(row)
    return _serialize_share_item(row, include_token=True)


async def _resolve_active_share(db: AsyncSession, share_token: str) -> tuple[SessionShare, AgentSession]:
    clean = (share_token or "").strip()
    if not clean or len(clean) > 128:
        raise CustomException(status_code=404, detail=_SHARE_NOT_FOUND_MSG, custom_code=10002)

    row = (
        await db.execute(
            select(SessionShare).where(
                SessionShare.share_token_hash == hash_token(clean),
                SessionShare.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not row or row.is_revoked:
        raise CustomException(status_code=404, detail=_SHARE_NOT_FOUND_MSG, custom_code=10002)

    now = shanghai_now(naive=True)
    exp = _naive_dt(row.expires_at)
    if exp is not None and exp <= now:
        raise CustomException(status_code=404, detail=_SHARE_NOT_FOUND_MSG, custom_code=10002)

    sess = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == row.session_uid,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not sess:
        raise CustomException(status_code=404, detail=_SHARE_NOT_FOUND_MSG, custom_code=10002)
    return row, sess


async def _load_shared_messages_and_run_uids(
    db: AsyncSession,
    share: SessionShare,
) -> tuple[list[SessionMessage], set[str], set[str]]:
    stmt = select(SessionMessage).where(
        SessionMessage.session_uid == share.session_uid,
        SessionMessage.visibility == MessageVisibility.PUBLIC,
        SessionMessage.is_deleted == 0,
    )
    if share.max_message_seq is not None:
        stmt = stmt.where(SessionMessage.seq <= int(share.max_message_seq))
    stmt = stmt.order_by(SessionMessage.seq.asc()).limit(_MAX_SHARED_MESSAGES)
    msgs = (await db.execute(stmt)).scalars().all()

    run_uids: set[str] = set()
    root_run_uids: set[str] = set()
    for m in msgs:
        if m.run_uid:
            run_uids.add(m.run_uid)
        if m.root_run_uid:
            root_run_uids.add(m.root_run_uid)
    return msgs, run_uids, root_run_uids


async def get_public_share_detail(db: AsyncSession, share_token: str) -> dict[str, Any]:
    """免登录获取脱敏后的公开只读会话详情，并递增访问计数。"""
    share, sess = await _resolve_active_share(db, share_token)

    share.view_count = int(share.view_count or 0) + 1
    share.last_viewed_at = shanghai_now(naive=True)
    await db.commit()

    agent_name = "Y-Point Agent"
    if sess.default_agent_uid:
        ag = (
            await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == sess.default_agent_uid))
        ).scalars().first()
        if ag and ag.name:
            agent_name = ag.name

    team_name: str | None = None
    team_collaboration_mode: str | None = None
    if sess.team_uid:
        tm = (
            await db.execute(
                select(AgentTeam).where(AgentTeam.team_uid == sess.team_uid, AgentTeam.is_deleted == 0)
            )
        ).scalars().first()
        if tm:
            team_name = tm.name
            team_collaboration_mode = tm.collaboration_mode

    msgs, run_uids, root_run_uids = await _load_shared_messages_and_run_uids(db, share)

    tools_by_run: dict[str, list[dict[str, Any]]] = {}
    if share.include_tools and run_uids:
        tool_rows = (
            await db.execute(
                select(RunToolInvocation)
                .where(
                    RunToolInvocation.session_uid == share.session_uid,
                    RunToolInvocation.run_uid.in_(run_uids),
                    RunToolInvocation.is_deleted == 0,
                )
                .order_by(RunToolInvocation.id.asc())
            )
        ).scalars().all()
        for t in tool_rows:
            preview = sanitize_llm_output_text(t.result_preview)[:300] if t.result_preview else None
            tools_by_run.setdefault(t.run_uid, []).append(
                {
                    "tool_name": t.tool_name,
                    "tool_source": t.tool_source,
                    "state": t.state,
                    "duration_ms": t.duration_ms,
                    "result_preview": preview,
                }
            )

    artifacts_out: list[dict[str, Any]] = []
    art_stmt = select(RunArtifact).where(
        RunArtifact.session_uid == share.session_uid,
        RunArtifact.is_deleted == 0,
    )
    if share.max_message_seq is not None:
        allowed_roots = root_run_uids | run_uids
        if allowed_roots:
            art_stmt = art_stmt.where(
                (RunArtifact.root_run_uid.in_(allowed_roots)) | (RunArtifact.run_uid.in_(allowed_roots))
            )
        else:
            art_stmt = None
    if art_stmt is not None:
        art_rows = (await db.execute(art_stmt.order_by(RunArtifact.id.asc()))).scalars().all()
        artifacts_out = [
            {
                "artifact_uid": a.artifact_uid,
                "run_uid": a.run_uid,
                "name": a.name,
                "kind": a.kind,
                "mime_type": a.mime_type,
                "size_bytes": int(a.size_bytes or 0),
                "state": a.state,
            }
            for a in art_rows
        ]

    messages_out: list[dict[str, Any]] = []
    for m in msgs:
        clean_content = sanitize_llm_output_text(m.content_text) if m.content_text else ""
        clean_reasoning = (
            sanitize_llm_output_text(m.reasoning_text)
            if (share.include_reasoning and m.reasoning_text)
            else None
        )
        messages_out.append(
            {
                "message_uid": m.message_uid,
                "seq": m.seq,
                "role": m.role,
                "content_text": clean_content,
                "reasoning_text": clean_reasoning,
                "run_uid": m.run_uid,
                "create_time": _fmt_dt(m.create_time),
                "tool_invocations": tools_by_run.get(m.run_uid, []) if (share.include_tools and m.run_uid) else [],
            }
        )

    return {
        "title": share.title or sess.title or "Y-Point 共享对话",
        "agent_name": agent_name,
        "team_name": team_name,
        "team_collaboration_mode": team_collaboration_mode,
        "is_locked_snapshot": share.max_message_seq is not None,
        "include_reasoning": bool(share.include_reasoning),
        "include_tools": bool(share.include_tools),
        "created_at": _fmt_dt(share.create_time),
        "expires_at": _fmt_dt(share.expires_at),
        "view_count": int(share.view_count or 0),
        "messages": messages_out,
        "artifacts": artifacts_out,
    }


async def get_public_share_artifact(
    db: AsyncSession,
    share_token: str,
    artifact_uid: str,
) -> RunArtifact:
    """校验公开分享有效性与快照范围后返回对应产物（严防越权跨会话或跨快照读取）。"""
    share, _sess = await _resolve_active_share(db, share_token)
    art = (
        await db.execute(
            select(RunArtifact).where(
                RunArtifact.artifact_uid == artifact_uid,
                RunArtifact.session_uid == share.session_uid,
                RunArtifact.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not art:
        raise CustomException(status_code=404, detail="产物不存在或不在当前分享范围内", custom_code=10002)

    if share.max_message_seq is not None:
        _msgs, run_uids, root_run_uids = await _load_shared_messages_and_run_uids(db, share)
        allowed_roots = root_run_uids | run_uids
        if art.root_run_uid not in allowed_roots and art.run_uid not in allowed_roots:
            raise CustomException(status_code=404, detail="产物不存在或不在当前分享范围内", custom_code=10002)

    return art
