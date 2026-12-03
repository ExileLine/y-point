# -*- coding: utf-8 -*-
# @Time    : 2026-10-26 22:23:43
# @Author  : yangyuexiong
# @File    : agent_sessions.py

"""私有 Agent 的会话、运行提交和消息历史接口。"""

import asyncio

from uuid import uuid4

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ArtifactOrigin, ArtifactState, MessageRole, ModelCapability, RunState, SessionModelReason, SessionSubmissionReason
from app.api.v1.agents import _check_cost_pricing
from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.models.admin import Admin
from app.models.agent_config import AgentConfig
from app.models.agent_run import AgentRun
from app.models.agent_run_message import AgentRunMessage
from app.models.agent_message_attachment import AgentMessageAttachment
from app.models.agent_session import AgentSession
from app.models.artifact import Artifact
from app.models.base import shanghai_now
from app.models.model_catalog import ModelCatalog
from app.models.provider_connection import ProviderConnection
from app.services.agent_access import can_use_agent
from app.schemas.agent_session import (
    SessionCreateIn,
    SessionBranchIn,
    SessionAttachmentCheckIn,
    SessionMessageOut,
    SessionOut,
    SessionPageOut,
    SessionRunCreateIn,
    SessionRunPageOut,
    SessionUpdateIn,
)
from app.schemas.run import RunOut
from app.services.identity import audit
from app.services.personal_memory import purge_session_memories
from app.services.session_approval import revoke_session_grants, session_policy_output
from app.services.attachment_text import CONTEXT_MEDIA_TYPES
from app.services.message_attachments import (
    IMAGE_CONTEXT_MEDIA_TYPES,
    build_attachment_context,
    context_max_bytes,
    load_message_artifacts,
    load_message_attachments,
)
from app.services.run_manager import RunConflictError, TERMINAL_STATES, create_run
from app.services.session_branches import branch_conflict, branch_history
from app.services.run_calls import load_run_calls
from app.services.run_presentation import load_run_presentation, load_session_metrics
from app.services.skills import snapshot_run_skills
from app.services.knowledge import snapshot_run_knowledge
from app.services.user_tools import snapshot_run_tools
from app.services.workspace_handoff import workspace_run_visible
from app.services.session_models import effective_session_model, session_model_conflict, session_model_options, validate_session_model


router = APIRouter(prefix="/agents/{agent_id}/sessions", tags=["agent-sessions"])


async def _agent(db: AsyncSession, agent_id: int, owner_id: int) -> AgentConfig:
    """所有者可读历史；指定用户仅在授权有效时使用共享 Agent。"""
    agent = await db.get(AgentConfig, agent_id)
    if agent is None or not await can_use_agent(db, agent_id, owner_id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    return agent


async def _session(db: AsyncSession, agent_id: int, session_id: str, owner_id: int) -> AgentSession:
    """校验会话属于当前用户和路径中的 Agent。"""
    await _agent(db, agent_id, owner_id)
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


async def _session_out(db: AsyncSession, session: AgentSession) -> SessionOut:
    """为迁移前遗留空值返回有效模型，不在只读接口中修改会话。"""
    data = {name: getattr(session, name) for name in SessionOut.model_fields if name != "approval_policy"}
    data["approval_policy"] = session_policy_output(session)
    result = SessionOut.model_validate(data)
    if result.model_id is None:
        agent = await db.get(AgentConfig, session.agent_id)
        result.model_id = await effective_session_model(db, session, agent)
    return result


async def _matching_retry(db: AsyncSession, owner_id: int, session_id: str, body: SessionRunCreateIn) -> AgentRun | None:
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
        or saved_artifacts != body.artifact_ids
        or saved_context != set(body.context_artifact_ids)
    ):
        raise CustomException(
            status_code=409,
            custom_code=10005,
            detail="同一提交键的会话、模型、输入、附件或产物设置不一致",
            data={
                "reason": SessionSubmissionReason.REQUEST_CONFLICT,
            },
        )
    return run


