# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:23:20
# @Author  : yangyuexiong
# @File    : session_runs.py

"""校验会话提交并在单一事务中固定运行资源。"""

from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import MessageRole, RunState, SessionModelReason, SessionSubmissionReason
from app.models.identity.admin import Admin
from app.models.agents.agent_config import AgentConfig
from app.models.artifacts.agent_message_attachment import AgentMessageAttachment
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.sessions.agent_session import AgentSession
from app.schemas.sessions.agent_session import SessionRunCreateIn
from app.services.agents.agent_access import can_use_agent
from app.services.knowledge.knowledge import snapshot_run_knowledge
from app.services.artifacts.message_attachments import check_context_files, load_submission_artifacts, save_run_attachments
from app.services.runs.run_manager import TERMINAL_STATES, RunConflictError, RunDefaults, create_run
from app.services.sessions.session_models import check_cost_pricing, effective_session_model, session_model_conflict, validate_session_model
from app.services.sessions.session_preflight import check_session_request
from app.services.skills.skills import snapshot_run_skills
from app.services.tools.user_tools import snapshot_run_tools
from app.services.workspace.workspace_handoff import workspace_run_visible


async def require_session_agent(db: AsyncSession, agent_id: int, owner_id: int) -> AgentConfig:
    """所有者可读历史；指定用户仅在授权有效时使用共享 Agent。"""
    agent = await db.get(AgentConfig, agent_id)
    if agent is None or not await can_use_agent(db, agent_id, owner_id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    return agent



async def require_agent_session(db: AsyncSession, agent_id: int, session_id: str, owner_id: int) -> AgentSession:
    """校验会话属于当前用户和路径中的 Agent。"""
    await require_session_agent(db, agent_id, owner_id)
    session = await db.scalar(
        select(AgentSession).where(
            AgentSession.id == session_id,
            AgentSession.agent_id == agent_id,
            AgentSession.owner_id == owner_id,
            AgentSession.is_deleted == 0,
        ),
    )
    if session is None:
        raise CustomException(status_code=404, custom_code=10002, detail="会话不存在")
    if session.workspace_thread_id:
        runs = await db.scalars(select(AgentRun).where(AgentRun.session_id == session.id, AgentRun.owner_id == owner_id))
        for run in runs:
            if not await workspace_run_visible(db, run):
                raise CustomException(status_code=404, custom_code=10002, detail="会话不存在")
    return session



async def _matching_retry(db: AsyncSession, owner_id: int, session_id: str, body: SessionRunCreateIn, selection: dict) -> AgentRun | None:
    """按用户提交键核对既有 Run，避免配置编辑影响相同请求的幂等重试。"""
    run = await db.scalar(select(AgentRun).where(AgentRun.owner_id == owner_id, AgentRun.request_key == body.request_key))
    if run is None:
        return None
    message = await db.scalar(select(AgentRunMessage).where(AgentRunMessage.run_id == run.id, AgentRunMessage.role == MessageRole.USER))
    saved_references = (
        (
            await db.scalars(select(AgentMessageAttachment).where(AgentMessageAttachment.message_id == message.id).order_by(AgentMessageAttachment.position))
        ).all()
        if message is not None
        else []
    )
    saved_artifacts = [item.artifact_id for item in saved_references]
    saved_context = {item.artifact_id for item in saved_references if item.included_in_context}
    if (
        run.session_id != session_id
        or body.model_id is not None
        and run.model_id != body.model_id
        or message is None
        or message.content != body.input_text
        or run.publish_answer_artifact != body.publish_answer_artifact
        or run.require_mcp_approval != body.require_mcp_approval
        or (run.capability_selection or {}) != selection
        or saved_artifacts != body.artifact_ids
        or saved_context != set(body.context_artifact_ids)
    ):
        raise CustomException(
            status_code=409,
            custom_code=10005,
            detail="同一提交键的会话、模型、输入、附件、产物或能力设置不一致",
            data={
                "reason": SessionSubmissionReason.REQUEST_CONFLICT,
            },
        )
    return run



async def ensure_session_idle(db: AsyncSession, session: AgentSession) -> None:
    """切换、归档或删除前拒绝仍有未结束 Run 的会话。"""
    active = await db.scalar(select(AgentRun.id).where(AgentRun.session_id == session.id, AgentRun.state.not_in(TERMINAL_STATES)).limit(1))
    if active is not None:
        raise session_model_conflict(SessionModelReason.BUSY, "会话仍有未结束的运行，请等待本轮结束后操作")



async def create_session_run(
    agent_id: int,
    session_id: str,
    body: SessionRunCreateIn,
    actor: Admin,
    db: AsyncSession,
    *,
    commit: bool = True,
    protocol_run_id: str | None = None,
    protocol_user_message_id: str | None = None,
    defaults: RunDefaults | None = None,
) -> AgentRun:
    """同事务保存 AG-UI 提交的配置快照、用户消息、Run 和调度意图。"""
    owner_id = actor.id
    session = await require_agent_session(db, agent_id, session_id, owner_id)
    context_ids = set(body.context_artifact_ids)
    if len(context_ids) != len(body.context_artifact_ids) or not context_ids <= set(body.artifact_ids):
        raise CustomException(status_code=400, custom_code=10006, detail="模型上下文附件必须是未重复的消息附件")
    selection = body.model_dump(include={"skill_ids", "mcp_connection_ids"}, exclude_none=True)
    existing = await _matching_retry(db, owner_id, session_id, body, selection)
    if existing is not None:
        return existing
    agent = await db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id).with_for_update().execution_options(populate_existing=True))
    if agent is None or not await can_use_agent(db, agent_id, owner_id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    if session.archived or agent.is_deleted != 0 or not agent.enabled:
        raise CustomException(status_code=409, custom_code=10005, detail="会话或智能体不可用")
    await ensure_session_idle(db, session)
    if body.expected_session_version is not None and session.version != body.expected_session_version:
        raise session_model_conflict(SessionModelReason.VERSION, "会话版本已变化，请刷新后重试", version=session.version)
    model_id = await effective_session_model(db, session, agent)
    if body.model_id is not None and body.model_id != model_id:
        raise session_model_conflict(SessionModelReason.SELECTION, "会话模型已变化，请刷新后重试", version=session.version)
    model = await validate_session_model(db, agent, model_id)
    check_cost_pricing(model, agent.max_estimated_cost)
    previous_model_id = await db.scalar(
        select(AgentRun.model_id)
        .where(
            AgentRun.session_id == session_id,
            AgentRun.owner_id == owner_id,
            AgentRun.thread_id == session.thread_id,
            AgentRun.state == RunState.COMPLETED,
        )
        .order_by(AgentRun.create_time.desc(), AgentRun.id.desc())
        .limit(1),
    )
    prior_runs = (
        (
            await db.scalars(select(AgentRun).where(AgentRun.session_id == session_id, AgentRun.owner_id == owner_id, AgentRun.thread_id == session.thread_id))
        ).all()
        if previous_model_id is None
        else []
    )
    reset_thread = bool(prior_runs) and all(item.state in TERMINAL_STATES and item.tool_call_count == 0 for item in prior_runs)
    thread_id = str(uuid4()) if reset_thread else session.thread_id
    artifacts = await load_submission_artifacts(db, owner_id, body.artifact_ids)
    preflight = defaults.preflight if defaults is not None else None
    if artifacts:
        await check_context_files(artifacts, context_ids, model, max_bytes=preflight.attachment_context_max_bytes if preflight else None)
    options = dict(
        agent_id=agent_id,
        session_id=session_id,
        thread_id=thread_id,
        model_id=model.id,
        input_text=body.input_text,
        request_key=body.request_key,
        publish_answer_artifact=body.publish_answer_artifact,
        require_mcp_approval=body.require_mcp_approval,
        agent_config_version=agent.version,
        agent_system_prompt=agent.system_prompt,
        prompt_version=agent.prompt_version,
        agent_temperature=agent.temperature,
        agent_max_output_tokens=agent.max_output_tokens,
        agent_thinking_mode=agent.thinking_mode,
        agent_knowledge_mode=agent.knowledge_mode,
        model_timeout_seconds=agent.model_timeout_seconds,
        tool_timeout_seconds=agent.tool_timeout_seconds,
        max_model_calls=agent.max_model_calls,
        max_tool_calls=agent.max_tool_calls,
        max_total_tokens=agent.max_total_tokens,
        max_estimated_cost=agent.max_estimated_cost,
        cost_pricing=(model.input_price, model.output_price, model.price_currency) if agent.max_estimated_cost is not None else None,
    )
    try:
        claim = await db.execute(
            update(AgentSession)
            .where(
                AgentSession.id == session_id,
                AgentSession.owner_id == owner_id,
                AgentSession.is_deleted == 0,
                AgentSession.archived.is_(False),
                AgentSession.version == session.version,
            )
            .values(version=AgentSession.version + 1, thread_id=thread_id, model_id=model.id)
            .execution_options(synchronize_session=False),
        )
        if claim.rowcount != 1:
            raise RunConflictError("会话已变化")
        run = await create_run(db, owner_id, defaults=defaults, **options)
        run.ag_ui_run_id = protocol_run_id
        if protocol_user_message_id is not None:
            user_message = await db.scalar(select(AgentRunMessage).where(AgentRunMessage.run_id == run.id, AgentRunMessage.role == MessageRole.USER))
            user_message.ag_ui_message_id = protocol_user_message_id
        run.capability_selection = selection or None
        await snapshot_run_tools(db, run.id, agent_id, owner_id, connection_ids=body.mcp_connection_ids, shared_agent=agent.owner_id != owner_id)
        await snapshot_run_skills(db, run.id, agent_id, owner_id, skill_ids=body.skill_ids, shared_agent=agent.owner_id != owner_id)
        await snapshot_run_knowledge(db, run.id, agent_id, owner_id)
        if artifacts:
            await save_run_attachments(db, run.id, artifacts, context_ids)
        await db.flush()
        run.context_budget = await check_session_request(db, run, model, body.input_text, settings=preflight)
        if commit:
            await db.commit()
        else:
            await db.flush()
    except CustomException:
        if commit:
            await db.rollback()
        raise
    except (IntegrityError, RunConflictError, ValueError):
        if not commit:
            raise
        await db.rollback()
        existing = await _matching_retry(db, owner_id, session_id, body, selection)
        if existing is not None:
            # 回滚使身份对象也过期，恢复后交给流入口继续执行授权检查。
            await db.refresh(actor)
            return existing
        current_version = await db.scalar(select(AgentSession.version).where(AgentSession.id == session_id, AgentSession.owner_id == owner_id))
        reason = (
            SessionModelReason.VERSION
            if body.expected_session_version is not None and current_version != body.expected_session_version
            else SessionSubmissionReason.SUBMISSION_CONFLICT
        )
        raise CustomException(
            status_code=409,
            custom_code=10005,
            detail="会话运行提交冲突，请刷新后重试",
            data={
                "reason": reason,
                "version": current_version,
            },
        ) from None
    return run

