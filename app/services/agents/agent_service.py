# @Time    : 2026-12-10 17:30:00
# @Author  : yangyuexiong
# @File    : agent_service.py

import re
from typing import Any

import shortuuid
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import ApprovalPolicy, ToolCallability
from app.core.permissions import assert_owner_or_admin, can_manage_resource, is_platform_admin
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.base import build_deleted_code
from app.models.knowledge.agent_kb_binding import AgentKbBinding
from app.models.knowledge.kb_document import KbDocument
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.llm.model_config import ModelConfig
from app.models.llm.model_provider import ModelProvider
from app.models.skills.agent_skill_binding import AgentSkillBinding
from app.models.skills.skill_definition import SkillDefinition
from app.models.tools.agent_mcp_binding import AgentMcpBinding
from app.models.tools.agent_tool_binding import AgentToolBinding
from app.models.tools.mcp_server import McpServer
from app.models.tools.tool_definition import ToolDefinition
from app.runtime.engine.kb_matcher import resolve_kb_candidates_for_turn
from app.runtime.engine.mcp_matcher import resolve_mcp_candidates_for_turn
from app.runtime.engine.skill_matcher import resolve_skill_candidates_for_turn
from app.runtime.engine.subagent_matcher import load_available_subagents, match_subagents_for_message
from app.runtime.engine.tool_matcher import resolve_tool_candidates_for_turn
from app.schemas.agents.agent import (
    AgentCreateIn,
    AgentRuntimeSettings,
    AgentUpdateIn,
    KbBindingItemIn,
    McpBindingItemIn,
    SkillBindingItemIn,
    ToolBindingItemIn,
)


def assert_can_use_agent(agent: AgentProfile, actor: Admin | None) -> None:
    """校验当前用户是否有权在会话或运行态中使用目标 Agent。"""
    if actor is None or is_platform_admin(actor):
        return
    if agent.is_default or agent.visibility in {"workspace", "public"}:
        return
    if agent.owner_id is not None and int(agent.owner_id) == int(actor.id):
        return
    raise CustomException(status_code=403, detail="无权使用该私有 Agent", custom_code=403)


async def assert_can_use_model(db: AsyncSession, model_uid: str | None, actor: Admin | None) -> None:
    """校验非管理员用户是否有权绑定或调用指定模型（仅允许本人、共享或 local_demo 供应商下的模型）。"""
    if not model_uid or actor is None or is_platform_admin(actor):
        return
    model = (
        await db.execute(select(ModelConfig).where(ModelConfig.model_uid == model_uid, ModelConfig.is_deleted == 0))
    ).scalars().first()
    if not model:
        return
    provider = (
        await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == model.provider_uid, ModelProvider.is_deleted == 0))
    ).scalars().first()
    if not provider:
        return
    if provider.owner_id is None or provider.code == "local_demo":
        return
    if int(provider.owner_id) == int(actor.id):
        return
    raise CustomException(status_code=403, detail="无权使用该模型", custom_code=403)


_assert_can_use_model = assert_can_use_model


def _serialize_agent(item: AgentProfile, *, include_prompt: bool = True, actor: Admin | None = None) -> dict[str, Any]:
    """序列化 Agent 配置主记录；列表接口可裁剪 system_prompt 等大字段。"""
    settings = AgentRuntimeSettings.model_validate(item.runtime_settings_json or {}).model_dump()
    data: dict[str, Any] = {
        "agent_uid": item.agent_uid,
        "code": item.code,
        "name": item.name,
        "avatar_url": item.avatar_url,
        "description": item.description,
        "tags_json": item.tags_json or [],
        "is_default": item.is_default,
        "visibility": item.visibility,
        "owner_id": item.owner_id,
        "can_manage": can_manage_resource(actor, item.owner_id),
        "is_enabled": item.is_enabled,
        "config_version": item.config_version,
        "model_uid": item.model_uid,
        "fallback_model_uid": item.fallback_model_uid,
        "model_params_override_json": item.model_params_override_json or {},
        "prompt_merge_strategy": item.prompt_merge_strategy,
        "runtime_settings_json": settings,
        "update_time": item.update_time.strftime("%Y-%m-%d %H:%M:%S") if item.update_time else None,
    }
    if include_prompt:
        data["system_prompt"] = item.system_prompt or ""
        data["prompt_variables_schema_json"] = item.prompt_variables_schema_json or {}
    return data


def resolve_effective_approval(
    *,
    approval_policy: str,
    binding_override: bool | None,
    default_requires_approval: bool,
    risk_level: str = "",
) -> bool:
    """按优先级判定单次工具调用是否需要人工审批（遵循工具自身的 default_requires_approval 开关）。"""
    _ = risk_level
    if binding_override is not None:
        return binding_override
    if approval_policy == ApprovalPolicy.ALWAYS:
        return True
    if approval_policy == ApprovalPolicy.ON_RISKY_TOOLS:
        return bool(default_requires_approval)
    return False