async def _uploaded_artifacts(db: AsyncSession, owner_id: int, artifact_ids: list[str]) -> list[Artifact]:
    """提交前检查全部引用，避免混入其他用户或已失效文件。"""
    if len(set(artifact_ids)) != len(artifact_ids):
        raise CustomException(status_code=400, custom_code=10006, detail="附件 ID 不能重复")
    if not artifact_ids:
        return []
    items = (
        await db.scalars(
            select(Artifact)
            .where(
                Artifact.id.in_(artifact_ids),
                Artifact.owner_id == owner_id,
                Artifact.source == ArtifactOrigin.UPLOAD,
                Artifact.run_id.is_(None),
                Artifact.state == ArtifactState.READY,
                Artifact.status == 1,
                Artifact.is_deleted == 0,
                (Artifact.expires_at.is_(None) | (Artifact.expires_at > shanghai_now(naive=True))),
            )
            .with_for_update(),
        )
    ).all()
    by_id = {item.id: item for item in items}
    if len(by_id) != len(artifact_ids):
        raise CustomException(status_code=404, custom_code=10002, detail="附件不存在或已失效")
    return [by_id[item_id] for item_id in artifact_ids]


async def _ensure_idle(db: AsyncSession, session: AgentSession) -> None:
    """切换、归档或删除前拒绝仍有未结束 Run 的会话。"""
    active = await db.scalar(select(AgentRun.id).where(AgentRun.session_id == session.id, AgentRun.state.not_in(TERMINAL_STATES)).limit(1))
    if active is not None:
        raise session_model_conflict(SessionModelReason.BUSY, "会话仍有未结束的运行，请等待本轮结束后操作")


