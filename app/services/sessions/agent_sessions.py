# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:55:50
# @Author  : yangyuexiong
# @File    : agent_sessions.py

"""Agent 会话的生命周期、分支和分页读取。"""

from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import BaseConfig, get_config
from app.core.session_settings import SessionPreflightSettings
from app.core.custom_exception import CustomException
from app.core.enums import SessionModelReason
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.sessions.agent_session import AgentSession
from app.schemas.sessions.agent_session import SessionAttachmentCheckIn, SessionOut, SessionPageOut, SessionRunPageOut, SessionUpdateIn
from app.schemas.runs.run import RunOut
from app.services.agents.agent_access import can_use_agent
from app.services.identity.identity import audit
from app.services.artifacts.message_attachments import check_context_files, context_max_bytes, load_submission_artifacts
from app.services.memory.personal_memory import purge_session_memories
from app.services.runs.runtime_checkpoint import CheckpointSettings
from app.services.sessions.session_approval import revoke_session_grants, session_policy_output
from app.services.sessions.session_branches import branch_conflict, branch_history, read_replay_attachment
from app.services.sessions.session_models import check_cost_pricing, effective_session_model, session_model_conflict, validate_session_model
from app.services.sessions.session_preflight import check_session_request
from app.services.sessions.session_runs import ensure_session_idle, require_agent_session, require_session_agent


async def session_output(db: AsyncSession, session: AgentSession) -> SessionOut:
    """为迁移前遗留空值返回有效模型，不在只读接口中修改会话。"""
    data = {name: getattr(session, name) for name in SessionOut.model_fields if name != "approval_policy"}
    data["approval_policy"] = session_policy_output(session)
    result = SessionOut.model_validate(data)
    if result.model_id is None:
        agent = await db.get(AgentConfig, session.agent_id)
        result.model_id = await effective_session_model(db, session, agent)
    return result


async def revoke_agent_session_grants(db: AsyncSession, agent_id: int, session_id: str, owner_id: int, expected_version: int, tool_id: int | None) -> dict:
    """使用独立策略版本防止并发撤销覆盖新授权，后续调用执行前会重新核验。"""
    session = await require_agent_session(db, agent_id, session_id, owner_id)
    await revoke_session_grants(db, session, expected_version, tool_id)
    await db.commit()
    return session_policy_output(session)