async def list_agents(
    db: AsyncSession,
    *,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询未删除的 Agent 列表（列表态裁剪 system_prompt 大字段）。"""
    stmt = select(AgentProfile).where(AgentProfile.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(
            or_(
                AgentProfile.owner_id == actor.id,
                AgentProfile.is_default.is_(True),
                AgentProfile.visibility.in_(["workspace", "public"]),
            )
        )
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                AgentProfile.name.ilike(pat),
                AgentProfile.code.ilike(pat),
                AgentProfile.description.ilike(pat),
            )
        )
    stmt = stmt.order_by(AgentProfile.is_default.desc(), AgentProfile.create_time.desc(), AgentProfile.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    return build_page_result(
        [_serialize_agent(r, include_prompt=False, actor=actor) for r in rows],
        total=total,
        page=safe_page,
        page_size=safe_size,
    )


async def get_agent_detail(db: AsyncSession, agent_uid: str, *, actor: Admin | None = None) -> dict:
    """查询单个 Agent 完整配置及全部关联绑定。"""
    agent = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0))).scalars().first()
    if not agent:
        raise CustomException(status_code=404, detail="Agent 不存在", custom_code=10002)
    if actor is not None and not is_platform_admin(actor) and not agent.is_default and agent.visibility == "private":
        assert_owner_or_admin(actor, agent.owner_id, resource_name="Agent")

    tool_rows = (
        await db.execute(select(AgentToolBinding).where(AgentToolBinding.agent_uid == agent_uid).order_by(AgentToolBinding.sort_order.asc()))
    ).scalars().all()
    mcp_rows = (
        await db.execute(select(AgentMcpBinding).where(AgentMcpBinding.agent_uid == agent_uid).order_by(AgentMcpBinding.sort_order.asc()))
    ).scalars().all()
    skill_rows = (
        await db.execute(select(AgentSkillBinding).where(AgentSkillBinding.agent_uid == agent_uid).order_by(AgentSkillBinding.sort_order.asc()))
    ).scalars().all()
    kb_rows = (
        await db.execute(select(AgentKbBinding).where(AgentKbBinding.agent_uid == agent_uid).order_by(AgentKbBinding.sort_order.asc()))
    ).scalars().all()

    data = _serialize_agent(agent, actor=actor)
    data["bindings"] = {
        "tools": [
            {
                "tool_uid": r.tool_uid,
                "is_enabled": r.is_enabled,
                "requires_approval_override": r.requires_approval_override,
                "parameter_overrides_json": r.parameter_overrides_json or {},
                "sort_order": r.sort_order,
            }
            for r in tool_rows
        ],
        "mcp_servers": [
            {
                "mcp_uid": r.mcp_uid,
                "is_enabled": r.is_enabled,
                "allowed_tool_names_json": r.allowed_tool_names_json,
                "blocked_tool_names_json": r.blocked_tool_names_json or [],
                "approval_tool_names_json": r.approval_tool_names_json or [],
                "sort_order": r.sort_order,
            }
            for r in mcp_rows
        ],
        "skills": [
            {
                "skill_uid": r.skill_uid,
                "load_mode": r.load_mode,
                "is_enabled": r.is_enabled,
                "sort_order": r.sort_order,
            }
            for r in skill_rows
        ],
        "knowledge_bases": [
            {
                "kb_uid": r.kb_uid,
                "retrieval_mode_override": r.retrieval_mode_override,
                "top_k": r.top_k,
                "score_threshold": r.score_threshold,
                "is_enabled": r.is_enabled,
                "sort_order": r.sort_order,
            }
            for r in kb_rows
        ],
    }
    return data


async def create_agent(db: AsyncSession, payload: AgentCreateIn, owner_id: int, *, actor: Admin | None = None) -> dict:
    """新增业务 Agent 配置记录（默认主 Agent 全局唯一由系统初始化，新建 Agent 恒为普通业务 Agent）。"""
    dup = (await db.execute(select(AgentProfile).where(AgentProfile.code == payload.code, AgentProfile.is_deleted == 0))).scalars().first()
    if dup:
        raise CustomException(status_code=400, detail=f"Agent 编码 {payload.code} 已存在", custom_code=10003)
    await _assert_can_use_model(db, payload.model_uid, actor)
    normalized_fallback_uid = (payload.fallback_model_uid or "").strip() or None
    if normalized_fallback_uid == payload.model_uid:
        normalized_fallback_uid = None
    await _assert_can_use_model(db, normalized_fallback_uid, actor)

    item = AgentProfile(
        agent_uid=f"agt_{shortuuid.uuid()[:16]}",
        code=payload.code.strip(),
        name=payload.name.strip(),
        avatar_url=payload.avatar_url,
        description=payload.description,
        tags_json=payload.tags_json,
        is_default=False,
        visibility=payload.visibility.value,
        is_enabled=payload.is_enabled,
        config_version=1,
        model_uid=payload.model_uid,
        fallback_model_uid=normalized_fallback_uid,
        model_params_override_json=payload.model_params_override_json,
        system_prompt=payload.system_prompt,
        prompt_variables_schema_json=payload.prompt_variables_schema_json,
        prompt_merge_strategy=payload.prompt_merge_strategy.value,
        runtime_settings_json=payload.runtime_settings.model_dump(),
        owner_id=owner_id,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return await get_agent_detail(db, item.agent_uid, actor=actor)


async def update_agent(db: AsyncSession, agent_uid: str, payload: AgentUpdateIn, *, actor: Admin | None = None) -> dict:
    """更新 Agent 配置并执行 config_version 乐观锁校验（禁止停用或篡改默认主 Agent）。"""
    item = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="Agent 不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="Agent")

    if payload.config_version != item.config_version:
        raise CustomException(
            status_code=409,
            detail=f"配置版本冲突：当前服务端版本为 v{item.config_version}，请刷新核对后重新提交",
            custom_code=409,
        )

    data = payload.model_dump(exclude_unset=True)
    data.pop("config_version", None)
    if "model_uid" in data:
        await _assert_can_use_model(db, data.get("model_uid"), actor)
    effective_primary_uid = data.get("model_uid") or item.model_uid
    if "fallback_model_uid" in data:
        fb_val = (data.get("fallback_model_uid") or "").strip() or None
        if fb_val == effective_primary_uid:
            fb_val = None
        data["fallback_model_uid"] = fb_val
        await _assert_can_use_model(db, fb_val, actor)
    elif item.fallback_model_uid and item.fallback_model_uid == effective_primary_uid:
        data["fallback_model_uid"] = None
    if item.is_default and data.get("is_enabled") is False:
        raise CustomException(status_code=400, detail="默认主 Agent 为全局入口，不允许停用", custom_code=10005)

    runtime_settings = data.pop("runtime_settings", None)
    if runtime_settings is not None:
        item.runtime_settings_json = AgentRuntimeSettings.model_validate(runtime_settings).model_dump()

    for key, value in data.items():
        if hasattr(value, "value"):
            setattr(item, key, value.value)
        else:
            setattr(item, key, value)

    item.config_version += 1
    await db.commit()
    await db.refresh(item)
    return await get_agent_detail(db, item.agent_uid, actor=actor)


async def delete_agent(db: AsyncSession, agent_uid: str, *, actor: Admin | None = None) -> None:
    """逻辑删除 Agent（不允许删除全局唯一默认主 Agent）。"""
    item = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="Agent 不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="Agent")
    if item.is_default:
        raise CustomException(status_code=400, detail="默认主 Agent 全局唯一，不允许删除", custom_code=10005)
    item.code = build_deleted_code(item.code, item.id, max_len=64)
    item.is_deleted = 1
    item.is_enabled = False
    await db.commit()


def _is_embedding_model_row(model: ModelConfig) -> bool:
    """判断模型配置是否属于 Embedding 向量模型（不应用于 Agent 对话主模型）。"""
    caps = {str(c).strip().lower() for c in (model.capabilities_json or [])}
    if "embedding" in caps:
        return True
    code_l = (model.model_code or "").lower()
    return "embedding" in code_l or code_l.startswith("text-embed") or "bge-" in code_l


async def _can_actor_use_existing_model(db: AsyncSession, model_uid: str | None, actor: Admin) -> bool:
    """检查目标模型存在未删除且当前操作者有权限使用。"""
    if not model_uid:
        return False
    model = (
        await db.execute(select(ModelConfig).where(ModelConfig.model_uid == model_uid, ModelConfig.is_deleted == 0))
    ).scalars().first()
    if not model:
        return False
    try:
        await _assert_can_use_model(db, model_uid, actor)
    except CustomException:
        return False
    return True


async def _pick_fallback_chat_model_uid(db: AsyncSession, actor: Admin) -> str:
    """为克隆 Agent 选择当前用户可访问的默认对话模型。"""
    prov_stmt = select(ModelProvider.provider_uid).where(ModelProvider.is_deleted == 0)
    if not is_platform_admin(actor):
        prov_stmt = prov_stmt.where(
            or_(
                ModelProvider.owner_id == actor.id,
                ModelProvider.owner_id.is_(None),
                ModelProvider.code == "local_demo",
            )
        )
    accessible_provider_uids = set((await db.execute(prov_stmt)).scalars().all())
    if not accessible_provider_uids:
        raise CustomException(status_code=400, detail="当前账号暂无可用对话模型，请先配置模型后再克隆", custom_code=10005)
    candidates = (
        await db.execute(
            select(ModelConfig)
            .where(ModelConfig.is_deleted == 0, ModelConfig.provider_uid.in_(accessible_provider_uids))
            .order_by(ModelConfig.is_enabled.desc(), ModelConfig.is_default.desc(), ModelConfig.id.asc())
        )
    ).scalars().all()
    for m in candidates:
        if not _is_embedding_model_row(m):
            return m.model_uid
    raise CustomException(status_code=400, detail="当前账号暂无可用对话模型，请先配置模型后再克隆", custom_code=10005)


async def clone_agent(db: AsyncSession, agent_uid: str, *, actor: Admin) -> dict:
    """将当前用户可见的任意 Agent 克隆为本人专属可编辑的私有副本，并过滤拷贝本人有权限的资源绑定。"""
    src = (
        await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0))
    ).scalars().first()
    if not src:
        raise CustomException(status_code=404, detail="Agent 不存在", custom_code=10002)
    assert_can_use_agent(src, actor)

    base_code = re.sub(r"[^a-zA-Z0-9_]+", "_", (src.code or "agent")).strip("_")[:48] or "agent"
    new_code = f"{base_code}_copy_{shortuuid.uuid()[:6].lower()}"
    for _ in range(5):
        exists = (
            await db.execute(select(AgentProfile.id).where(AgentProfile.code == new_code, AgentProfile.is_deleted == 0))
        ).scalar()
        if not exists:
            break
        new_code = f"{base_code}_copy_{shortuuid.uuid()[:6].lower()}"

    new_name = f"{src.name}（副本）"[:128]
    if await _can_actor_use_existing_model(db, src.model_uid, actor):
        resolved_model_uid = src.model_uid
    else:
        resolved_model_uid = await _pick_fallback_chat_model_uid(db, actor)

    resolved_fallback_uid: str | None = None
    if (
        src.fallback_model_uid
        and src.fallback_model_uid != resolved_model_uid
        and await _can_actor_use_existing_model(db, src.fallback_model_uid, actor)
    ):
        resolved_fallback_uid = src.fallback_model_uid

    new_uid = f"agt_{shortuuid.uuid()[:16]}"
    new_item = AgentProfile(
        agent_uid=new_uid,
        code=new_code,
        name=new_name,
        avatar_url=src.avatar_url,
        description=src.description,
        tags_json=list(src.tags_json or []),
        is_default=False,
        visibility="private",
        is_enabled=True,
        config_version=1,
        model_uid=resolved_model_uid,
        fallback_model_uid=resolved_fallback_uid,
        model_params_override_json=dict(src.model_params_override_json or {}),
        system_prompt=src.system_prompt or "",
        prompt_variables_schema_json=dict(src.prompt_variables_schema_json or {}),
        prompt_merge_strategy=src.prompt_merge_strategy,
        runtime_settings_json=AgentRuntimeSettings.model_validate(src.runtime_settings_json or {}).model_dump(),
        owner_id=int(actor.id),
    )
    db.add(new_item)
    await db.flush()

    actor_is_admin = is_platform_admin(actor)

    # 1. 复制可访问的工具绑定
    src_tools = (
        await db.execute(select(AgentToolBinding).where(AgentToolBinding.agent_uid == src.agent_uid))
    ).scalars().all()
    if src_tools:
        tool_uids = {b.tool_uid for b in src_tools}
        tool_rows = (
            await db.execute(select(ToolDefinition).where(ToolDefinition.tool_uid.in_(tool_uids), ToolDefinition.is_deleted == 0))
        ).scalars().all()
        allowed_tool_uids = {
            r.tool_uid
            for r in tool_rows
            if actor_is_admin or r.is_builtin or r.owner_id is None or int(r.owner_id) == int(actor.id)
        }
        for b in src_tools:
            if b.tool_uid in allowed_tool_uids:
                db.add(
                    AgentToolBinding(
                        agent_uid=new_uid,
                        tool_uid=b.tool_uid,
                        is_enabled=b.is_enabled,
                        requires_approval_override=b.requires_approval_override,
                        parameter_overrides_json=dict(b.parameter_overrides_json or {}),
                        sort_order=b.sort_order,
                    )
                )

    # 2. 复制可访问的 MCP Server 绑定
    src_mcps = (
        await db.execute(select(AgentMcpBinding).where(AgentMcpBinding.agent_uid == src.agent_uid))
    ).scalars().all()
    if src_mcps:
        mcp_uids = {b.mcp_uid for b in src_mcps}
        mcp_rows = (
            await db.execute(select(McpServer).where(McpServer.mcp_uid.in_(mcp_uids), McpServer.is_deleted == 0))
        ).scalars().all()
        allowed_mcp_uids = {
            r.mcp_uid for r in mcp_rows if actor_is_admin or r.owner_id is None or int(r.owner_id) == int(actor.id)
        }
        for b in src_mcps:
            if b.mcp_uid in allowed_mcp_uids:
                db.add(
                    AgentMcpBinding(
                        agent_uid=new_uid,
                        mcp_uid=b.mcp_uid,
                        is_enabled=b.is_enabled,
                        allowed_tool_names_json=list(b.allowed_tool_names_json) if b.allowed_tool_names_json is not None else None,
                        blocked_tool_names_json=list(b.blocked_tool_names_json or []),
                        approval_tool_names_json=list(b.approval_tool_names_json or []),
                        sort_order=b.sort_order,
                    )
                )

    # 3. 复制可访问的 Skill 绑定
    src_skills = (
        await db.execute(select(AgentSkillBinding).where(AgentSkillBinding.agent_uid == src.agent_uid))
    ).scalars().all()
    if src_skills:
        skill_uids = {b.skill_uid for b in src_skills}
        skill_rows = (
            await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid.in_(skill_uids), SkillDefinition.is_deleted == 0))
        ).scalars().all()
        allowed_skill_uids = {
            r.skill_uid for r in skill_rows if actor_is_admin or r.owner_id is None or int(r.owner_id) == int(actor.id)
        }
        for b in src_skills:
            if b.skill_uid in allowed_skill_uids:
                db.add(
                    AgentSkillBinding(
                        agent_uid=new_uid,
                        skill_uid=b.skill_uid,
                        load_mode=b.load_mode,
                        is_enabled=b.is_enabled,
                        sort_order=b.sort_order,
                    )
                )

    # 4. 复制可访问的知识库绑定
    src_kbs = (
        await db.execute(select(AgentKbBinding).where(AgentKbBinding.agent_uid == src.agent_uid))
    ).scalars().all()
    if src_kbs:
        kb_uids = {b.kb_uid for b in src_kbs}
        kb_rows = (
            await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid.in_(kb_uids), KnowledgeBase.is_deleted == 0))
        ).scalars().all()
        allowed_kb_uids = {
            r.kb_uid for r in kb_rows if actor_is_admin or r.owner_id is None or int(r.owner_id) == int(actor.id)
        }
        for b in src_kbs:
            if b.kb_uid in allowed_kb_uids:
                db.add(
                    AgentKbBinding(
                        agent_uid=new_uid,
                        kb_uid=b.kb_uid,
                        retrieval_mode_override=b.retrieval_mode_override,
                        top_k=b.top_k,
                        score_threshold=b.score_threshold,
                        is_enabled=b.is_enabled,
                        sort_order=b.sort_order,
                    )
                )

    await db.commit()
    return await get_agent_detail(db, new_uid, actor=actor)


async def replace_tool_bindings(db: AsyncSession, agent_uid: str, items: list[ToolBindingItemIn], *, actor: Admin | None = None) -> dict:
    """原子替换 Agent 的工具绑定列表。"""
    agent = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0))).scalars().first()
    if not agent:
        raise CustomException(status_code=404, detail="Agent 不存在", custom_code=10002)
    assert_owner_or_admin(actor, agent.owner_id, resource_name="Agent")

    if actor is not None and not is_platform_admin(actor) and items:
        req_uids = {entry.tool_uid for entry in items}
        rows = (
            await db.execute(select(ToolDefinition).where(ToolDefinition.tool_uid.in_(req_uids), ToolDefinition.is_deleted == 0))
        ).scalars().all()
        for row in rows:
            if not row.is_builtin and row.owner_id is not None and int(row.owner_id) != int(actor.id):
                raise CustomException(status_code=403, detail="无权绑定其他用户的私有工具", custom_code=403)

    await db.execute(delete(AgentToolBinding).where(AgentToolBinding.agent_uid == agent_uid))
    for idx, entry in enumerate(items):
        db.add(
            AgentToolBinding(
                agent_uid=agent_uid,
                tool_uid=entry.tool_uid,
                is_enabled=entry.is_enabled,
                requires_approval_override=entry.requires_approval_override,
                parameter_overrides_json=entry.parameter_overrides_json,
                sort_order=entry.sort_order if entry.sort_order is not None else idx,
            )
        )
    agent.config_version += 1
    await db.commit()
    return await get_agent_detail(db, agent_uid, actor=actor)


async def replace_mcp_bindings(db: AsyncSession, agent_uid: str, items: list[McpBindingItemIn], *, actor: Admin | None = None) -> dict:
    """原子替换 Agent 的 MCP Server 绑定列表。"""
    agent = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0))).scalars().first()
    if not agent:
        raise CustomException(status_code=404, detail="Agent 不存在", custom_code=10002)
    assert_owner_or_admin(actor, agent.owner_id, resource_name="Agent")

    if actor is not None and not is_platform_admin(actor) and items:
        req_uids = {entry.mcp_uid for entry in items}
        rows = (
            await db.execute(select(McpServer).where(McpServer.mcp_uid.in_(req_uids), McpServer.is_deleted == 0))
        ).scalars().all()
        for row in rows:
            if row.owner_id is not None and int(row.owner_id) != int(actor.id):
                raise CustomException(status_code=403, detail="无权绑定其他用户的私有 MCP Server", custom_code=403)

    await db.execute(delete(AgentMcpBinding).where(AgentMcpBinding.agent_uid == agent_uid))
    for idx, entry in enumerate(items):
        db.add(
            AgentMcpBinding(
                agent_uid=agent_uid,
                mcp_uid=entry.mcp_uid,
                is_enabled=entry.is_enabled,
                allowed_tool_names_json=entry.allowed_tool_names_json,
                blocked_tool_names_json=entry.blocked_tool_names_json,
                approval_tool_names_json=entry.approval_tool_names_json,
                sort_order=entry.sort_order if entry.sort_order is not None else idx,
            )
        )
    agent.config_version += 1
    await db.commit()
    return await get_agent_detail(db, agent_uid, actor=actor)


async def replace_skill_bindings(db: AsyncSession, agent_uid: str, items: list[SkillBindingItemIn], *, actor: Admin | None = None) -> dict:
    """原子替换 Agent 的技能绑定列表。"""
    agent = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0))).scalars().first()
    if not agent:
        raise CustomException(status_code=404, detail="Agent 不存在", custom_code=10002)
    assert_owner_or_admin(actor, agent.owner_id, resource_name="Agent")

    if actor is not None and not is_platform_admin(actor) and items:
        req_uids = {entry.skill_uid for entry in items}
        rows = (
            await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid.in_(req_uids), SkillDefinition.is_deleted == 0))
        ).scalars().all()
        for row in rows:
            if row.owner_id is not None and int(row.owner_id) != int(actor.id):
                raise CustomException(status_code=403, detail="无权绑定其他用户的私有技能", custom_code=403)

    await db.execute(delete(AgentSkillBinding).where(AgentSkillBinding.agent_uid == agent_uid))
    for idx, entry in enumerate(items):
        db.add(
            AgentSkillBinding(
                agent_uid=agent_uid,
                skill_uid=entry.skill_uid,
                load_mode=entry.load_mode.value,
                is_enabled=entry.is_enabled,
                sort_order=entry.sort_order if entry.sort_order is not None else idx,
            )
        )
    agent.config_version += 1
    await db.commit()
    return await get_agent_detail(db, agent_uid, actor=actor)


async def replace_kb_bindings(db: AsyncSession, agent_uid: str, items: list[KbBindingItemIn], *, actor: Admin | None = None) -> dict:
    """原子替换 Agent 的知识库绑定列表。"""
    agent = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0))).scalars().first()
    if not agent:
        raise CustomException(status_code=404, detail="Agent 不存在", custom_code=10002)
    assert_owner_or_admin(actor, agent.owner_id, resource_name="Agent")

    if actor is not None and not is_platform_admin(actor) and items:
        req_uids = {entry.kb_uid for entry in items}
        rows = (
            await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid.in_(req_uids), KnowledgeBase.is_deleted == 0))
        ).scalars().all()
        for row in rows:
            if row.owner_id is not None and int(row.owner_id) != int(actor.id):
                raise CustomException(status_code=403, detail="无权绑定其他用户的私有知识库", custom_code=403)

    await db.execute(delete(AgentKbBinding).where(AgentKbBinding.agent_uid == agent_uid))
    for idx, entry in enumerate(items):
        db.add(
            AgentKbBinding(
                agent_uid=agent_uid,
                kb_uid=entry.kb_uid,
                retrieval_mode_override=entry.retrieval_mode_override.value if entry.retrieval_mode_override else None,
                top_k=entry.top_k,
                score_threshold=entry.score_threshold,
                is_enabled=entry.is_enabled,
                sort_order=entry.sort_order if entry.sort_order is not None else idx,
            )
        )
    agent.config_version += 1
    await db.commit()
    return await get_agent_detail(db, agent_uid, actor=actor)


async def build_agent_config_snapshot(
    db: AsyncSession,
    agent_uid: str,
    *,
    user_message: str | None = None,
    exclude_agent_uids: set[str] | None = None,
    model_uid_override: str | None = None,
    extra_skill_uids: list[str] | None = None,
    extra_mcp_uids: list[str] | None = None,
    extra_kb_uids: list[str] | None = None,
    extra_tool_uids: list[str] | None = None,
    extra_subagent_uids: list[str] | None = None,
    enable_web_search_override: bool | None = None,
    enable_code_interpreter_override: bool | None = None,
    team_context: dict[str, Any] | None = None,
    team_shared_instructions: str | None = None,
    team_authorized_kb_uids: list[str] | None = None,
    team_authorized_skill_uids: list[str] | None = None,
    actor: Admin | None = None,
) -> dict:
    """构建无明文密钥的完整 Agent 运行时配置快照，并按用户权限与消息动态匹配候选子 Agent 与能力池。"""
    agent = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0))).scalars().first()
    if not agent:
        raise CustomException(status_code=404, detail="Agent 不存在", custom_code=10002)
    assert_can_use_agent(agent, actor)

    non_admin_actor = actor if (actor is not None and not is_platform_admin(actor)) else None

    model = None
    if model_uid_override:
        await _assert_can_use_model(db, model_uid_override, actor)
        model = (
            await db.execute(
                select(ModelConfig).where(
                    ModelConfig.model_uid == model_uid_override,
                    ModelConfig.is_enabled.is_(True),
                    ModelConfig.is_deleted == 0,
                )
            )
        ).scalars().first()
    if model is None:
        model = (await db.execute(select(ModelConfig).where(ModelConfig.model_uid == agent.model_uid, ModelConfig.is_deleted == 0))).scalars().first()
    provider = None
    if model:
        provider = (
            await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == model.provider_uid, ModelProvider.is_deleted == 0))
        ).scalars().first()

    primary_model_uid = model.model_uid if model else agent.model_uid
    fallback_model_snapshot: dict | None = None
    if agent.fallback_model_uid and agent.fallback_model_uid != primary_model_uid:
        fb_model = (
            await db.execute(
                select(ModelConfig).where(
                    ModelConfig.model_uid == agent.fallback_model_uid,
                    ModelConfig.is_enabled.is_(True),
                    ModelConfig.is_deleted == 0,
                )
            )
        ).scalars().first()
        if fb_model:
            fb_caps = list(fb_model.capabilities_json or [])
            is_embedding_only = "embedding" in fb_caps and "chat" not in fb_caps
            if not is_embedding_only:
                fb_provider = (
                    await db.execute(
                        select(ModelProvider).where(
                            ModelProvider.provider_uid == fb_model.provider_uid,
                            ModelProvider.is_enabled.is_(True),
                            ModelProvider.is_deleted == 0,
                        )
                    )
                ).scalars().first()
                can_use_fb = fb_provider is not None and (
                    non_admin_actor is None
                    or fb_provider.owner_id is None
                    or fb_provider.code == "local_demo"
                    or int(fb_provider.owner_id) == int(non_admin_actor.id)
                )
                if fb_provider and can_use_fb:
                    fb_effective_params = {}
                    if fb_model.default_params_json:
                        fb_effective_params.update(fb_model.default_params_json)
                    if agent.model_params_override_json:
                        fb_effective_params.update(agent.model_params_override_json)
                    fallback_model_snapshot = {
                        "model_uid": fb_model.model_uid,
                        "provider_uid": fb_provider.provider_uid,
                        "provider_code": fb_provider.code,
                        "provider_type": fb_provider.provider_type,
                        "base_url": fb_provider.base_url,
                        "model_code": fb_model.model_code,
                        "display_name": fb_model.display_name,
                        "supports_reasoning": fb_model.supports_reasoning,
                        "supports_tools": fb_model.supports_tools,
                        "supports_vision": fb_model.supports_vision,
                        "max_output_tokens": fb_model.max_output_tokens,
                        "effective_params": fb_effective_params,
                    }

    runtime_settings = AgentRuntimeSettings.model_validate(agent.runtime_settings_json or {}).model_dump()
    if enable_web_search_override is not None:
        runtime_settings["enable_web_search"] = bool(enable_web_search_override)
    if enable_code_interpreter_override is not None:
        runtime_settings["enable_code_interpreter"] = bool(enable_code_interpreter_override)
    approval_policy = runtime_settings["approval_policy"]

    # 合并智能体团队成员与共享资产（确保团队成员永不被 Top-K 截断，团队知识库与技能自动共享）
    effective_extra_subagents: list[str] = list(extra_subagent_uids or [])
    effective_extra_kbs: list[str] = list(extra_kb_uids or [])
    effective_extra_skills: list[str] = list(extra_skill_uids or [])
    auth_team_kbs: set[str] = {str(u).strip() for u in (team_authorized_kb_uids or []) if str(u).strip()}
    auth_team_skills: set[str] = {str(u).strip() for u in (team_authorized_skill_uids or []) if str(u).strip()}
    team_member_meta_by_uid: dict[str, dict[str, Any]] = {}
    if team_context:
        for tm in team_context.get("members") or []:
            t_uid = str(tm.get("agent_uid") or "")
            if t_uid:
                team_member_meta_by_uid[t_uid] = tm
                if t_uid not in effective_extra_subagents:
                    effective_extra_subagents.append(t_uid)
        for m_uid in team_context.get("member_agent_uids") or []:
            if m_uid and m_uid not in effective_extra_subagents:
                effective_extra_subagents.append(m_uid)
        for kb_uid in team_context.get("shared_kb_uids") or []:
            clean_kb = str(kb_uid).strip()
            if clean_kb:
                auth_team_kbs.add(clean_kb)
                if clean_kb not in effective_extra_kbs:
                    effective_extra_kbs.append(clean_kb)
        for sk_uid in team_context.get("shared_skill_uids") or []:
            clean_sk = str(sk_uid).strip()
            if clean_sk:
                auth_team_skills.add(clean_sk)
                if clean_sk not in effective_extra_skills:
                    effective_extra_skills.append(clean_sk)
    for kb_uid in sorted(auth_team_kbs):
        if kb_uid not in effective_extra_kbs:
            effective_extra_kbs.append(kb_uid)
    for sk_uid in sorted(auth_team_skills):
        if sk_uid not in effective_extra_skills:
            effective_extra_skills.append(sk_uid)

    # 动态匹配可用子 Agent（排除自身及当前调用链祖先，防止循环委派，并按调用者权限隔离私有 Agent）
    user_pinned_uids = set(extra_subagent_uids or [])
    excluded = {agent_uid} | set(exclude_agent_uids or set())
    available = await load_available_subagents(db, exclude_agent_uids=excluded, actor=actor)
    routing = match_subagents_for_message(user_message, available, pinned_agent_uids=effective_extra_subagents)
    subagents = routing["matched_candidates"]
    if team_member_meta_by_uid:
        for sub in subagents:
            tm = team_member_meta_by_uid.get(sub.get("agent_uid") or "")
            if tm:
                sub["team_member"] = True
                sub["team_role_title"] = tm.get("role_title") or sub.get("name")
                sub["team_role_kind"] = tm.get("role_kind") or "specialist"
                sub["team_responsibility"] = tm.get("responsibility") or ""
                if sub.get("agent_uid") not in user_pinned_uids:
                    sub["pinned"] = False
                    sub["match_source"] = "team_member"
                    reasons = [r for r in (sub.get("match_reasons") or []) if r != "用户 @ 点名"]
                    reasons.insert(0, f"团队成员 · {sub['team_role_title']}")
                    sub["match_reasons"] = reasons
    actual_pinned_uids = [u for u in (routing.get("pinned_uids") or []) if u in user_pinned_uids]
    subagent_routing = {
        "strategy": routing["strategy"],
        "total_available": routing["total_available"],
        "selected_count": routing["selected_count"],
        "pinned_count": len(actual_pinned_uids),
        "pinned_uids": actual_pinned_uids,
        "recommended_uids": routing["recommended_uids"],
        "items": routing["items"],
    }

    agent_bound_tools: list[dict] = []
    tool_bindings = (
        await db.execute(
            select(AgentToolBinding)
            .where(AgentToolBinding.agent_uid == agent_uid, AgentToolBinding.is_enabled.is_(True))
            .order_by(AgentToolBinding.sort_order.asc())
        )
    ).scalars().all()
    for tb in tool_bindings:
        tool = (
            await db.execute(
                select(ToolDefinition).where(
                    ToolDefinition.tool_uid == tb.tool_uid,
                    ToolDefinition.is_enabled.is_(True),
                    ToolDefinition.is_deleted == 0,
                )
            )
        ).scalars().first()
        if not tool or tool.callability in {ToolCallability.DISABLED, ToolCallability.MISCONFIGURED}:
            continue
        effective_approval = resolve_effective_approval(
            approval_policy=approval_policy,
            binding_override=tb.requires_approval_override,
            default_requires_approval=tool.default_requires_approval,
            risk_level=tool.risk_level,
        )
        agent_bound_tools.append(
            {
                "tool_uid": tool.tool_uid,
                "code": tool.code,
                "name": tool.name,
                "description": tool.description,
                "source_type": tool.source_type,
                "execution_type": tool.execution_type,
                "risk_level": tool.risk_level,
                "default_requires_approval": bool(tool.default_requires_approval),
                "effective_requires_approval": effective_approval,
                "timeout_seconds": tool.timeout_seconds,
                "input_schema_json": tool.input_schema_json or {},
                "execution_config_json": tool.execution_config_json or {},
                "parameter_overrides": tb.parameter_overrides_json or {},
                "tags": list(tool.tags_json or []),
            }
        )

    tool_pool_stmt = (
        select(ToolDefinition)
        .where(
            ToolDefinition.is_enabled.is_(True),
            ToolDefinition.is_deleted == 0,
            ToolDefinition.is_builtin.is_(False),
        )
        .order_by(ToolDefinition.id.asc())
    )
    if non_admin_actor is not None:
        tool_pool_stmt = tool_pool_stmt.where(
            or_(ToolDefinition.owner_id == non_admin_actor.id, ToolDefinition.owner_id.is_(None))
        )
    all_enabled_tools = (await db.execute(tool_pool_stmt)).scalars().all()
    tool_route_result = resolve_tool_candidates_for_turn(
        user_message=user_message,
        agent_bound_specs=agent_bound_tools,
        pinned_user_uids=extra_tool_uids,
        all_enabled_tools=list(all_enabled_tools),
        approval_policy=approval_policy,
    )
    tools = tool_route_result["selected_tools"]
    tool_routing = tool_route_result["tool_routing"]

    agent_bound_mcps: list[dict] = []
    mcp_bindings = (
        await db.execute(
            select(AgentMcpBinding)
            .where(AgentMcpBinding.agent_uid == agent_uid, AgentMcpBinding.is_enabled.is_(True))
            .order_by(AgentMcpBinding.sort_order.asc())
        )
    ).scalars().all()
    for mb in mcp_bindings:
        mcp = (
            await db.execute(
                select(McpServer).where(
                    McpServer.mcp_uid == mb.mcp_uid,
                    McpServer.is_enabled.is_(True),
                    McpServer.is_deleted == 0,
                )
            )
        ).scalars().first()
        if not mcp:
            continue
        agent_bound_mcps.append(
            {
                "mcp_uid": mcp.mcp_uid,
                "code": mcp.code,
                "name": mcp.name,
                "description": mcp.description or "",
                "transport_type": mcp.transport_type,
                "endpoint_url": mcp.endpoint_url,
                "allowed_tool_names": mb.allowed_tool_names_json,
                "blocked_tool_names": mb.blocked_tool_names_json or [],
                "approval_tool_names": mb.approval_tool_names_json or [],
                "default_requires_approval": mcp.default_requires_approval,
                "timeout_seconds": mcp.timeout_seconds,
            }
        )

    mcp_pool_stmt = select(McpServer).where(McpServer.is_enabled.is_(True), McpServer.is_deleted == 0).order_by(McpServer.id.asc())
    if non_admin_actor is not None:
        mcp_pool_stmt = mcp_pool_stmt.where(or_(McpServer.owner_id == non_admin_actor.id, McpServer.owner_id.is_(None)))
    all_enabled_mcps = (await db.execute(mcp_pool_stmt)).scalars().all()
    mcp_route_result = resolve_mcp_candidates_for_turn(
        user_message=user_message,
        agent_bound_specs=agent_bound_mcps,
        pinned_user_uids=extra_mcp_uids,
        all_enabled_mcps=list(all_enabled_mcps),
    )
    mcp_servers = mcp_route_result["selected_mcps"]
    mcp_routing = mcp_route_result["mcp_routing"]

    agent_bound_skills: list[dict] = []
    skill_bindings = (
        await db.execute(
            select(AgentSkillBinding)
            .where(AgentSkillBinding.agent_uid == agent_uid, AgentSkillBinding.is_enabled.is_(True))
            .order_by(AgentSkillBinding.sort_order.asc())
        )
    ).scalars().all()
    for sb in skill_bindings:
        skill = (
            await db.execute(
                select(SkillDefinition).where(
                    SkillDefinition.skill_uid == sb.skill_uid,
                    SkillDefinition.is_enabled.is_(True),
                    SkillDefinition.is_deleted == 0,
                )
            )
        ).scalars().first()
        if skill:
            agent_bound_skills.append(
                {
                    "skill_uid": skill.skill_uid,
                    "code": skill.code,
                    "name": skill.name,
                    "load_mode": sb.load_mode,
                    "description": skill.description or "",
                    "instructions_markdown": skill.instructions_markdown,
                    "package_uri": skill.package_uri,
                    "package_manifest": list(skill.package_manifest_json or []),
                    "scripts_require_approval": bool(skill.scripts_require_approval),
                    "tags": list(skill.tags_json or []),
                }
            )

    skill_pool_stmt = (
        select(SkillDefinition)
        .where(SkillDefinition.is_enabled.is_(True), SkillDefinition.is_deleted == 0)
        .order_by(SkillDefinition.id.asc())
    )
    if non_admin_actor is not None:
        skill_conds = [SkillDefinition.owner_id == non_admin_actor.id, SkillDefinition.owner_id.is_(None)]
        if auth_team_skills:
            skill_conds.append(SkillDefinition.skill_uid.in_(sorted(auth_team_skills)))
        skill_pool_stmt = skill_pool_stmt.where(or_(*skill_conds))
    all_enabled_skills = (await db.execute(skill_pool_stmt)).scalars().all()
    skill_route_result = resolve_skill_candidates_for_turn(
        user_message=user_message,
        agent_bound_specs=agent_bound_skills,
        pinned_user_uids=effective_extra_skills,
        all_enabled_skills=list(all_enabled_skills),
    )
    skills = skill_route_result["selected_skills"]
    skill_routing = skill_route_result["skill_routing"]

    agent_bound_kbs: list[dict] = []
    kb_bindings = (
        await db.execute(
            select(AgentKbBinding)
            .where(AgentKbBinding.agent_uid == agent_uid, AgentKbBinding.is_enabled.is_(True))
            .order_by(AgentKbBinding.sort_order.asc())
        )
    ).scalars().all()
    for kb_b in kb_bindings:
        kb = (
            await db.execute(
                select(KnowledgeBase).where(
                    KnowledgeBase.kb_uid == kb_b.kb_uid,
                    KnowledgeBase.is_enabled.is_(True),
                    KnowledgeBase.is_deleted == 0,
                )
            )
        ).scalars().first()
        if kb:
            agent_bound_kbs.append(
                {
                    "kb_uid": kb.kb_uid,
                    "code": kb.code,
                    "name": kb.name,
                    "description": kb.description or "",
                    "retrieval_mode": kb_b.retrieval_mode_override or kb.default_retrieval_mode,
                    "top_k": kb_b.top_k,
                    "score_threshold": kb_b.score_threshold,
                }
            )

    kb_pool_stmt = (
        select(KnowledgeBase)
        .where(KnowledgeBase.is_enabled.is_(True), KnowledgeBase.is_deleted == 0)
        .order_by(KnowledgeBase.id.asc())
    )
    if non_admin_actor is not None:
        kb_conds = [KnowledgeBase.owner_id == non_admin_actor.id, KnowledgeBase.owner_id.is_(None)]
        if auth_team_kbs:
            kb_conds.append(KnowledgeBase.kb_uid.in_(sorted(auth_team_kbs)))
        kb_pool_stmt = kb_pool_stmt.where(or_(*kb_conds))
    all_enabled_kbs = (await db.execute(kb_pool_stmt)).scalars().all()
    doc_filenames_by_kb: dict[str, list[str]] = {}
    if all_enabled_kbs:
        enabled_kb_uids = [k.kb_uid for k in all_enabled_kbs]
        doc_rows = (
            await db.execute(
                select(KbDocument.kb_uid, KbDocument.filename).where(
                    KbDocument.kb_uid.in_(enabled_kb_uids),
                    KbDocument.is_deleted == 0,
                )
            )
        ).all()
        for doc_kb_uid, doc_filename in doc_rows:
            doc_filenames_by_kb.setdefault(str(doc_kb_uid), []).append(str(doc_filename))

    kb_route_result = resolve_kb_candidates_for_turn(
        user_message=user_message,
        agent_bound_specs=agent_bound_kbs,
        pinned_user_uids=effective_extra_kbs,
        all_enabled_kbs=list(all_enabled_kbs),
        doc_filenames_by_kb=doc_filenames_by_kb,
    )
    knowledge_bases = kb_route_result["selected_kbs"]
    kb_routing = kb_route_result["kb_routing"]

    effective_params = {}
    if model and model.default_params_json:
        effective_params.update(model.default_params_json)
    if agent.model_params_override_json:
        effective_params.update(agent.model_params_override_json)

    return {
        "schema_version": 1,
        "agent": {
            "agent_uid": agent.agent_uid,
            "code": agent.code,
            "name": agent.name,
            "is_default": agent.is_default,
            "config_version": agent.config_version,
        },
        "model": {
            "model_uid": model.model_uid if model else agent.model_uid,
            "provider_uid": provider.provider_uid if provider else "",
            "provider_code": provider.code if provider else "",
            "provider_type": provider.provider_type if provider else "openai_compatible",
            "base_url": provider.base_url if provider else None,
            "model_code": model.model_code if model else "yp-demo-multi-agent",
            "display_name": model.display_name if model else agent.model_uid,
            "supports_reasoning": model.supports_reasoning if model else True,
            "supports_tools": model.supports_tools if model else True,
            "supports_vision": model.supports_vision if model else False,
            "max_output_tokens": model.max_output_tokens if model else None,
            "effective_params": effective_params,
            "fallback_model_uid": agent.fallback_model_uid,
        },
        "fallback_model": fallback_model_snapshot,
        "instructions": {
            "system_prompt": agent.system_prompt or "",
            "prompt_merge_strategy": agent.prompt_merge_strategy,
        },
        "runtime_settings": runtime_settings,
        "subagent_routing": subagent_routing,
        "subagents": subagents,
        "tool_routing": tool_routing,
        "tools": tools,
        "mcp_routing": mcp_routing,
        "mcp_servers": mcp_servers,
        "skill_routing": skill_routing,
        "skills": skills,
        "kb_routing": kb_routing,
        "knowledge_bases": knowledge_bases,
        "team": team_context,
        "team_shared_instructions": team_shared_instructions,
    }
