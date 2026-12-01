# -*- coding: utf-8 -*-
# @Time    : 2026-10-26 11:00:31
# @Author  : yangyuexiong
# @File    : agents.py

"""当前用户的私有 Agent 配置管理。"""

from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.schemas.runtime_limits import RuntimeLimitsOut
from app.schemas.mcp_connection import AgentToolUpgradeIn
from app.services.artifact_store import MAX_FILES
from app.core.enums import ModelCapability, ModelThinkingMode
from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.models.admin import Admin
from app.models.mcp_connection import AgentMcpTool
from app.services.agent_mcp import connection_bindings, connection_selection_output, validate_binding_versions, validate_connection_selection
from app.models.agent_config import AgentConfig
from app.models.agent_run import AgentRun
from app.models.agent_share import AgentShare
from app.models.skill import AgentSkill
from app.models.tool import AgentTool, UserTool
from app.models.model_catalog import ModelCatalog
from app.models.provider_connection import ProviderConnection
from app.schemas.agent import AgentCreateIn, AgentOut, AgentPageOut, AgentShareIn, AgentShareOut, AgentUpdateIn, SharedAgentOut
from app.services.agent_access import can_use_agent
from app.services.identity import audit
from app.services.model_availability import model_availability_notice
from app.services.model_adapter import thinking_request_options, validate_output_token_setting
from app.services.run_manager import TERMINAL_STATES, request_cancel
from app.services.runtime_adapter import CONTEXT_OVERHEAD_TOKENS, MIN_CONTEXT_INPUT_TOKENS
from app.services.skills import agent_skill_rows, selected_skills
from app.services.skill_package_runtime import check_agent_dependencies
from app.services.user_tools import agent_tool_rows, selected_tools
from app.services.prompt_history import prompt_record


from app.models.knowledge import AgentKnowledgeBase
from app.services.knowledge import agent_knowledge_ids, selected_knowledge_bases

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


async def _available_text_model(db: AsyncSession, model_id: int, max_output_tokens: int | None, thinking_mode: str = ModelThinkingMode.AUTO) -> ModelCatalog:
    """确认默认模型及供应商可用，且模型已经通过文本能力验证。"""
    model = await db.get(ModelCatalog, model_id, with_for_update=True)
    provider = await db.get(ProviderConnection, model.provider_id) if model is not None else None
    if model is None or model.is_deleted != 0 or model.status != 1 or provider is None or provider.is_deleted != 0 or provider.status != 1:
        raise CustomException(status_code=409, custom_code=10005, detail="默认模型或供应商不可用")
    notice = model_availability_notice(model)
    if notice:
        raise CustomException(status_code=409, custom_code=10005, detail=notice, data={"reason": model.availability_failure})
    thinking_request_options(provider.kind, thinking_mode)
    validate_output_token_setting(provider.kind, max_output_tokens)
    if ModelCapability.TEXT not in (model.verified_capabilities or []):
        raise CustomException(status_code=409, custom_code=10005, detail="默认模型尚未通过文本能力验证")
    if model.context_window is not None and model.context_window - (max_output_tokens or 0) < CONTEXT_OVERHEAD_TOKENS + MIN_CONTEXT_INPUT_TOKENS:
        raise CustomException(status_code=409, custom_code=10005, detail="模型上下文窗口无法容纳输出上限和最低输入空间")
    return model


def _check_cost_pricing(model: ModelCatalog, max_estimated_cost: Decimal | None) -> None:
    """启用估算成本预算时要求当前模型有完整价格。"""
    if max_estimated_cost is not None and (model.input_price is None or model.output_price is None):
        raise CustomException(status_code=409, custom_code=10005, detail="估算成本预算要求模型配置输入和输出价格")


async def _owned_agent(db: AsyncSession, agent_id: int, owner_id: int) -> AgentConfig:
    """只读取当前用户仍有效的 Agent，跨用户访问与不存在统一返回 404。"""
    agent = await db.scalar(select(AgentConfig).where(AgentConfig.id == agent_id, AgentConfig.owner_id == owner_id, AgentConfig.is_deleted == 0))
    if agent is None:
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    return agent