@router.get("/{session_id}/approval-policy", summary="读取当前会话 MCP 放行策略")
async def get_session_approval_policy(agent_id: int, session_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅向仍有 Agent 使用权的会话所有者返回放行摘要。"""
    session = await _session(db, agent_id, session_id, actor.id)
    response = api_response(data=session_policy_output(session))
    response.headers["Cache-Control"] = "no-store"
    return response


@router.delete("/{session_id}/approval-policy", summary="撤销当前会话全部或指定 MCP 工具的放行")
async def delete_session_approval_policy(
    agent_id: int,
    session_id: str,
    expected_version: int = Query(ge=1, description="读取到的会话放行策略版本"),
    tool_id: int | None = Query(default=None, gt=0, description="仅撤销一个工具；省略表示撤销全部"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """使用独立策略版本防止并发撤销覆盖新授权，后续调用执行前会重新核验。"""
    session = await _session(db, agent_id, session_id, actor.id)
    await revoke_session_grants(db, session, expected_version, tool_id)
    await db.commit()
    return api_response(data=session_policy_output(session))


@router.post("", summary="创建智能体会话")
async def create_session(agent_id: int, body: SessionCreateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """为当前用户的已启用 Agent 创建独立检查点线程。"""
    agent = await db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id).with_for_update().execution_options(populate_existing=True))
    if agent is None or not await can_use_agent(db, agent_id, actor.id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    if agent.is_deleted != 0 or not agent.enabled:
        raise CustomException(status_code=409, custom_code=10005, detail="智能体不可用")
    session = AgentSession(
        id=str(uuid4()),
        owner_id=actor.id,
        agent_id=agent_id,
        thread_id=str(uuid4()),
        model_id=agent.default_model_id,
        title=body.title,
        archived=False,
        version=1,
        is_deleted=0,
        status=1,
    )
    db.add(session)
    audit(db, "session.created", actor_id=actor.id, target_id=agent_id, subject=session.id)
    await db.commit()
    await db.refresh(session)
    return api_response(http_code=201, code=201, data=(await _session_out(db, session)).model_dump(mode="json"), datetime_format=False)


async def _lock_branch_source(db: AsyncSession, session: AgentSession) -> None:
    """与删除竞争时锁定来源并复核存在性，保留来源的业务版本和更新时间。"""
    held = await db.execute(
        update(AgentSession)
        .where(AgentSession.id == session.id, AgentSession.is_deleted == 0)
        .values(version=AgentSession.version, update_time=AgentSession.update_time, update_timestamp=AgentSession.update_timestamp)
        .execution_options(synchronize_session=False),
    )
    if held.rowcount != 1:
        raise branch_conflict("来源会话已删除")


@router.post("/{session_id}/runs/{run_id}/branches", summary="从已完成的纯文本回复创建独立会话")
async def create_branch(
    agent_id: int,
    session_id: str,
    run_id: str,
    body: SessionBranchIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """按客户端分支 ID 幂等创建新会话，固定来源与可公开的完整问答。"""
    source = await _session(db, agent_id, session_id, actor.id)
    run = await db.get(AgentRun, run_id)
    if run is None or (run.owner_id, run.agent_id, run.session_id) != (actor.id, agent_id, session_id):
        raise CustomException(status_code=404, custom_code=10002, detail="来源运行不存在")
    await _lock_branch_source(db, source)
    branch_id = str(body.branch_id)
    existing = await db.get(AgentSession, branch_id, with_for_update=True)
    if existing is not None:
        if (existing.owner_id, existing.source_session_id, existing.source_run_id, existing.is_deleted) != (actor.id, session_id, run_id, 0):
            raise branch_conflict("分支创建标识已被使用")
        return api_response(data=(await _session_out(db, existing)).model_dump(mode="json"), datetime_format=False)
    agent = await db.get(AgentConfig, agent_id, with_for_update=True, populate_existing=True)
    if agent is None or agent.is_deleted != 0 or not agent.enabled or not await can_use_agent(db, agent_id, actor.id):
        raise branch_conflict("来源智能体已不可用")
    if run.agent_config_version != agent.version or run.model_id is None:
        raise branch_conflict("来源运行的智能体配置版本已失效")
    await validate_session_model(db, agent, run.model_id)
    history = await branch_history(db, source, run)
    branch = AgentSession(
        id=branch_id,
        thread_id=str(uuid4()),
        agent_id=agent_id,
        owner_id=actor.id,
        model_id=run.model_id,
        title=f"{source.title[:123]} · 分支",
        source_session_id=session_id,
        source_checkpoint_id=run.checkpoint_id,
        source_run_id=run.id,
        branch_messages=history,
    )
    db.add(branch)
    audit(db, "session.branched", actor_id=actor.id, target_id=agent_id, subject=branch_id)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise branch_conflict("分支创建标识已被使用") from None
    await db.refresh(branch)
    return api_response(http_code=201, code=201, data=(await _session_out(db, branch)).model_dump(mode="json"), datetime_format=False)


@router.get("", summary="分页查询智能体会话")
async def list_sessions(
    agent_id: int,
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    archived: bool | None = Query(None, description="按归档状态筛选"),
    search: str | None = Query(None, max_length=128, description="按标题搜索"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅返回当前用户在指定 Agent 下的可见会话。"""
    await _agent(db, agent_id, actor.id)
    conditions = [
        AgentSession.owner_id == actor.id,
        AgentSession.agent_id == agent_id,
        AgentSession.is_deleted == 0,
        AgentSession.workspace_thread_id.is_(None),
    ]
    if archived is not None:
        conditions.append(AgentSession.archived == archived)
    if search:
        conditions.append(AgentSession.title.contains(search))
    total = await db.scalar(select(func.count()).select_from(AgentSession).where(*conditions))
    items = (
        await db.scalars(
            select(AgentSession)
            .where(*conditions)
            .order_by(AgentSession.create_time.desc(), AgentSession.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size),
        )
    ).all()
    result = SessionPageOut(items=[await _session_out(db, item) for item in items], total=total or 0, page=page, page_size=page_size)
    return api_response(data=result.model_dump(mode="json"), datetime_format=False)


@router.get("/{session_id}", summary="查询智能体会话")
async def get_session(agent_id: int, session_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """返回当前用户拥有的会话、当前模型及执行线程 ID。"""
    session = await _session(db, agent_id, session_id, actor.id)
    return api_response(data=(await _session_out(db, session)).model_dump(mode="json"), datetime_format=False)


@router.get("/{session_id}/models", summary="查询会话可切换模型")
async def list_session_models(agent_id: int, session_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """向会话所有者展示已验证文本模型和当前配置下的不可选原因。"""
    await _session(db, agent_id, session_id, actor.id)
    agent = await _agent(db, agent_id, actor.id)
    options = await session_model_options(db, agent)
    return api_response(data=[item.model_dump(mode="json") for item in options], is_pop=False)


@router.put("/{session_id}", summary="修改、归档或切换智能体会话模型")
async def update_session(
    agent_id: int,
    session_id: str,
    body: SessionUpdateIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """按版本更新空闲会话；切换模型创建新线程，保留同一会话的历史。"""
    session = await _session(db, agent_id, session_id, actor.id)
    if session.workspace_thread_id:
        raise CustomException(status_code=409, custom_code=10005, detail="工作区轮次由所属主对话管理")
    # 与提交接口按同一顺序锁定 Agent，避免切换检查后又插入旧线程运行。
    agent = await db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id).with_for_update().execution_options(populate_existing=True))
    if agent is None or not await can_use_agent(db, agent_id, actor.id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    changes = body.model_dump(exclude_unset=True, exclude={"expected_version"})
    if any(value is None for value in changes.values()):
        raise CustomException(status_code=400, custom_code=10006, detail="会话标题、归档状态和模型不能为空")
    if session.version != body.expected_version:
        raise session_model_conflict(SessionModelReason.VERSION, "会话版本已变化，请刷新后重试", version=session.version)
    if "model_id" in changes:
        await _ensure_idle(db, session)
        if session.archived or changes.get("archived") is True or agent.is_deleted != 0 or not agent.enabled:
            raise session_model_conflict(SessionModelReason.ARCHIVED, "会话已归档或智能体不可用，不能切换模型")
        current_model_id = await effective_session_model(db, session, agent)
        await validate_session_model(db, agent, body.model_id)
        if current_model_id != body.model_id:
            changes["thread_id"] = str(uuid4())
            audit(db, "session.model_changed", actor_id=actor.id, target_id=agent_id, subject=session_id)
    if changes.get("archived") is True:
        await _ensure_idle(db, session)
    if changes:
        result = await db.execute(
            update(AgentSession)
            .where(
                AgentSession.id == session_id,
                AgentSession.owner_id == actor.id,
                AgentSession.is_deleted == 0,
                AgentSession.version == body.expected_version,
            )
            .values(**changes, version=AgentSession.version + 1)
            .execution_options(synchronize_session=False),
        )
        if result.rowcount != 1:
            await db.rollback()
            raise session_model_conflict(SessionModelReason.VERSION, "会话版本已变化，请刷新后重试", version=session.version)
        audit(db, "session.updated", actor_id=actor.id, target_id=agent_id, subject=session_id)
        await db.commit()
        await db.refresh(session)
    return api_response(data=(await _session_out(db, session)).model_dump(mode="json"), datetime_format=False)


@router.delete("/{session_id}", summary="删除智能体会话")
async def delete_session(agent_id: int, session_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """无未结束 Run 时逻辑删除会话，保留历史 Run 以供审计。"""
    session = await _session(db, agent_id, session_id, actor.id)
    if session.workspace_thread_id:
        raise CustomException(status_code=409, custom_code=10005, detail="工作区轮次由所属主对话管理")
    await _lock_branch_source(db, session)
    if await db.scalar(select(AgentSession.id).where(AgentSession.source_session_id == session_id, AgentSession.is_deleted == 0).limit(1)) is not None:
        raise branch_conflict("此会话仍有分支引用，请先删除其分支或归档此会话")
    await _ensure_idle(db, session)
    result = await db.execute(
        update(AgentSession)
        .where(
            AgentSession.id == session_id,
            AgentSession.owner_id == actor.id,
            AgentSession.is_deleted == 0,
            AgentSession.version == session.version,
        )
        .values(is_deleted=1, archived=True, version=AgentSession.version + 1)
        .execution_options(synchronize_session=False),
    )
    if result.rowcount != 1:
        await db.rollback()
        raise CustomException(status_code=409, custom_code=10005, detail="会话版本已变化")
    audit(db, "session.deleted", actor_id=actor.id, target_id=agent_id, subject=session_id)
    await purge_session_memories(db, actor.id, session_id)
    await db.commit()
    return api_response(message="会话已删除")


async def save_run_attachments(db: AsyncSession, run_id: str, artifacts: list[Artifact], context_ids: set[str]) -> None:
    """按提交顺序保存用户消息的已授权附件。"""
    message_id = await db.scalar(select(AgentRunMessage.id).where(AgentRunMessage.run_id == run_id, AgentRunMessage.role == MessageRole.USER))
    db.add_all(
        [
            AgentMessageAttachment(
                message_id=message_id,
                artifact_id=item.id,
                position=position,
                filename=item.filename,
                media_type=item.media_type,
                byte_size=item.byte_size,
                included_in_context=item.id in context_ids,
            )
            for position, item in enumerate(artifacts)
        ],
    )


async def _check_context_files(artifacts: list[Artifact], context_ids: set[str], model: ModelCatalog) -> int:
    """在提交前复用完整文本提取预算；图片能力与格式分别核对。"""
    context = [item for item in artifacts if item.id in context_ids]
    images = [item for item in context if item.media_type in IMAGE_CONTEXT_MEDIA_TYPES]
    if any(item.media_type not in CONTEXT_MEDIA_TYPES | IMAGE_CONTEXT_MEDIA_TYPES for item in context):
        raise CustomException(status_code=400, custom_code=10006, detail="附件格式不能进入模型上下文")
    if images and ModelCapability.VISION not in (model.verified_capabilities or []):
        raise CustomException(status_code=409, custom_code=10005, detail="当前模型未验证视觉能力，请切换模型或取消图片上下文")
    if len(images) > 2:
        raise CustomException(status_code=400, custom_code=10006, detail="单轮最多读取两张图片")
    if sum(item.byte_size for item in context if item.media_type in {"text/plain", "text/markdown"}) > context_max_bytes():
        raise CustomException(status_code=413, custom_code=10005, detail=f"文本上下文附件超过 {context_max_bytes() / (1024 * 1024):g} MiB 限制")
    try:
        text = await asyncio.wait_for(build_attachment_context([item for item in context if item.media_type in CONTEXT_MEDIA_TYPES]), timeout=10)
    except (ValueError, TimeoutError) as exc:
        raise CustomException(
            status_code=400,
            custom_code=10006,
            detail=f"附件正文无法读取或超过 {context_max_bytes() / (1024 * 1024):g} MiB，请拆分文档或改用知识库",
        ) from exc
    return len((text or "").encode())


@router.post("/{session_id}/attachments/check", summary="检查本轮附件能否进入当前模型上下文")
async def check_attachments(
    agent_id: int,
    session_id: str,
    body: SessionAttachmentCheckIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """检查所有权、有效期、提取预算和视觉能力，不创建 Run 或调用模型。"""
    session = await _session(db, agent_id, session_id, actor.id)
    agent = await _agent(db, agent_id, actor.id)
    context_ids = set(body.context_artifact_ids)
    if len(context_ids) != len(body.context_artifact_ids) or not context_ids <= set(body.artifact_ids):
        raise CustomException(status_code=400, custom_code=10006, detail="上下文文件须属于消息附件且不可重复")
    model = await validate_session_model(db, agent, await effective_session_model(db, session, agent))
    items = await _uploaded_artifacts(db, actor.id, body.artifact_ids)
    size = await _check_context_files(items, context_ids, model)
    return api_response(
        data={
            "valid": True,
            "context_bytes": size,
            "max_context_bytes": context_max_bytes(),
        },
    )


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
) -> AgentRun:
    """同事务保存 AG-UI 提交的配置快照、用户消息、Run 和调度意图。"""
    owner_id = actor.id
    session = await _session(db, agent_id, session_id, owner_id)
    context_ids = set(body.context_artifact_ids)
    if len(context_ids) != len(body.context_artifact_ids) or not context_ids <= set(body.artifact_ids):
        raise CustomException(status_code=400, custom_code=10006, detail="模型上下文附件必须是未重复的消息附件")
    existing = await _matching_retry(db, owner_id, session_id, body)
    if existing is not None:
        return existing
    agent = await db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id).with_for_update().execution_options(populate_existing=True))
    if agent is None or not await can_use_agent(db, agent_id, owner_id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    if session.archived or agent.is_deleted != 0 or not agent.enabled:
        raise CustomException(status_code=409, custom_code=10005, detail="会话或智能体不可用")
    await _ensure_idle(db, session)
    if body.expected_session_version is not None and session.version != body.expected_session_version:
        raise session_model_conflict(SessionModelReason.VERSION, "会话版本已变化，请刷新后重试", version=session.version)
    model_id = await effective_session_model(db, session, agent)
    if body.model_id is not None and body.model_id != model_id:
        raise session_model_conflict(SessionModelReason.SELECTION, "会话模型已变化，请刷新后重试", version=session.version)
    model = await validate_session_model(db, agent, model_id)
    _check_cost_pricing(model, agent.max_estimated_cost)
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
    artifacts = await _uploaded_artifacts(db, owner_id, body.artifact_ids)
    if artifacts:
        await _check_context_files(artifacts, context_ids, model)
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
        run = await create_run(db, owner_id, **options)
        run.ag_ui_run_id = protocol_run_id
        if protocol_user_message_id is not None:
            user_message = await db.scalar(select(AgentRunMessage).where(AgentRunMessage.run_id == run.id, AgentRunMessage.role == MessageRole.USER))
            user_message.ag_ui_message_id = protocol_user_message_id
        await snapshot_run_skills(db, run.id, agent_id, owner_id)
        await snapshot_run_tools(db, run.id, agent_id, owner_id)
        await snapshot_run_knowledge(db, run.id, agent_id, owner_id)
        if artifacts:
            await save_run_attachments(db, run.id, artifacts, context_ids)
        if commit:
            await db.commit()
        else:
            await db.flush()
    except (IntegrityError, RunConflictError, ValueError):
        if not commit:
            raise
        await db.rollback()
        existing = await _matching_retry(db, owner_id, session_id, body)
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


@router.get("/{session_id}/runs", summary="分页查询会话运行")
async def list_session_runs(
    agent_id: int,
    session_id: str,
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """供刷新和会话切换后找回已有 Run 及其状态。"""
    await _session(db, agent_id, session_id, actor.id)
    conditions = (AgentRun.owner_id == actor.id, AgentRun.agent_id == agent_id, AgentRun.session_id == session_id)
    total = await db.scalar(select(func.count()).select_from(AgentRun).where(*conditions))
    runs = (
        await db.scalars(
            select(AgentRun).where(*conditions).order_by(AgentRun.create_time.desc(), AgentRun.id.desc()).offset((page - 1) * page_size).limit(page_size),
        )
    ).all()
    result = SessionRunPageOut(items=[RunOut.model_validate(run) for run in runs], total=total or 0, page=page, page_size=page_size)
    return api_response(data=result.model_dump(mode="json"), datetime_format=False)


@router.get("/{session_id}/metrics", summary="查询整个会话累计耗时与用量")
async def get_session_metrics(agent_id: int, session_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """复核会话和 Agent 当前权限后汇总所有轮次，包含失败、取消和进行中的轮次。"""
    await _session(db, agent_id, session_id, actor.id)
    result = await load_session_metrics(db, actor.id, agent_id, session_id)
    response = api_response(data=result.model_dump(mode="json"), datetime_format=False)
    response.headers["Cache-Control"] = "no-store"
    return response


async def load_session_message_details(db: AsyncSession, agent_id: int, session_id: str, owner_id: int) -> dict:
    """为协议消息补充授权后的文件、模型和交付信息，不另行提供正文历史。"""
    statement = (
        select(AgentRunMessage)
        .join(AgentRun, AgentRun.id == AgentRunMessage.run_id)
        .where(
            AgentRun.owner_id == owner_id,
            AgentRun.agent_id == agent_id,
            AgentRun.session_id == session_id,
            AgentRunMessage.owner_id == owner_id,
        )
        .order_by(AgentRunMessage.id)
    )
    messages = (await db.scalars(statement)).all()
    by_message = await load_message_attachments(db, owner_id, [item.id for item in messages])
    by_artifact = await load_message_artifacts(db, owner_id, messages)
    calls = await load_run_calls(db, owner_id, list({item.run_id for item in messages}))
    presentation = await load_run_presentation(db, owner_id, list({item.run_id for item in messages}))
    model_rows = await db.execute(
        select(AgentRun.id, AgentRun.model_id, ModelCatalog.display_name, ProviderConnection.name)
        .outerjoin(ModelCatalog, ModelCatalog.id == AgentRun.model_id)
        .outerjoin(ProviderConnection, ProviderConnection.id == ModelCatalog.provider_id)
        .where(AgentRun.id.in_({item.run_id for item in messages})),
    )
    model_labels = {row.id: row for row in model_rows}
    result = {}
    for item in messages:
        data = SessionMessageOut.model_validate(item).model_dump(mode="json")
        label = model_labels.get(item.run_id)
        data["model_id"] = label.model_id if label else None
        data["model_name"] = label.display_name if label else None
        data["provider_name"] = label.name if label else None
        data["attachments"] = by_message.get(item.id, [])
        data["artifacts"] = by_artifact.get(item.id, [])
        data["calls"] = [call.model_dump(mode="json") for call in calls.get(item.run_id, [])]
        data.update(presentation.get(item.run_id, {}))
        data.pop("content")
        data.pop("role")
        result[item.ag_ui_message_id or str(item.id)] = data
    return result
