# @Time    : 2026-12-10 16:05:00
# @Author  : yangyuexiong
# @File    : history_repair.py

import shortuuid
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import (
    MessageRole,
    MessageState,
    MessageVisibility,
    RepairAction,
    RunState,
)
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage


async def repair_session_history(db: AsyncSession, session_uid: str) -> list[SessionMessage]:
    """在根 Run 启动前修复悬空 tool_call 与异常中断的流式消息，返回合法的 public 消息列表。"""
    session_row = (await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))).scalars().first()
    if not session_row:
        return []

    if session_row.active_run_uid:
        active_run = (await db.execute(select(AgentRun).where(AgentRun.run_uid == session_row.active_run_uid))).scalars().first()
        if not active_run or active_run.state in {
            RunState.COMPLETED,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.TIMED_OUT,
        }:
            session_row.active_run_uid = None

    stmt = (
        select(SessionMessage)
        .where(
            SessionMessage.session_uid == session_uid,
            SessionMessage.visibility == MessageVisibility.PUBLIC,
            SessionMessage.is_deleted == 0,
        )
        .order_by(SessionMessage.seq.asc())
    )
    messages = list((await db.execute(stmt)).scalars().all())
    if not messages:
        await db.commit()
        return []

    called_ids: dict[str, str] = {}
    returned_ids: set[str] = set()
    dirty = False

    for msg in messages:
        if msg.role == MessageRole.ASSISTANT and msg.state == MessageState.STREAMING:
            if not (msg.content_text or "").strip() and not (msg.parts_json or []):
                msg.state = MessageState.REPAIRED
                msg.repair_action = RepairAction.ROLLBACK_INCOMPLETE_TURN
            else:
                msg.state = MessageState.INCOMPLETE
                msg.repair_action = RepairAction.MARK_PARTIAL_COMPLETED
            dirty = True

        for part in msg.parts_json or []:
            part_type = part.get("type")
            if part_type == "tool_call" and part.get("tool_call_id"):
                called_ids[str(part["tool_call_id"])] = str(part.get("tool_name") or "unknown_tool")
            elif part_type == "tool_return" and part.get("tool_call_id"):
                returned_ids.add(str(part["tool_call_id"]))

    dangling_ids = [cid for cid in called_ids if cid not in returned_ids]
    if dangling_ids:
        repair_parts: list[dict] = []
        for cid in dangling_ids:
            inv = (
                await db.execute(
                    select(RunToolInvocation).where(
                        RunToolInvocation.session_uid == session_uid,
                        RunToolInvocation.tool_call_id == cid,
                    )
                )
            ).scalars().first()
            err_text = (inv.error_message if inv and inv.error_message else None) or "该工具调用因前次运行中断未能完成，未产生有效结果。"
            repair_parts.append(
                {
                    "type": "tool_return",
                    "tool_call_id": cid,
                    "tool_name": called_ids[cid],
                    "content": err_text,
                    "is_error": True,
                }
            )

        session_row.last_message_seq += 1
        repair_msg = SessionMessage(
            message_uid=f"msg_{shortuuid.uuid()[:16]}",
            session_uid=session_uid,
            root_run_uid=session_row.last_run_uid,
            run_uid=session_row.last_run_uid,
            seq=session_row.last_message_seq,
            role=MessageRole.TOOL,
            state=MessageState.REPAIRED,
            visibility=MessageVisibility.PUBLIC,
            content_text="已自动修复前次中断遗留的未闭合工具调用状态。",
            parts_json=repair_parts,
            repair_action=RepairAction.SYNTHETIC_TOOL_ERROR,
        )
        db.add(repair_msg)
        messages.append(repair_msg)
        dirty = True

    if dirty:
        await db.commit()

    return [m for m in messages if m.repair_action != RepairAction.ROLLBACK_INCOMPLETE_TURN]
