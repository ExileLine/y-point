# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:43:20
# @Author  : yangyuexiong
# @File    : run_access.py

"""运行接口共用的所有者与来源授权检查。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.models.runs.agent_run import AgentRun
from app.services.agents.agent_access import can_access_run_agent
from app.services.runs.run_manager import RunNotFoundError, get_owned_run
from app.services.workspace.workspace_handoff import can_read_workspace_sources


async def require_readable_run(db: AsyncSession, run_id: str, owner_id: int) -> AgentRun:
    """将不存在或跨用户运行统一映射为公开的 404 错误。"""
    try:
        run = await get_owned_run(db, run_id, owner_id)
    except RunNotFoundError:
        raise CustomException(status_code=404, custom_code=10002, detail="运行不存在") from None
    if not await can_access_run_agent(db, run.agent_id, owner_id) or not await can_read_workspace_sources(db, run):
        raise CustomException(status_code=404, custom_code=10002, detail="运行不存在")
    return run