async def create_agent_session(db: AsyncSession, agent_id: int, owner_id: int, title: str) -> AgentSession:
    """为当前用户的已启用 Agent 创建独立检查点线程。"""
    agent = await db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id).with_for_update().execution_options(populate_existing=True))
    if agent is None or not await can_use_agent(db, agent_id, owner_id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    if agent.is_deleted != 0 or not agent.enabled:
        raise CustomException(status_code=409, custom_code=10005, detail="智能体不可用")
    session = AgentSession(
        id=str(uuid4()),
        owner_id=owner_id,
        agent_id=agent_id,
        thread_id=str(uuid4()),
        model_id=agent.default_model_id,
        title=title,
        archived=False,
        version=1,
        is_deleted=0,
        status=1,
    )
    db.add(session)
    audit(db, "session.created", actor_id=owner_id, target_id=agent_id, subject=session.id)
    await db.commit()
    await db.refresh(session)
    return session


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


async def create_agent_session_branch(
    db: AsyncSession,
    agent_id: int,
    session_id: str,
    run_id: str,
    owner_id: int,
    branch_id: str,
    replay_artifact_id: str | None = None,
    *,
    config: BaseConfig | None = None,
) -> tuple[AgentSession, bool]:
    """按客户端分支 ID 幂等创建新会话，固定来源与可公开的完整问答。"""
    source = await require_agent_session(db, agent_id, session_id, owner_id)
    run = await db.get(AgentRun, run_id)
    if run is None or (run.owner_id, run.agent_id, run.session_id) != (owner_id, agent_id, session_id):
        raise CustomException(status_code=404, custom_code=10002, detail="来源运行不存在")
    await _lock_branch_source(db, source)
    existing = await db.get(AgentSession, branch_id, with_for_update=True)
    if existing is not None:
        if (existing.owner_id, existing.source_session_id, existing.source_run_id, existing.is_deleted) != (owner_id, session_id, run_id, 0):
            raise branch_conflict("分支创建标识已被使用")
        if (existing.replayed_attachment or {}).get("artifact_id") != replay_artifact_id:
            raise branch_conflict("分支创建标识已用于不同的重演选择")
        return existing, False
    agent = await db.get(AgentConfig, agent_id, with_for_update=True, populate_existing=True)
    if agent is None or agent.is_deleted != 0 or not agent.enabled or not await can_use_agent(db, agent_id, owner_id):
        raise branch_conflict("来源智能体已不可用")
    if run.agent_config_version != agent.version or run.model_id is None:
        raise branch_conflict("来源运行的智能体配置版本已失效")
    model = await validate_session_model(db, agent, run.model_id)
    config = config if config is not None else get_config()
    attachment, replay = (None, None)
    if replay_artifact_id:
        attachment, replay = await read_replay_attachment(db, run, replay_artifact_id, max_bytes=config.ATTACHMENT_CONTEXT_MAX_BYTES)
    history = await branch_history(
        db,
        source,
        run,
        checkpoint_path=config.CHECKPOINT_SQLITE_PATH,
        checkpoint=CheckpointSettings.capture(config),
        attachment=attachment,
    )
    if replay is not None:
        check_cost_pricing(model, run.max_estimated_cost)
        await check_session_request(
            db,
            run,
            model,
            history[-2]["content"],
            allow_paging=False,
            settings=SessionPreflightSettings.capture(config),
        )
    branch = AgentSession(
        id=branch_id,
        thread_id=str(uuid4()),
        agent_id=agent_id,
        owner_id=owner_id,
        model_id=run.model_id,
        title=f"{source.title[:123]} · 分支",
        source_session_id=session_id,
        source_checkpoint_id=run.checkpoint_id,
        source_run_id=run.id,
        branch_messages=history,
        replayed_attachment=replay,
    )
    db.add(branch)
    audit(db, "session.attachment_replayed" if replay is not None else "session.branched", actor_id=owner_id, target_id=agent_id, subject=branch_id)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise branch_conflict("分支创建标识已被使用") from None
    await db.refresh(branch)
    return branch, True


async def list_agent_sessions(
    db: AsyncSession,
    agent_id: int,
    owner_id: int,
    page: int,
    page_size: int,
    archived: bool | None,
    search: str | None,
) -> SessionPageOut:
    """仅返回当前用户在指定 Agent 下的可见会话。"""
    await require_session_agent(db, agent_id, owner_id)
    conditions = [
        AgentSession.owner_id == owner_id,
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
    return SessionPageOut(items=[await session_output(db, item) for item in items], total=total or 0, page=page, page_size=page_size)


async def update_agent_session(db: AsyncSession, agent_id: int, session_id: str, owner_id: int, body: SessionUpdateIn) -> AgentSession:
    """按版本更新空闲会话；切换模型创建新线程，保留同一会话的历史。"""
    session = await require_agent_session(db, agent_id, session_id, owner_id)
    if session.workspace_thread_id:
        raise CustomException(status_code=409, custom_code=10005, detail="工作区轮次由所属主对话管理")
    # 与提交接口按同一顺序锁定 Agent，避免切换检查后又插入旧线程运行。
    agent = await db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id).with_for_update().execution_options(populate_existing=True))
    if agent is None or not await can_use_agent(db, agent_id, owner_id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    changes = body.model_dump(exclude_unset=True, exclude={"expected_version"})
    if any(value is None for value in changes.values()):
        raise CustomException(status_code=400, custom_code=10006, detail="会话标题、归档状态和模型不能为空")
    if session.version != body.expected_version:
        raise session_model_conflict(SessionModelReason.VERSION, "会话版本已变化，请刷新后重试", version=session.version)
    if "model_id" in changes:
        await ensure_session_idle(db, session)
        if session.archived or changes.get("archived") is True or agent.is_deleted != 0 or not agent.enabled:
            raise session_model_conflict(SessionModelReason.ARCHIVED, "会话已归档或智能体不可用，不能切换模型")
        current_model_id = await effective_session_model(db, session, agent)
        await validate_session_model(db, agent, body.model_id)
        if current_model_id != body.model_id:
            changes["thread_id"] = str(uuid4())
            audit(db, "session.model_changed", actor_id=owner_id, target_id=agent_id, subject=session_id)
    if changes.get("archived") is True:
        await ensure_session_idle(db, session)
    if changes:
        result = await db.execute(
            update(AgentSession)
            .where(
                AgentSession.id == session_id,
                AgentSession.owner_id == owner_id,
                AgentSession.is_deleted == 0,
                AgentSession.version == body.expected_version,
            )
            .values(**changes, version=AgentSession.version + 1)
            .execution_options(synchronize_session=False),
        )
        if result.rowcount != 1:
            await db.rollback()
            raise session_model_conflict(SessionModelReason.VERSION, "会话版本已变化，请刷新后重试", version=session.version)
        audit(db, "session.updated", actor_id=owner_id, target_id=agent_id, subject=session_id)
        await db.commit()
        await db.refresh(session)
    return session


async def delete_agent_session(db: AsyncSession, agent_id: int, session_id: str, owner_id: int) -> None:
    """无未结束 Run 时逻辑删除会话，保留历史 Run 以供审计。"""
    session = await require_agent_session(db, agent_id, session_id, owner_id)
    if session.workspace_thread_id:
        raise CustomException(status_code=409, custom_code=10005, detail="工作区轮次由所属主对话管理")
    await _lock_branch_source(db, session)
    if await db.scalar(select(AgentSession.id).where(AgentSession.source_session_id == session_id, AgentSession.is_deleted == 0).limit(1)) is not None:
        raise branch_conflict("此会话仍有分支引用，请先删除其分支或归档此会话")
    await ensure_session_idle(db, session)
    result = await db.execute(
        update(AgentSession)
        .where(
            AgentSession.id == session_id,
            AgentSession.owner_id == owner_id,
            AgentSession.is_deleted == 0,
            AgentSession.version == session.version,
        )
        .values(is_deleted=1, archived=True, version=AgentSession.version + 1)
        .execution_options(synchronize_session=False),
    )
    if result.rowcount != 1:
        await db.rollback()
        raise CustomException(status_code=409, custom_code=10005, detail="会话版本已变化")
    audit(db, "session.deleted", actor_id=owner_id, target_id=agent_id, subject=session_id)
    await purge_session_memories(db, owner_id, session_id)
    await db.commit()


async def check_session_attachments(
    db: AsyncSession,
    agent_id: int,
    session_id: str,
    owner_id: int,
    body: SessionAttachmentCheckIn,
    *,
    max_bytes: int | None = None,
) -> dict:
    """检查所有权、有效期、提取预算和视觉能力，不创建 Run 或调用模型。"""
    session = await require_agent_session(db, agent_id, session_id, owner_id)
    agent = await require_session_agent(db, agent_id, owner_id)
    context_ids = set(body.context_artifact_ids)
    if len(context_ids) != len(body.context_artifact_ids) or not context_ids <= set(body.artifact_ids):
        raise CustomException(status_code=400, custom_code=10006, detail="上下文文件须属于消息附件且不可重复")
    model = await validate_session_model(db, agent, await effective_session_model(db, session, agent))
    items = await load_submission_artifacts(db, owner_id, body.artifact_ids)
    max_bytes = max_bytes if max_bytes is not None else context_max_bytes()
    size = await check_context_files(items, context_ids, model, max_bytes=max_bytes)
    return {
        "valid": True,
        "context_bytes": size,
        "max_context_bytes": max_bytes,
    }


async def list_agent_session_runs(db: AsyncSession, agent_id: int, session_id: str, owner_id: int, page: int, page_size: int) -> SessionRunPageOut:
    """供刷新和会话切换后找回已有 Run 及其状态。"""
    await require_agent_session(db, agent_id, session_id, owner_id)
    conditions = (AgentRun.owner_id == owner_id, AgentRun.agent_id == agent_id, AgentRun.session_id == session_id)
    total = await db.scalar(select(func.count()).select_from(AgentRun).where(*conditions))
    runs = (
        await db.scalars(
            select(AgentRun).where(*conditions).order_by(AgentRun.create_time.desc(), AgentRun.id.desc()).offset((page - 1) * page_size).limit(page_size),
        )
    ).all()
    return SessionRunPageOut(items=[RunOut.model_validate(run) for run in runs], total=total or 0, page=page, page_size=page_size)
