# -*- coding: utf-8 -*-
# @Time    : 2026-10-26 22:23:43
# @Author  : yangyuexiong
# @File    : agent_sessions.py

"""私有 Agent 的会话、运行提交和消息历史接口。"""



from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import deployment_config
from app.core.config import BaseConfig
from app.core.response import api_response
from app.core.security import get_current_admin, get_execution_admin
from app.db.session import get_db_session
from app.models.identity.admin import Admin
from app.services.sessions.agent_sessions import (
    check_session_attachments,
    create_agent_session,
    create_agent_session_branch,
    delete_agent_session,
    list_agent_session_runs,
    list_agent_sessions,
    revoke_agent_session_grants,
    session_output,
    update_agent_session,
)
from app.schemas.sessions.agent_session import (
    SessionCreateIn,
    SessionBranchIn,
    SessionAttachmentCheckIn,
    SessionUpdateIn,
)
from app.services.sessions.session_approval import session_policy_output
from app.services.sessions.session_runs import (
    require_agent_session,
    require_session_agent,
)
from app.services.runs.run_presentation import load_session_metrics
from app.services.sessions.session_models import session_model_options


router = APIRouter(prefix="/agents/{agent_id}/sessions", tags=["agent-sessions"])


@router.get("/{session_id}/approval-policy", summary="读取当前会话 MCP 放行策略")
async def get_session_approval_policy(agent_id: int, session_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅向仍有 Agent 使用权的会话所有者返回放行摘要。"""
    session = await require_agent_session(db, agent_id, session_id, actor.id)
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
    data = await revoke_agent_session_grants(db, agent_id, session_id, actor.id, expected_version, tool_id)
    return api_response(data=data)


@router.post("", summary="创建智能体会话")
async def create_session(agent_id: int, body: SessionCreateIn, actor: Admin = Depends(get_execution_admin), db: AsyncSession = Depends(get_db_session)):
    """为当前用户的已启用 Agent 创建独立检查点线程。"""
    session = await create_agent_session(db, agent_id, actor.id, body.title)
    return api_response(http_code=201, code=201, data=(await session_output(db, session)).model_dump(mode="json"), datetime_format=False)


@router.post("/{session_id}/runs/{run_id}/branches", summary="从终态检查点创建分支或重读选定附件")
async def create_branch(
    agent_id: int,
    session_id: str,
    run_id: str,
    body: SessionBranchIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    config: BaseConfig = Depends(deployment_config),
):
    """按客户端分支 ID 幂等创建新会话，固定来源与可公开的完整问答。"""
    branch, created = await create_agent_session_branch(
        db,
        agent_id,
        session_id,
        run_id,
        actor.id,
        str(body.branch_id),
        body.replay_artifact_id,
        config=config,
    )
    status = 201 if created else 200
    return api_response(http_code=status, code=status, data=(await session_output(db, branch)).model_dump(mode="json"), datetime_format=False)


@router.get("", summary="分页查询智能体会话")
async def list_sessions(
    agent_id: int,
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    archived: bool | None = Query(None, description="按归档状态筛选"),
    search: str | None = Query(None, max_length=128, description="按标题搜索"),
    actor: Admin = Depends(get_execution_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅返回当前用户在指定 Agent 下的可见会话。"""
    result = await list_agent_sessions(db, agent_id, actor.id, page, page_size, archived, search)
    return api_response(data=result.model_dump(mode="json"), datetime_format=False)


@router.get("/{session_id}", summary="查询智能体会话")
async def get_session(agent_id: int, session_id: str, actor: Admin = Depends(get_execution_admin), db: AsyncSession = Depends(get_db_session)):
    """返回当前用户拥有的会话、当前模型及执行线程 ID。"""
    session = await require_agent_session(db, agent_id, session_id, actor.id)
    return api_response(data=(await session_output(db, session)).model_dump(mode="json"), datetime_format=False)


@router.get("/{session_id}/models", summary="查询会话可切换模型")
async def list_session_models(agent_id: int, session_id: str, actor: Admin = Depends(get_execution_admin), db: AsyncSession = Depends(get_db_session)):
    """向会话所有者展示已验证文本模型和当前配置下的不可选原因。"""
    await require_agent_session(db, agent_id, session_id, actor.id)
    agent = await require_session_agent(db, agent_id, actor.id)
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
    session = await update_agent_session(db, agent_id, session_id, actor.id, body)
    return api_response(data=(await session_output(db, session)).model_dump(mode="json"), datetime_format=False)


@router.delete("/{session_id}", summary="删除智能体会话")
async def delete_session(agent_id: int, session_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """无未结束 Run 时逻辑删除会话，保留历史 Run 以供审计。"""
    await delete_agent_session(db, agent_id, session_id, actor.id)
    return api_response(message="会话已删除")


@router.post("/{session_id}/attachments/check", summary="检查本轮附件能否进入当前模型上下文")
async def check_attachments(
    agent_id: int,
    session_id: str,
    body: SessionAttachmentCheckIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    config: BaseConfig = Depends(deployment_config),
):
    """检查所有权、有效期、提取预算和视觉能力，不创建 Run 或调用模型。"""
    data = await check_session_attachments(db, agent_id, session_id, actor.id, body, max_bytes=config.ATTACHMENT_CONTEXT_MAX_BYTES)
    return api_response(data=data)


@router.get("/{session_id}/runs", summary="分页查询会话运行")
async def list_session_runs(
    agent_id: int,
    session_id: str,
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    actor: Admin = Depends(get_execution_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """供刷新和会话切换后找回已有 Run 及其状态。"""
    result = await list_agent_session_runs(db, agent_id, session_id, actor.id, page, page_size)
    return api_response(data=result.model_dump(mode="json"), datetime_format=False)


@router.get("/{session_id}/metrics", summary="查询整个会话累计耗时与用量")
async def get_session_metrics(agent_id: int, session_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """复核会话和 Agent 当前权限后汇总所有轮次，包含失败、取消和进行中的轮次。"""
    await require_agent_session(db, agent_id, session_id, actor.id)
    result = await load_session_metrics(db, actor.id, agent_id, session_id)
    response = api_response(data=result.model_dump(mode="json"), datetime_format=False)
    response.headers["Cache-Control"] = "no-store"
    return response
