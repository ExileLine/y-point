# -*- coding: utf-8 -*-
# @Time    : 2026-10-26 11:00:31
# @Author  : yangyuexiong
# @File    : agents.py

"""当前用户的私有 Agent 配置管理。"""


from fastapi import APIRouter, Depends, Query
from pydantic import ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.schemas.runtime_limits import RuntimeLimitsOut
from app.schemas.mcp_connection import AgentToolUpgradeIn
from app.services.artifact_store import MAX_FILES
from app.core.enums import ModelCapability, McpOperationKind
from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.models.admin import Admin
from app.models.mcp_connection import AgentMcpTool
from app.services.agent_mcp import connection_bindings, connection_selection_output, validate_binding_versions, validate_connection_selection, binding_conflict
from app.models.agent_config import AgentConfig
from app.models.agent_run import AgentRun
from app.models.agent_revision import AgentRevision
from app.models.agent_share import AgentShare
from app.models.skill import AgentSkill
from app.models.tool import AgentTool, UserTool
from app.models.model_catalog import ModelCatalog
from app.schemas.agent import AgentCreateIn, AgentOut, AgentPageOut, AgentRestoreIn, AgentShareIn, AgentShareOut, AgentUpdateIn, SharedAgentOut
from app.services.session_models import check_cost_pricing, require_available_text_model
from app.services.agent_access import can_use_agent, require_owned_agent
from app.services.identity import audit
from app.services.run_manager import TERMINAL_STATES, request_cancel
from app.services.skill_access import selected_skills
from app.services.skills import agent_skill_rows
from app.services.skill_package_runtime import check_agent_dependencies
from app.services.user_tools import agent_tool_rows, selected_tools
from app.services.prompt_history import prompt_record
from app.services.agent_revisions import save_agent_revision


from app.models.knowledge import AgentKnowledgeBase
from app.services.knowledge import agent_knowledge_ids, selected_knowledge_bases
from app.services.mcp_sync import agent_upgrade_preview, apply_agent_upgrades, replay_operation

router = APIRouter(prefix="/agents", tags=["agents"])


@router.get("/runtime-limits", summary="查询附件限额及运行参数默认值")
async def runtime_limits(_admin: Admin = Depends(get_current_admin)):
    """仅向已登录用户返回页面所需的业务限额，不公开环境配置或密钥。"""
    config = get_config()
    limits = RuntimeLimitsOut(
        upload_max_bytes=config.ARTIFACT_UPLOAD_MAX_BYTES,
        context_max_bytes=config.ATTACHMENT_CONTEXT_MAX_BYTES,
        max_files=MAX_FILES,
        recursion_limit=config.RUNTIME_RECURSION_LIMIT,
        mcp_connect_timeout_seconds=config.MCP_CONNECT_TIMEOUT_SECONDS,
        mcp_discovery_timeout_seconds=config.MCP_DISCOVERY_TIMEOUT_SECONDS,
        mcp_call_timeout_seconds=config.MCP_CALL_TIMEOUT_SECONDS,
        knowledge_search_timeout_seconds=config.KNOWLEDGE_SEARCH_TIMEOUT_SECONDS,
        knowledge_embedding_timeout_seconds=config.KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS,
        script_execution_timeout_seconds=config.SCRIPT_EXECUTION_TIMEOUT_SECONDS,
        script_test_timeout_seconds=config.SCRIPT_TEST_TIMEOUT_SECONDS,
        default_model_timeout_seconds=config.AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS,
        max_model_timeout_seconds=config.AGENT_MAX_MODEL_TIMEOUT_SECONDS,
        default_tool_timeout_seconds=config.AGENT_DEFAULT_TOOL_TIMEOUT_SECONDS,
        max_tool_timeout_seconds=config.AGENT_MAX_TOOL_TIMEOUT_SECONDS,
        default_max_output_tokens=config.AGENT_DEFAULT_MAX_OUTPUT_TOKENS,
        max_output_tokens=config.AGENT_MAX_OUTPUT_TOKENS,
    )
    return api_response(data=limits.model_dump())


async def _agent_data(db: AsyncSession, agent: AgentConfig) -> dict:
    """输出配置与明确固定的 Skill 关联。"""
    data = AgentOut.model_validate(agent).model_dump(mode="json")
    data["skill_ids"] = [row.skill_id for row in await agent_skill_rows(db, agent.id)]
    data["tool_ids"] = [row.tool_id for row in await agent_tool_rows(db, agent.id, direct_only=True)]
    data["mcp_connections"] = await connection_selection_output(db, agent.id)
    data["knowledge_base_ids"] = await agent_knowledge_ids(db, agent.id)
    return data


