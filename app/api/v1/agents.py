# -*- coding: utf-8 -*-
# @Time    : 2026-10-26 11:00:31
# @Author  : yangyuexiong
# @File    : agents.py

"""当前用户的私有 Agent 配置管理。"""


from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import agent_runtime_settings, deployment_config
from app.core.config import BaseConfig
from app.schemas.runtime_limits import RuntimeLimitsOut
from app.schemas.mcp.mcp_connection import AgentToolUpgradeIn
from app.services.artifacts.artifact_store import MAX_FILES
from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.services.agents import agent_catalog
from app.models.identity.admin import Admin
from app.schemas.agents.agent import AgentCreateIn, AgentRestoreIn, AgentShareIn, AgentUpdateIn



router = APIRouter(prefix="/agents", tags=["agents"])


@router.get("/runtime-limits", summary="查询附件限额及运行参数默认值")
async def runtime_limits(_admin: Admin = Depends(get_current_admin), config: BaseConfig = Depends(deployment_config)):
    """仅向已登录用户返回页面所需的业务限额，不公开环境配置或密钥。"""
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


@router.post("", summary="创建私有智能体", dependencies=[Depends(agent_runtime_settings)])
async def create_agent(body: AgentCreateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """验证默认模型后保存当前用户的私有 Agent 配置。"""
    return api_response(http_code=201, code=201, datetime_format=False, data=await agent_catalog.create_agent(body, actor, db))


@router.get("", summary="分页查询我的智能体")
async def list_agents(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    q: str | None = Query(None, description="按名称和描述搜索，先筛选再分页"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅分页展示当前用户未删除的 Agent 配置。"""
    return api_response(datetime_format=False, data=await agent_catalog.list_agents(page, page_size, actor, db, q=q))


@router.get("/shared", summary="查询共享给我的智能体")
async def list_shared_agents(actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """列出显式共享给当前用户且未删除的智能体安全资料。"""
    return api_response(is_pop=False, data=await agent_catalog.list_shared_agents(actor, db))


@router.get("/shared/{agent_id}", summary="查询共享智能体资料")
async def get_shared_agent(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """复核当前用户的使用授权后读取共享智能体安全资料。"""
    return api_response(datetime_format=False, data=await agent_catalog.get_shared_agent(agent_id, actor, db))


@router.get("/share-targets", summary="搜索可共享的用户")
async def search_share_targets(
    query: str = Query(min_length=2, max_length=64),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅按用户名搜索有效用户，不公开个人资料。"""
    return api_response(is_pop=False, data=await agent_catalog.search_share_targets(query, actor, db))


@router.get("/{agent_id}", summary="查询我的智能体详情")
async def get_agent(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """读取当前用户的指定 Agent 配置。"""
    return api_response(datetime_format=False, data=await agent_catalog.get_agent(agent_id, actor, db))


@router.get("/{agent_id}/shares", summary="查询智能体指定用户授权")
async def list_agent_shares(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """向智能体所有者列出显式获授权的用户。"""
    return api_response(is_pop=False, data=await agent_catalog.list_agent_shares(agent_id, actor, db))


@router.post("/{agent_id}/shares", summary="授权指定用户使用智能体")
async def grant_agent_share(agent_id: int, body: AgentShareIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """校验所有权和目标用户状态，幂等授予智能体使用权限并记录审计。"""
    return api_response(data=await agent_catalog.grant_agent_share(agent_id, body, actor, db))


@router.delete("/{agent_id}/shares/{user_id}", summary="撤销指定用户的智能体授权")
async def revoke_agent_share(agent_id: int, user_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """撤销指定用户的智能体使用权限，并请求取消其未结束运行。"""
    await agent_catalog.revoke_agent_share(agent_id, user_id, actor, db)
    return api_response(message='授权已撤销')


@router.put("/{agent_id}", summary="修改我的智能体", dependencies=[Depends(agent_runtime_settings)])
async def update_agent(agent_id: int, body: AgentUpdateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """使用期望版本原子更新配置，避免覆盖其他请求的编辑。"""
    return api_response(data=await agent_catalog.update_agent(agent_id, body, actor, db), datetime_format=False)


def _revision_response(data):
    """返回仅供所有者使用的配置，禁止缓存。"""
    response = api_response(data=data, is_pop=False, datetime_format=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("/{agent_id}/revisions", summary="分页查询智能体配置版本")
async def list_agent_revisions(
    agent_id: int,
    before: int | None = Query(default=None, ge=1, description="下一页版本游标"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅向所有者返回版本历史。"""
    return _revision_response(await agent_catalog.list_agent_revisions(agent_id, before, actor, db))


@router.get("/{agent_id}/revisions/{version}", summary="查看智能体历史配置")
async def get_agent_revision(agent_id: int, version: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅向所有者显示历史配置及固定关联。"""
    return _revision_response(await agent_catalog.get_agent_revision(agent_id, version, actor, db))


@router.post("/{agent_id}/revisions/{version}/restore", summary="将智能体恢复为新配置版本", dependencies=[Depends(agent_runtime_settings)])
async def restore_agent_revision(
    agent_id: int,
    version: int,
    body: AgentRestoreIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """复核资源的当前权限后复制历史设置，保留现有 Run 快照。"""
    response = api_response(data=await agent_catalog.restore_agent_revision(agent_id, version, body, actor, db), datetime_format=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.delete("/{agent_id}", summary="删除我的智能体")
async def delete_agent(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """逻辑删除当前用户的 Agent，保留配置记录供后续运行引用。"""
    await agent_catalog.delete_agent(agent_id, actor, db)
    return api_response(message='智能体已删除')


@router.get("/{agent_id}/tool-upgrades", summary="预览 Agent 工具版本升级")
async def preview_tool_upgrades(agent_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅所有者可预览，展示已授权工具的 Schema 与审批变化。"""
    return api_response(is_pop=False, data=await agent_catalog.preview_tool_upgrades(agent_id, actor, db))


@router.post("/{agent_id}/tool-upgrades", summary="确认并升级选定 Agent 工具版本")
async def confirm_tool_upgrades(
    agent_id: int, body: "AgentToolUpgradeIn", actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)
):
    """使用 Agent 期望版本和幂等回执，旧 Run 仍保留原工具版本。"""
    return api_response(is_pop=False, data=await agent_catalog.confirm_tool_upgrades(agent_id, body, actor, db))
