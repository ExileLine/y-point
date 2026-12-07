# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 09:34:56
# @Author  : yangyuexiong
# @File    : ag_ui_submission.py

"""AG-UI 协议输入、历史和审批恢复的业务事务。"""

from ag_ui.core import AgentCapabilities, RunAgentInput
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.services.sessions.session_runs import create_session_run, require_agent_session
from app.services.runs.run_access import require_readable_run
from app.core.custom_exception import CustomException
from app.core.enums import SessionApprovalScope, AgUiConflictReason, ApprovalState, MessageRole, SessionSubmissionReason
from app.models.identity.admin import Admin
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.runs.run_approval import RunApproval
from app.schemas.sessions.agent_session import SessionRunCreateIn
from app.services.ag_ui.ag_ui_projection import load_projection
from app.services.sessions.session_models import inherited_messages
from app.services.ag_ui.ag_ui_history import load_session_message_details, protocol_conflict, public_history, public_message_id_exists
from app.services.runs.run_manager import RunConflictError, RunDefaults, decide_approval
from app.services.sessions.session_approval import session_policy_output
from app.services.agents.agent_access import can_use_agent
from app.services.tools.user_tools import shared_run_connection_ids


async def capabilities(agent_id: int, actor: Admin, db: AsyncSession):
    """准确声明当前标准子集与版本化恢复扩展，不授予客户端工具执行权限。"""
    agent = await db.get(AgentConfig, agent_id)
    if agent is None or not await can_use_agent(db, agent_id, actor.id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    scope = await shared_run_connection_ids(db, agent_id, actor.id) if agent.owner_id != actor.id else None
    data = AgentCapabilities.model_validate(
        {
            "protocolVersion": "1.0",
            "humanInTheLoop": {
                "supported": True,
                "approvals": True,
                "interrupts": True,
                "approveWithEdits": False,
            },
            "transport": {
                "streaming": True,
                "websocket": False,
                "resumable": False,
            },
            "reasoning": {
                "supported": True,
                "streaming": True,
                "encrypted": False,
            },
            "tools": {
                "supported": True,
                "parallelCalls": True,
                "clientProvided": False,
            },
            "custom": {
                "yPoint": {
                    "version": 1,
                    "history": "server-public-history-exact-match",
                    "historyModes": ["server-public-history-exact-match", "server-authoritative-version-check"],
                    "versionCheck": {
                        "field": "forwardedProps.expected_session_version",
                        "messages": "last-user-message",
                        "nullUsesLegacy": True,
                        "resume": False,
                    },
                    "tools": "server-authorized-display-only",
                    "recovery": "durable-snapshot-and-wire-cursor",
                    "approvalScopes": list(SessionApprovalScope),
                    "capabilitySelection": True,
                    "boundMcpConnectionIds": scope,
                    "clientTools": False,
                    "clientState": False,
                    "clientContext": False,
                },
            },
        },
    )
    return data.model_dump(mode="json", by_alias=True, exclude_none=True)


async def thread_history(agent_id: int, session_id: str, actor: Admin, db: AsyncSession):
    """让通用协议客户端使用准确的服务器公开历史与会话版本。"""
    session = await require_agent_session(db, agent_id, session_id, actor.id)
    prefix = await inherited_messages(db, session.id, actor.id) if session.source_run_id else []
    data = {
        "inheritedMessageCount": len(prefix),
        "threadId": session.id,
        "version": session.version,
        "approvalPolicy": session_policy_output(session),
        "messages": await public_history(db, session.id, actor.id, prefix=prefix),
        "messageDetails": await load_session_message_details(db, agent_id, session.id, actor.id),
    }
    await db.commit()  # 仅持久化派生缓存；历史读取之前已完成授权检查。
    return data


async def submit_agent_run(
    agent_id: int,
    body: RunAgentInput,
    *,
    uses_personal_key: bool,
    actor: Admin,
    db: AsyncSession,
    defaults: RunDefaults | None = None,
):
    """按可选会话版本或旧完整历史校验提交，继续由服务器管理执行上下文。"""
    if body.protocol_version not in (None, "1.0"):
        raise protocol_conflict("当前只支持 AG-UI 1.0")
    if not 1 <= len(body.run_id) <= 96 or body.parent_run_id or body.tools or body.context or body.state not in (None, {}):
        raise protocol_conflict("当前入口不接受子运行、客户端工具、上下文或非空状态")
    session = await require_agent_session(db, agent_id, body.thread_id, actor.id)
    if session.workspace_thread_id and not body.resume:
        raise protocol_conflict("请从所属工作区主对话提交新轮次")
    if body.resume:
        if uses_personal_key:
            raise CustomException(status_code=403, custom_code=403, detail="恢复审批需要登录访问令牌")
        return await resume_agent(agent_id, body, actor, db)
    if not body.messages or body.messages[-1].role != MessageRole.USER or not isinstance(body.messages[-1].content, str):
        raise protocol_conflict("消息必须以一条纯文本用户消息结尾")
    request_key = f"ag-ui:{body.run_id}"
    existing = await db.scalar(select(AgentRun).where(AgentRun.owner_id == actor.id, AgentRun.request_key == request_key))
    if existing is not None and (existing.session_id != body.thread_id or existing.agent_id != agent_id):
        raise protocol_conflict("runId 已用于另一会话", reason=SessionSubmissionReason.REQUEST_CONFLICT)
    props = body.forwarded_props or {}
    if not isinstance(props, dict) or set(props) - {
        "model_id",
        "expected_session_version",
        "artifact_ids",
        "context_artifact_ids",
        "publish_answer_artifact",
        "require_mcp_approval",
        "skill_ids",
        "mcp_connection_ids",
    }:
        raise protocol_conflict("forwardedProps 仅接受预期模型、会话版本、附件、回答导出、MCP 审批收紧和本轮能力选择")
    from pydantic import ValidationError

    try:
        draft = SessionRunCreateIn(input_text=body.messages[-1].content, request_key=request_key, **props)
    except ValidationError:
        raise protocol_conflict("会话输入、附件或本轮能力选择无效") from None
    message_id = body.messages[-1].id
    if not 1 <= len(message_id) <= 128:
        raise protocol_conflict("用户消息 ID 为空或过长", reason=AgUiConflictReason.MESSAGE_ID_CONFLICT)
    if draft.expected_session_version is None:
        retry_user = None
        if existing is not None:
            retry_user = await db.scalar(select(AgentRunMessage).where(AgentRunMessage.run_id == existing.id, AgentRunMessage.role == MessageRole.USER))
        expected = await public_history(db, body.thread_id, actor.id, through_message_id=retry_user.id - 1 if retry_user else None)
        supplied = [message.model_dump(mode="json", by_alias=True, exclude_none=True) for message in body.messages[:-1]]
        if supplied != expected:
            raise protocol_conflict("消息历史与服务器公开历史不一致，请读取 threads 快照后重试", reason=AgUiConflictReason.HISTORY_MISMATCH)
        duplicate_id = message_id in {message["id"] for message in expected}
    else:
        # 附带的客户端旧消息不参与校验或执行；只读服务器会话和本次用户输入。
        duplicate_id = False if existing is not None else await public_message_id_exists(db, body.thread_id, actor.id, message_id)
    if duplicate_id:
        raise protocol_conflict("用户消息 ID 与历史重复", reason=AgUiConflictReason.MESSAGE_ID_CONFLICT)
    if existing is not None:
        user_message = await db.scalar(select(AgentRunMessage).where(AgentRunMessage.run_id == existing.id, AgentRunMessage.role == MessageRole.USER))
        if user_message.ag_ui_message_id != body.messages[-1].id:
            raise protocol_conflict("幂等重试的用户消息 ID 已变化", reason=SessionSubmissionReason.REQUEST_CONFLICT)
    run = await create_session_run(
        agent_id,
        body.thread_id,
        draft,
        actor,
        db,
        protocol_run_id=body.run_id,
        protocol_user_message_id=body.messages[-1].id,
        defaults=defaults,
    )
    return run.id, 0


async def resume_agent(agent_id: int, body: RunAgentInput, actor: Admin, db: AsyncSession):
    """以新协议运行 ID 回答唯一待审批中断，同时继续原业务预算和审计。"""
    if len(body.resume) != 1 or body.forwarded_props:
        raise protocol_conflict("审批恢复仅接受一条 resume，且不接受 forwardedProps")
    entry = body.resume[0]
    approval = await db.get(RunApproval, entry.interrupt_id)
    if approval is None or approval.owner_id != actor.id:
        raise CustomException(status_code=404, custom_code=10002, detail="审批不存在")
    run = await require_readable_run(db, approval.run_id, actor.id)
    if run.agent_id != agent_id or run.session_id != body.thread_id:
        raise protocol_conflict("中断不属于当前会话")
    supplied = [message.model_dump(mode="json", by_alias=True, exclude_none=True) for message in body.messages]
    resume_user = await db.scalar(select(AgentRunMessage).where(AgentRunMessage.run_id == run.id, AgentRunMessage.role == MessageRole.USER))
    pause_events = (
        await db.scalars(
            select(AgentRunEvent).where(AgentRunEvent.run_id == run.id, AgentRunEvent.state == "waiting_for_approval").order_by(AgentRunEvent.sequence),
        )
    ).all()
    pause_event = next((event for event in pause_events if (event.details or {}).get("interrupt_id") == approval.id), None)
    if pause_event is None:
        raise protocol_conflict("审批缺少对应的公开中断事件")
    if supplied != await public_history(
        db,
        body.thread_id,
        actor.id,
        through_message_id=resume_user.id,
        event_through=(run.id, pause_event.sequence),
    ):
        raise protocol_conflict("恢复历史与服务器公开历史不一致", reason=AgUiConflictReason.HISTORY_MISMATCH)
    payload = entry.payload or {}
    if not isinstance(payload, dict) or set(payload) - {"decision", "decisions", "scope"}:
        raise protocol_conflict("审批 payload 只接受 decision、逐项 decisions 与会话 scope")
    decision = "reject" if entry.status == "cancelled" else payload.get("decision")
    if decision not in ("approve", "reject", "reject_continue", "stop", "resolve"):
        raise protocol_conflict("恢复时必须明确审批决定")
    try:
        scope = SessionApprovalScope(payload.get("scope", SessionApprovalScope.ONCE))
    except (ValueError, TypeError):
        raise protocol_conflict("无效的会话放行范围") from None
    projection, frames = await load_projection(db, run)
    if (
        body.run_id == run.ag_ui_run_id
        or any(frame["event"]["type"] == "RUN_STARTED" and frame["event"]["runId"] == body.run_id for frame in frames)
        and approval.ag_ui_run_id != body.run_id
    ):
        raise protocol_conflict("恢复必须使用新的 runId")
    cursor = next(
        (
            frame["sequence"]
            for frame in frames
            if frame["event"]["type"] == "RUN_FINISHED"
            and frame["event"].get("outcome", {}).get("type") == "interrupt"
            and frame["event"]["outcome"]["interrupts"][0]["id"] == approval.id
        ),
        None,
    )
    if cursor is None:
        raise protocol_conflict("审批中断尚未持久化")
    pending = approval.state == ApprovalState.PENDING
    if pending or approval.ag_ui_run_id == body.run_id:
        try:
            await decide_approval(db, run.id, actor.id, decision, expected_approval_id=approval.id, decisions=payload.get("decisions"), scope=scope)
        except (RunConflictError, ValueError):
            raise protocol_conflict("审批已变化或逐项决定无效，请刷新后重试") from None
        approval.ag_ui_run_id = body.run_id
        if pending and run.state == "cancelled":
            state_event = await db.scalar(select(AgentRunEvent).where(AgentRunEvent.run_id == run.id, AgentRunEvent.sequence == run.event_seq))
            state_event.details = {
                "protocol_run_id": body.run_id,
            }
        await db.commit()
    else:
        raise protocol_conflict("审批已由另一请求决定")
    return run.id, cursor
