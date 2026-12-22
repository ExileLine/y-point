# @Time    : 2026-12-10 17:30:00
# @Author  : yangyuexiong
# @File    : agents.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.runtime.engine.subagent_matcher import load_available_subagents
from app.schemas.agents.agent import (
    AgentCreateIn,
    AgentUpdateIn,
    KbBindingItemIn,
    McpBindingItemIn,
    SkillBindingItemIn,
    ToolBindingItemIn,
)
from app.services.agents import agent_service

router = APIRouter(prefix="/agents", tags=["Agent 管理"])


@router.get("", summary="分页查询 Agent 列表")
async def get_agents(
    q: str | None = Query(default=None, description="按名称、编码或简介搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回未删除的 Agent 配置列表（不含 system_prompt 大字段）。"""
    return api_response(data=await agent_service.list_agents(db, q=q, page=page, page_size=page_size, actor=admin))


@router.post("", summary="创建 Agent")
async def create_agent(
    payload: AgentCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """创建新的业务 Agent 配置。"""
    return api_response(http_code=201, code=201, data=await agent_service.create_agent(db, payload, admin.id, actor=admin))


@router.get("/mentionable", summary="查询可供 @ 点名协同的子 Agent 列表")
async def get_mentionable_agents(
    exclude_agent_uid: str | None = Query(default=None, description="排除的当前主 Agent UID"),
    q: str | None = Query(default=None, description="按名称、编码、简介、标签或能力搜索"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回当前用户有权限在输入框通过 @ 点名协同的已启用子 Agent 及其能力摘要。"""
    excluded = {exclude_agent_uid.strip()} if exclude_agent_uid and exclude_agent_uid.strip() else set()
    items = await load_available_subagents(db, exclude_agent_uids=excluded, actor=admin)
    keyword = (q or "").strip().lower()
    if keyword:
        filtered = []
        for item in items:
            caps = item.get("capabilities_summary") or {}
            haystack = " ".join(
                [
                    str(item.get("name") or ""),
                    str(item.get("code") or ""),
                    str(item.get("delegation_description") or ""),
                    " ".join(str(t) for t in (item.get("tags") or [])),
                    " ".join(str(x) for x in (caps.get("tools") or [])),
                    " ".join(str(x) for x in (caps.get("skills") or [])),
                    " ".join(str(x) for x in (caps.get("knowledge_bases") or [])),
                ]
            ).lower()
            if keyword in haystack:
                filtered.append(item)
        items = filtered
    return api_response(data={"items": items})


@router.post("/{agent_uid}/clone", summary="一键克隆 Agent 为个人私有副本")
async def clone_agent(
    agent_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将当前用户可见的任意 Agent 一键克隆为本人可自由编辑的私有副本。"""
    return api_response(
        http_code=201,
        code=201,
        data=await agent_service.clone_agent(db, agent_uid, actor=admin),
        message="已克隆为你的私有 Agent",
    )


@router.get("/{agent_uid}", summary="查询 Agent 详情")
async def get_agent(
    agent_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回指定 Agent 完整配置及全部资源绑定。"""
    return api_response(data=await agent_service.get_agent_detail(db, agent_uid, actor=admin))


@router.put("/{agent_uid}", summary="保存 Agent 配置")
async def update_agent(
    agent_uid: str,
    payload: AgentUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """按乐观锁版本保存 Agent 配置。"""
    return api_response(data=await agent_service.update_agent(db, agent_uid, payload, actor=admin))


@router.delete("/{agent_uid}", summary="删除 Agent")
async def delete_agent(
    agent_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除非默认 Agent。"""
    await agent_service.delete_agent(db, agent_uid, actor=admin)
    return api_response(code=204)


@router.put("/{agent_uid}/tools", summary="保存工具绑定")
async def put_tools(
    agent_uid: str,
    items: list[ToolBindingItemIn],
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """原子更新 Agent 的工具绑定列表。"""
    return api_response(data=await agent_service.replace_tool_bindings(db, agent_uid, items, actor=admin))


@router.put("/{agent_uid}/mcp-servers", summary="保存 MCP Server 绑定")
async def put_mcp_servers(
    agent_uid: str,
    items: list[McpBindingItemIn],
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """原子更新 Agent 的 MCP Server 绑定列表。"""
    return api_response(data=await agent_service.replace_mcp_bindings(db, agent_uid, items, actor=admin))


@router.put("/{agent_uid}/skills", summary="保存技能绑定")
async def put_skills(
    agent_uid: str,
    items: list[SkillBindingItemIn],
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """原子更新 Agent 的技能绑定列表。"""
    return api_response(data=await agent_service.replace_skill_bindings(db, agent_uid, items, actor=admin))


@router.put("/{agent_uid}/knowledge-bases", summary="保存知识库绑定")
async def put_knowledge_bases(
    agent_uid: str,
    items: list[KbBindingItemIn],
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """原子更新 Agent 的知识库绑定列表。"""
    return api_response(data=await agent_service.replace_kb_bindings(db, agent_uid, items, actor=admin))