@router.post("", summary="创建私有智能体")
async def create_agent(body: AgentCreateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """验证默认模型后保存当前用户的私有 Agent 配置。"""
    model = await _available_text_model(db, body.default_model_id, body.max_output_tokens, body.thinking_mode)
    _check_cost_pricing(model, body.max_estimated_cost)
    skills = await selected_skills(db, body.skill_ids, actor.id)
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
    agent = await _owned_agent(db, agent_id, actor.id)
    return api_response(data=await _agent_data(db, agent), datetime_format=False)


@router.get("/{agent_id}/shares", summary="查询智能体指定用户授权")
async def list_agent_shares(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """向智能体所有者列出显式获授权的用户。"""
    await _owned_agent(db, agent_id, actor.id)
    rows = (
        (await db.execute(select(Admin).join(AgentShare, AgentShare.user_id == Admin.id).where(AgentShare.agent_id == agent_id).order_by(Admin.id)))
        .scalars()
        .all()
    )
    return api_response(data=[AgentShareOut(user_id=user.id, username=user.username).model_dump() for user in rows], is_pop=False)


@router.post("/{agent_id}/shares", summary="授权指定用户使用智能体")
async def grant_agent_share(agent_id: int, body: AgentShareIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """校验所有权和目标用户状态，幂等授予智能体使用权限并记录审计。"""
    await _owned_agent(db, agent_id, actor.id)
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
    await _owned_agent(db, agent_id, actor.id)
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
    agent = await _owned_agent(db, agent_id, actor.id)
    changes = body.model_dump(exclude_unset=True, exclude={"expected_version"})
    requested_knowledge_ids = changes.pop("knowledge_base_ids", None)
    knowledge = await selected_knowledge_bases(db, requested_knowledge_ids, actor.id) if requested_knowledge_ids is not None else None
    if requested_knowledge_ids is None and "knowledge_base_ids" in body.model_fields_set:
        raise CustomException(status_code=400, custom_code=10005, detail="知识库列表不能为空")
    requested_skill_ids = changes.pop("skill_ids", None)
    selected = await selected_skills(db, requested_skill_ids, actor.id) if requested_skill_ids is not None else None
    requested_groups = changes.pop("mcp_connections", None)
    if requested_groups is None and "mcp_connections" in body.model_fields_set:
        raise CustomException(status_code=400, custom_code=10005, detail="连接选择不能为 null，请用空列表清除")
    existing_groups = await connection_bindings(db, agent_id)
    grouped = await validate_connection_selection(db, requested_groups, actor.id, existing=existing_groups) if requested_groups is not None else None
    requested_tool_ids = changes.pop("tool_ids", None)
    selected_user_tools = await selected_tools(db, requested_tool_ids, actor.id) if requested_tool_ids is not None else None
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
        model = await _available_text_model(
            db,
            changes.get("default_model_id", agent.default_model_id),
            changes.get("max_output_tokens", agent.max_output_tokens),
            changes.get("thinking_mode", agent.thinking_mode),
        )
        _check_cost_pricing(model, changes.get("max_estimated_cost", agent.max_estimated_cost))
    pinned_direct = {row.tool_id: row.tool_version for row in await agent_tool_rows(db, agent_id, direct_only=True)}
    pinned_all = {row.tool_id: row.tool_version for row in await agent_tool_rows(db, agent_id)}
    direct_versions = (
        {item.id: pinned_all.get(item.id, item.current_version) for item in selected_user_tools} if selected_user_tools is not None else pinned_direct
    )
    if grouped is not None:
        from app.services.agent_mcp import binding_conflict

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
            db.add_all([AgentSkill(agent_id=agent_id, skill_id=item.id, skill_version=item.current_version, is_deleted=0, status=1) for item in selected])
        if selected_user_tools is not None:
            # 保留仍被选择的固定版本；升级须通过显式差异确认入口。
            pinned = pinned_all
            await db.execute(delete(AgentTool).where(AgentTool.agent_id == agent_id))
            db.add_all(
                [
                    AgentTool(agent_id=agent_id, tool_id=item.id, tool_version=pinned.get(item.id, item.current_version), is_deleted=0, status=1)
                    for item in selected_user_tools
                ],
            )
        if grouped is not None:
            await db.execute(delete(AgentMcpTool).where(AgentMcpTool.agent_id == agent_id))
            db.add_all([AgentMcpTool(agent_id=agent_id, **row, is_deleted=0, status=1) for row in grouped])
        if knowledge is not None:
            await db.execute(delete(AgentKnowledgeBase).where(AgentKnowledgeBase.agent_id == agent_id))
            db.add_all([AgentKnowledgeBase(agent_id=agent_id, knowledge_base_id=item.id) for item in knowledge])
        audit(db, "agent.updated", actor_id=actor.id, target_id=agent_id)
        await db.commit()
        await db.refresh(agent)
    elif agent.version != body.expected_version:
        raise CustomException(status_code=409, custom_code=10005, detail="智能体配置版本已变化")
    return api_response(data=await _agent_data(db, agent), datetime_format=False)


@router.delete("/{agent_id}", summary="删除我的智能体")
async def delete_agent(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """逻辑删除当前用户的 Agent，保留配置记录供后续运行引用。"""
    agent = await _owned_agent(db, agent_id, actor.id)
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
    from app.services.mcp_sync import agent_upgrade_preview

    agent = await _owned_agent(db, agent_id, actor.id)
    return api_response(data=await agent_upgrade_preview(db, agent), is_pop=False)


@router.post("/{agent_id}/tool-upgrades", summary="确认并升级选定 Agent 工具版本")
async def confirm_tool_upgrades(
    agent_id: int, body: "AgentToolUpgradeIn", actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)
):
    """使用 Agent 期望版本和幂等回执，旧 Run 仍保留原工具版本。"""
    from app.core.enums import McpOperationKind
    from app.services.mcp_sync import apply_agent_upgrades, replay_operation

    agent = await _owned_agent(db, agent_id, actor.id)
    replay = await replay_operation(db, actor.id, McpOperationKind.AGENT_UPGRADE, agent_id, body)
    if replay is not None:
        return api_response(data=replay, is_pop=False)
    try:
        result = await apply_agent_upgrades(db, agent, body)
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
