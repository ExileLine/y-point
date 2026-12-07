# -*- coding: utf-8 -*-
# @Time    : 2026-11-17 10:08:18
# @Author  : yangyuexiong
# @File    : ag_ui.py

"""标准 AG-UI HTTP/SSE 入口，复用平台会话授权、幂等提交与 Worker。"""

from ag_ui.core import RunAgentInput
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import run_defaults
from app.api.v1.runs import build_run_stream
from app.core.response import api_response
from app.core.security import get_execution_admin
from app.db.session import get_db_session
from app.services.ag_ui import ag_ui_submission
from app.models.identity.admin import Admin
from app.services.runs.run_manager import RunDefaults

router = APIRouter(prefix="/agents/{agent_id}/ag-ui", tags=["ag-ui"])


@router.get("/capabilities", summary="读取 AG-UI 支持范围")
async def capabilities(agent_id: int, actor: Admin = Depends(get_execution_admin), db: AsyncSession = Depends(get_db_session)):
    """准确声明当前标准子集与版本化恢复扩展，不授予客户端工具执行权限。"""
    return JSONResponse(await ag_ui_submission.capabilities(agent_id, actor, db))


@router.get("/threads/{session_id}", summary="读取标准入口所需的公开会话历史")
async def thread_history(agent_id: int, session_id: str, actor: Admin = Depends(get_execution_admin), db: AsyncSession = Depends(get_db_session)):
    """让通用协议客户端使用准确的服务器公开历史与会话版本。"""
    data = await ag_ui_submission.thread_history(agent_id, session_id, actor, db)
    response = api_response(data=data)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("", summary="以 AG-UI RunAgentInput 提交或恢复运行并订阅 SSE")
async def run_agent(
    agent_id: int,
    body: RunAgentInput,
    request: Request,
    actor: Admin = Depends(get_execution_admin),
    db: AsyncSession = Depends(get_db_session),
    defaults: RunDefaults = Depends(run_defaults),
):
    """按可选会话版本或旧完整历史校验提交，继续由服务器管理执行上下文。"""
    run_id, cursor = await ag_ui_submission.submit_agent_run(
        agent_id,
        body,
        uses_personal_key=bool(getattr(request.state, "personal_api_key_id", None)),
        actor=actor,
        db=db,
        defaults=defaults,
    )
    response = await build_run_stream(run_id, request, actor, db, after=cursor, stop_at_interrupt=True)
    response.headers["X-Y-Point-Run-ID"] = run_id
    response.headers["X-Y-Point-After"] = str(cursor)
    return response
