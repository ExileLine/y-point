# @Time    : 2026-12-10 16:18:00
# @Author  : yangyuexiong
# @File    : ag_ui.py

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.runtime.events.event_bus import run_event_bus
from app.schemas.ag_ui.protocol import RunAgentInput
from app.schemas.sessions.session import SessionCreateIn
from app.services.runs import run_service
from app.services.sessions import session_service

router = APIRouter(prefix="/ag-ui", tags=["AG-UI 公开流"])


def _extract_last_user_message(payload: RunAgentInput) -> str | None:
    """从 AG-UI messages 列表末尾提取本轮新增用户输入文本。"""
    for msg in reversed(payload.messages):
        if msg.role == "user":
            if isinstance(msg.content, str):
                return msg.content
            if isinstance(msg.content, list):
                parts = [str(p.get("text") or "") for p in msg.content if isinstance(p, dict)]
                return "\n".join(p for p in parts if p)
            return str(msg.content)
    return None


@router.post("/runs", summary="AG-UI 标准提交与恢复 SSE 流")
async def ag_ui_run(
    payload: RunAgentInput,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """接收标准 AG-UI RunAgentInput（新轮次、审批 resume 或失败续聊），在后台启动并流式返回 AG-UI SSE 事件。"""
    forwarded = payload.forwardedProps
    resume_list = [entry.model_dump() for entry in payload.resume] if payload.resume else None
    user_message = None if resume_list else _extract_last_user_message(payload)

    session_uid = (payload.threadId or "").strip()
    if not session_uid:
        if resume_list:
            raise CustomException(status_code=400, detail="审批恢复请求必须提供 threadId", custom_code=10005)
        auto_title = (user_message or "").strip()[:30] or "API 会话"
        created_session = await session_service.create_session(
            db,
            admin.id,
            SessionCreateIn(default_agent_uid=forwarded.agent_uid, team_uid=forwarded.team_uid, title=auto_title),
            actor=admin,
        )
        session_uid = created_session["session_uid"]

    run_row, start_after_seq = await run_service.submit_or_resume_run(
        db,
        user_id=admin.id,
        session_uid=session_uid,
        user_message=user_message,
        agent_uid=forwarded.agent_uid,
        team_uid=forwarded.team_uid,
        model_uid=forwarded.model_uid,
        apply_model_to_subagents=forwarded.apply_model_to_subagents,
        thinking_mode=forwarded.thinking_mode.value,
        idempotency_key=forwarded.idempotency_key,
        trigger_type=forwarded.trigger_type.value,
        resumed_from_run_uid=forwarded.resumed_from_run_uid,
        requested_run_uid=payload.runId,
        resume_entries=resume_list,
        extra_skill_uids=forwarded.extra_skill_uids,
        extra_mcp_uids=forwarded.extra_mcp_uids,
        extra_kb_uids=forwarded.extra_kb_uids,
        extra_tool_uids=forwarded.extra_tool_uids,
        extra_subagent_uids=forwarded.extra_subagent_uids,
        attachment_uids=forwarded.attachment_uids,
        enable_web_search=forwarded.enable_web_search,
        enable_code_interpreter=forwarded.enable_code_interpreter,
        actor=admin,
    )

    resolved_session_uid = run_row.session_uid
    resolved_root_run_uid = run_row.root_run_uid
    await db.close()

    return StreamingResponse(
        run_event_bus.stream_events(root_run_uid=resolved_root_run_uid, after_seq=start_after_seq),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Session-Uid": resolved_session_uid,
            "X-Run-Uid": resolved_root_run_uid,
        },
    )