def _shared_data(agent: AgentConfig) -> dict:
    """仅输出共享智能体可向获授权用户公开的安全资料。"""
    return SharedAgentOut.model_validate(
        {
            "id": agent.id,
            "owner_id": agent.owner_id,
            "name": agent.name,
            "description": agent.description,
            "icon": agent.icon,
            "welcome_message": agent.welcome_message,
            "enabled": agent.enabled,
        },
    ).model_dump(
        mode="json",
    )


@router.post("", summary="创建私有智能体")
async def create_agent(body: AgentCreateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """验证默认模型后保存当前用户的私有 Agent 配置。"""
    model = await require_available_text_model(db, body.default_model_id, body.max_output_tokens, body.thinking_mode)
    check_cost_pricing(model, body.max_estimated_cost)
    skills = await selected_skills(db, body.skill_ids, actor.id, lock=True)
    tools = await selected_tools(db, body.tool_ids, actor.id)
    grouped = await validate_connection_selection(db, [group.model_dump() for group in body.mcp_connections], actor.id)
    validate_binding_versions({tool.id: tool.current_version for tool in tools}, grouped)
    grouped_tools = list(await db.scalars(select(UserTool).where(UserTool.id.in_([row["tool_id"] for row in grouped]))))
    await check_agent_dependencies(db, skills, list({tool.id: tool for tool in tools + grouped_tools}.values()))
    knowledge = await selected_knowledge_bases(db, body.knowledge_base_ids, actor.id)
    if (tools or grouped or knowledge) and ModelCapability.TOOLS not in (model.verified_capabilities or []):
        raise CustomException(status_code=409, custom_code=10005, detail="默认模型尚未通过工具调用能力验证")
    agent = AgentConfig(
        owner_id=actor.id, **body.model_dump(exclude={"skill_ids", "tool_ids", "mcp_connections", "knowledge_base_ids"}), version=1, is_deleted=0, status=1
    )
    db.add(agent)
    await db.flush()
    db.add(prompt_record(agent.id, agent.prompt_version, agent.system_prompt, actor.id))
    db.add_all([AgentSkill(agent_id=agent.id, skill_id=item.id, skill_version=item.current_version, is_deleted=0, status=1) for item in skills])
    db.add_all([AgentTool(agent_id=agent.id, tool_id=item.id, tool_version=item.current_version, is_deleted=0, status=1) for item in tools])
    db.add_all([AgentMcpTool(agent_id=agent.id, **row, is_deleted=0, status=1) for row in grouped])
    db.add_all([AgentKnowledgeBase(agent_id=agent.id, knowledge_base_id=item.id) for item in knowledge])
    await save_agent_revision(db, agent, actor.id)
    audit(db, "agent.created", actor_id=actor.id, target_id=agent.id)
    await db.commit()
    await db.refresh(agent)
    return api_response(http_code=201, code=201, data=await _agent_data(db, agent), datetime_format=False)


@router.get("", summary="分页查询我的智能体")
async def list_agents(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅分页展示当前用户未删除的 Agent 配置。"""
    condition = (AgentConfig.owner_id == actor.id, AgentConfig.is_deleted == 0)
    total = await db.scalar(select(func.count()).select_from(AgentConfig).where(*condition))
    items = (await db.scalars(select(AgentConfig).where(*condition).order_by(AgentConfig.id.desc()).offset((page - 1) * page_size).limit(page_size))).all()
    result = AgentPageOut(items=[AgentOut.model_validate(item) for item in items], total=total or 0, page=page, page_size=page_size)
    data = result.model_dump(mode="json")
    data["items"] = [await _agent_data(db, item) for item in items]
    return api_response(data=data, datetime_format=False)


@router.get("/shared", summary="查询共享给我的智能体")
async def list_shared_agents(actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """列出显式共享给当前用户且未删除的智能体安全资料。"""
    agents = (
        await db.scalars(
            select(AgentConfig)
            .join(AgentShare, AgentShare.agent_id == AgentConfig.id)
            .where(AgentShare.user_id == actor.id, AgentConfig.is_deleted == 0)
            .order_by(AgentConfig.id.desc()),
        )
    ).all()
    return api_response(data=[_shared_data(agent) for agent in agents], is_pop=False)


@router.get("/shared/{agent_id}", summary="查询共享智能体资料")
async def get_shared_agent(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """复核当前用户的使用授权后读取共享智能体安全资料。"""
    agent = await db.get(AgentConfig, agent_id)
    if agent is None or agent.owner_id == actor.id or not await can_use_agent(db, agent_id, actor.id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    return api_response(data=_shared_data(agent), datetime_format=False)


@router.get("/share-targets", summary="搜索可共享的用户")
async def search_share_targets(
    query: str = Query(min_length=2, max_length=64),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅按用户名搜索有效用户，不公开个人资料。"""
    term = query.strip().lower()
    if len(term) < 2:
        return api_response(data=[], is_pop=False)
    users = (
        await db.scalars(
            select(Admin)
            .where(
                Admin.id != actor.id,
                Admin.status == 1,
                Admin.is_deleted == 0,
                Admin.username.is_not(None),
                func.lower(Admin.username).startswith(term, autoescape=True),
            )
            .order_by(Admin.username)
            .limit(20),
        )
    ).all()
    return api_response(data=[AgentShareOut(user_id=user.id, username=user.username).model_dump() for user in users], is_pop=False)


@router.get("/{agent_id}", summary="查询我的智能体详情")
async def get_agent(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """读取当前用户的指定 Agent 配置。"""
    agent = await require_owned_agent(db, agent_id, actor.id)
    return api_response(data=await _agent_data(db, agent), datetime_format=False)


@router.get("/{agent_id}/shares", summary="查询智能体指定用户授权")
async def list_agent_shares(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """向智能体所有者列出显式获授权的用户。"""
    await require_owned_agent(db, agent_id, actor.id)
    rows = (
        (await db.execute(select(Admin).join(AgentShare, AgentShare.user_id == Admin.id).where(AgentShare.agent_id == agent_id).order_by(Admin.id)))
        .scalars()
        .all()
    )
    return api_response(data=[AgentShareOut(user_id=user.id, username=user.username).model_dump() for user in rows], is_pop=False)


@router.post("/{agent_id}/shares", summary="授权指定用户使用智能体")
async def grant_agent_share(agent_id: int, body: AgentShareIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """校验所有权和目标用户状态，幂等授予智能体使用权限并记录审计。"""
    await require_owned_agent(db, agent_id, actor.id)
    locked_agent = await db.scalar(
        select(AgentConfig).where(AgentConfig.id == agent_id, AgentConfig.owner_id == actor.id, AgentConfig.is_deleted == 0).with_for_update(),
    )
    if locked_agent is None:
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    user = await db.get(Admin, body.user_id)
    if user is None or user.id == actor.id or user.status != 1 or user.is_deleted != 0:
        raise CustomException(status_code=404, custom_code=10002, detail="用户不存在或不可共享")
    recipient_id, recipient_name = user.id, user.username
    if not await can_use_agent(db, agent_id, recipient_id):
        db.add(AgentShare(agent_id=agent_id, user_id=recipient_id, is_deleted=0, status=1))
        audit(db, "agent.shared", actor_id=actor.id, target_id=recipient_id, subject=str(agent_id))
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            if not await can_use_agent(db, agent_id, recipient_id):
                raise CustomException(status_code=409, custom_code=10005, detail="授权状态已变化") from None
    return api_response(data=AgentShareOut(user_id=recipient_id, username=recipient_name).model_dump())


@router.delete("/{agent_id}/shares/{user_id}", summary="撤销指定用户的智能体授权")
async def revoke_agent_share(agent_id: int, user_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """撤销指定用户的智能体使用权限，并请求取消其未结束运行。"""
    await require_owned_agent(db, agent_id, actor.id)
    await db.scalar(select(AgentConfig.id).where(AgentConfig.id == agent_id).with_for_update())
    removed = await db.execute(delete(AgentShare).where(AgentShare.agent_id == agent_id, AgentShare.user_id == user_id))
    if removed.rowcount == 0:
        raise CustomException(status_code=404, custom_code=10002, detail="授权不存在")
    active_ids = (
        await db.scalars(select(AgentRun.id).where(AgentRun.agent_id == agent_id, AgentRun.owner_id == user_id, AgentRun.state.not_in(TERMINAL_STATES)))
    ).all()
    for run_id in active_ids:
        await request_cancel(db, run_id, user_id)
    audit(db, "agent.share_revoked", actor_id=actor.id, target_id=user_id, subject=str(agent_id))
    await db.commit()
    return api_response(message="授权已撤销")


@router.put("/{agent_id}", summary="修改我的智能体")
async def update_agent(agent_id: int, body: AgentUpdateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """使用期望版本原子更新配置，避免覆盖其他请求的编辑。"""
    return await _save_agent(agent_id, body, actor, db)


async def _save_agent(
    agent_id: int,
    body: AgentUpdateIn,
    actor: Admin,
    db: AsyncSession,
    restored: AgentRevision | None = None,
):
    """在统一的授权和并发校验下保存编辑或恢复历史配置。"""
    agent = await require_owned_agent(db, agent_id, actor.id)
    if agent.version != body.expected_version:
        raise CustomException(status_code=409, custom_code=10005, detail="智能体配置版本已变化")
    changes = body.model_dump(exclude_unset=True, exclude={"expected_version"})
    requested_knowledge_ids = changes.pop("knowledge_base_ids", None)
    knowledge = await selected_knowledge_bases(db, requested_knowledge_ids, actor.id) if requested_knowledge_ids is not None else None
    if requested_knowledge_ids is None and "knowledge_base_ids" in body.model_fields_set:
        raise CustomException(status_code=400, custom_code=10005, detail="知识库列表不能为空")
    requested_skill_ids = changes.pop("skill_ids", None)
    selected = await selected_skills(db, requested_skill_ids, actor.id, lock=True) if requested_skill_ids is not None else None
    if selected is not None:
        selected = [
            AgentSkill(
                agent_id=agent_id,
                skill_id=item.id,
                skill_version=item.current_version if restored is None else restored.config["skill_versions"][str(item.id)],
                is_deleted=0,
                status=1,
            )
            for item in selected
        ]
    requested_groups = changes.pop("mcp_connections", None)
    if requested_groups is None and "mcp_connections" in body.model_fields_set:
        raise CustomException(status_code=400, custom_code=10005, detail="连接选择不能为 null，请用空列表清除")
    existing_groups = await connection_bindings(db, agent_id)
    grouped = (
        await validate_connection_selection(db, requested_groups, actor.id, existing=existing_groups if restored is None else None)
        if requested_groups is not None
        else None
    )
    requested_tool_ids = changes.pop("tool_ids", None)
    restored_tools = {int(key): value for key, value in restored.config["tool_versions"].items()} if restored is not None else None
    selected_user_tools = (
        await selected_tools(db, requested_tool_ids, actor.id, versions=restored_tools) if requested_tool_ids is not None else None
    )
    if requested_skill_ids is None and "skill_ids" in body.model_fields_set:
        raise CustomException(status_code=400, custom_code=10005, detail="Skill 列表不能为空")
    if requested_tool_ids is None and "tool_ids" in body.model_fields_set:
        raise CustomException(status_code=400, custom_code=10005, detail="Tool 列表不能为空")
    required = {
        "name",
        "system_prompt",
        "default_model_id",
        "temperature",
        "thinking_mode",
        "knowledge_mode",
        "tool_timeout_seconds",
        "enabled",
    }
    if any(changes.get(name) is None for name in required & changes.keys()):
        raise CustomException(status_code=400, custom_code=10005, detail="必填配置不能为空")
    if {"default_model_id", "max_output_tokens", "thinking_mode", "max_estimated_cost"} & changes.keys() or changes.get("enabled") is True:
        model = await require_available_text_model(
            db,
            changes.get("default_model_id", agent.default_model_id),
            changes.get("max_output_tokens", agent.max_output_tokens),
            changes.get("thinking_mode", agent.thinking_mode),
        )
        check_cost_pricing(model, changes.get("max_estimated_cost", agent.max_estimated_cost))
    pinned_direct = {row.tool_id: row.tool_version for row in await agent_tool_rows(db, agent_id, direct_only=True)}
    pinned_all = {row.tool_id: row.tool_version for row in await agent_tool_rows(db, agent_id)}
    direct_versions = (
        {item.id: pinned_all.get(item.id, item.current_version) for item in selected_user_tools} if selected_user_tools is not None else pinned_direct
    )
    if restored_tools is not None:
        direct_versions = restored_tools
    if grouped is not None and restored is None:
        for row in grouped:
            if row["tool_id"] in pinned_all and pinned_all[row["tool_id"]] != row["tool_version"]:
                raise binding_conflict(row["tool_id"])
    selected_groups = grouped if grouped is not None else existing_groups
    validate_binding_versions(direct_versions, selected_groups)
    linked_ids = set(direct_versions) | {row["tool_id"] if isinstance(row, dict) else row.tool_id for row in selected_groups}
    linked_tools = list(await db.scalars(select(UserTool).where(UserTool.id.in_(linked_ids))))
    linked_skills = selected if selected is not None else await agent_skill_rows(db, agent_id)
    await check_agent_dependencies(db, linked_skills, linked_tools)
    linked_knowledge = knowledge if knowledge is not None else await agent_knowledge_ids(db, agent_id)
    if linked_tools or linked_knowledge:
        current_model = await db.get(ModelCatalog, changes.get("default_model_id", agent.default_model_id))
        if current_model is None or ModelCapability.TOOLS not in (current_model.verified_capabilities or []):
            raise CustomException(status_code=409, custom_code=10005, detail="默认模型尚未通过工具调用能力验证")
    if changes or selected is not None or selected_user_tools is not None or grouped is not None or knowledge is not None:
        prompt_changed = "system_prompt" in changes and changes["system_prompt"] != agent.system_prompt
        if prompt_changed:
            changes["prompt_version"] = agent.prompt_version + 1
        result = await db.execute(
            update(AgentConfig)
            .where(
                AgentConfig.id == agent_id,
                AgentConfig.owner_id == actor.id,
                AgentConfig.is_deleted == 0,
                AgentConfig.version == body.expected_version,
            )
            .values(**changes, version=AgentConfig.version + 1)
            .execution_options(synchronize_session=False),
        )
        if result.rowcount != 1:
            await db.rollback()
            raise CustomException(status_code=409, custom_code=10005, detail="智能体配置版本已变化")
        if prompt_changed:
            db.add(prompt_record(agent.id, changes["prompt_version"], changes["system_prompt"], actor.id))
        if selected is not None:
            await db.execute(delete(AgentSkill).where(AgentSkill.agent_id == agent_id))
            db.add_all(selected)
        if selected_user_tools is not None:
            # 保留仍被选择的固定版本；升级须通过显式差异确认入口。
            await db.execute(delete(AgentTool).where(AgentTool.agent_id == agent_id))
            db.add_all(
                [
                    AgentTool(agent_id=agent_id, tool_id=item.id, tool_version=direct_versions[item.id], is_deleted=0, status=1)
                    for item in selected_user_tools
                ],
            )
        if grouped is not None:
            await db.execute(delete(AgentMcpTool).where(AgentMcpTool.agent_id == agent_id))
            db.add_all([AgentMcpTool(agent_id=agent_id, **row, is_deleted=0, status=1) for row in grouped])
        if knowledge is not None:
            await db.execute(delete(AgentKnowledgeBase).where(AgentKnowledgeBase.agent_id == agent_id))
            db.add_all([AgentKnowledgeBase(agent_id=agent_id, knowledge_base_id=item.id) for item in knowledge])
        source = restored.version if restored is not None else None
        await save_agent_revision(db, agent, actor.id, restored_from=source)
        audit(db, "agent.updated" if source is None else "agent.restored", actor_id=actor.id, target_id=agent_id, subject=str(source) if source else None)
        await db.commit()
        await db.refresh(agent)
    return api_response(data=await _agent_data(db, agent), datetime_format=False)


def _revision_response(data):
    """返回仅供所有者使用的配置，禁止缓存。"""
    response = api_response(data=data, is_pop=False, datetime_format=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _revision_data(row: AgentRevision) -> dict:
    """投影版本元数据，正文由详情接口返回。"""
    return dict(version=row.version, editor_id=row.editor_id, restored_from=row.restored_from, saved_at=row.saved_at.isoformat())


async def _read_revision(db: AsyncSession, agent_id: int, version: int) -> AgentRevision:
    """在当前所有者已获授权的 Agent 内读取历史版本。"""
    row = await db.get(AgentRevision, (agent_id, version))
    if row is None:
        raise CustomException(status_code=404, custom_code=10002, detail="智能体配置版本不存在")
    return row


@router.get("/{agent_id}/revisions", summary="分页查询智能体配置版本")
async def list_agent_revisions(
    agent_id: int,
    before: int | None = Query(default=None, ge=1, description="下一页版本游标"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅向所有者返回版本历史。"""
    agent = await require_owned_agent(db, agent_id, actor.id)
    query = select(AgentRevision).where(AgentRevision.agent_id == agent_id)
    if before is not None:
        query = query.where(AgentRevision.version < before)
    rows = list(await db.scalars(query.order_by(AgentRevision.version.desc()).limit(21)))
    return _revision_response(dict(current_version=agent.version, items=[_revision_data(row) for row in rows[:20]],
                                   next_before=rows[19].version if len(rows) > 20 else None))


@router.get("/{agent_id}/revisions/{version}", summary="查看智能体历史配置")
async def get_agent_revision(agent_id: int, version: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅向所有者显示历史配置及固定关联。"""
    await require_owned_agent(db, agent_id, actor.id)
    row = await _read_revision(db, agent_id, version)
    return _revision_response(dict(**_revision_data(row), config=row.config))


@router.post("/{agent_id}/revisions/{version}/restore", summary="将智能体恢复为新配置版本")
async def restore_agent_revision(
    agent_id: int,
    version: int,
    body: AgentRestoreIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """复核资源的当前权限后复制历史设置，保留现有 Run 快照。"""
    await require_owned_agent(db, agent_id, actor.id)
    row = await _read_revision(db, agent_id, version)
    fields = {key: value for key, value in row.config.items() if key in AgentCreateIn.model_fields}
    try:
        update_body = AgentUpdateIn.model_validate(dict(expected_version=body.expected_version, **fields))
    except ValidationError:
        raise CustomException(status_code=409, custom_code=10005, detail="历史配置与当前限制不兼容") from None
    response = await _save_agent(agent_id, update_body, actor, db, restored=row)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.delete("/{agent_id}", summary="删除我的智能体")
async def delete_agent(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """逻辑删除当前用户的 Agent，保留配置记录供后续运行引用。"""
    agent = await require_owned_agent(db, agent_id, actor.id)
    result = await db.execute(
        update(AgentConfig)
        .where(AgentConfig.id == agent_id, AgentConfig.owner_id == actor.id, AgentConfig.is_deleted == 0, AgentConfig.version == agent.version)
        .values(is_deleted=1, enabled=False, version=AgentConfig.version + 1)
        .execution_options(synchronize_session=False),
    )
    if result.rowcount != 1:
        await db.rollback()
        raise CustomException(status_code=409, custom_code=10005, detail="智能体配置版本已变化")
    recipients = (await db.scalars(select(AgentShare.user_id).where(AgentShare.agent_id == agent_id))).all()
    await db.execute(delete(AgentShare).where(AgentShare.agent_id == agent_id))
    if recipients:
        active_runs = (
            await db.execute(
                select(AgentRun.id, AgentRun.owner_id).where(
                    AgentRun.agent_id == agent_id,
                    AgentRun.owner_id.in_(recipients),
                    AgentRun.state.not_in(TERMINAL_STATES),
                ),
            )
        ).all()
        for run_id, owner_id in active_runs:
            await request_cancel(db, run_id, owner_id)
    audit(db, "agent.deleted", actor_id=actor.id, target_id=agent_id)
    await db.commit()
    return api_response(message="智能体已删除")


@router.get("/{agent_id}/tool-upgrades", summary="预览 Agent 工具版本升级")
async def preview_tool_upgrades(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅所有者可预览，展示已授权工具的 Schema 与审批变化。"""
    agent = await require_owned_agent(db, agent_id, actor.id)
    return api_response(data=await agent_upgrade_preview(db, agent), is_pop=False)


@router.post("/{agent_id}/tool-upgrades", summary="确认并升级选定 Agent 工具版本")
async def confirm_tool_upgrades(
    agent_id: int, body: "AgentToolUpgradeIn", actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)
):
    """使用 Agent 期望版本和幂等回执，旧 Run 仍保留原工具版本。"""
    agent = await require_owned_agent(db, agent_id, actor.id)
    replay = await replay_operation(db, actor.id, McpOperationKind.AGENT_UPGRADE, agent_id, body)
    if replay is not None:
        return api_response(data=replay, is_pop=False)
    try:
        result = await apply_agent_upgrades(db, agent, body)
        await save_agent_revision(db, agent, actor.id)
        await db.commit()
    except (IntegrityError, CustomException) as exc:
        await db.rollback()
        replay = await replay_operation(db, actor.id, McpOperationKind.AGENT_UPGRADE, agent_id, body)
        if replay is not None:
            return api_response(data=replay, is_pop=False)
        if isinstance(exc, CustomException):
            raise
        raise CustomException(status_code=409, custom_code=10005, detail="升级发生并发变化，请重新预览") from None
    return api_response(data=result, is_pop=False)
