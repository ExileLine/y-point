# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 10:07:43
# @Author  : yangyuexiong
# @File    : run_access_monitor.py

"""运行租约监视和 MCP 会话保活共用的授权复核。"""

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import ToolInvocationState
from app.models.identity.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_authorization import RunAuthorizationRevision
from app.models.tools.tool import ToolInvocation
from app.services.agents.agent_access import can_access_run_agent
from app.services.mcp.mcp_policy import McpApprovalSettings
from app.services.models.model_availability import can_use_run_model
from app.services.skills.skills import run_skill_paths_authorized
from app.services.tools.user_tools import load_run_tools
from app.services.workspace.workspace_handoff import can_read_workspace_sources


type VerifiedRunResources = tuple[int, frozenset[int], bool, McpApprovalSettings | None]


async def revalidate_run_access(
    db: AsyncSession,
    run: AgentRun,
    session_tools: set[int],
    skill_names: frozenset[str],
    verified: VerifiedRunResources | None,
    approval_settings: Callable[[], McpApprovalSettings],
    *,
    running: bool,
) -> tuple[bool, VerifiedRunResources | None]:
    """两种调度状态共同复核账户、Agent、模型及固定工具授权。"""
    user = await db.get(Admin, run.owner_id)
    if (
        user is None
        or user.status != 1
        or user.is_deleted != 0
        or not await can_access_run_agent(db, run.agent_id, run.owner_id)
        or (session_tools or not running) and not await can_use_run_model(db, run.model_id)
        or running and not await can_read_workspace_sources(db, run)
    ):
        return True, None
    used = await db.scalars(
        select(ToolInvocation.tool_id)
        .where(ToolInvocation.run_id == run.id, ToolInvocation.state == ToolInvocationState.RUNNING)
        .distinct(),
    ) if running else ()
    tool_ids = session_tools.union(used)
    if not tool_ids and not skill_names:
        return False, None
    revision = await db.scalar(select(RunAuthorizationRevision.revision).where(RunAuthorizationRevision.id == 1))
    current_approval = approval_settings() if tool_ids else None
    current = None if revision is None else (
        revision,
        frozenset(tool_ids),
        bool(run.require_mcp_approval),
        current_approval,
    )
    if current is not None and current == verified:
        return False, current
    if not await run_skill_paths_authorized(db, run.id, run.owner_id, skill_names):
        return True, None
    try:
        await load_run_tools(db, run.id, run.owner_id, tool_ids=tool_ids, approval_settings=current_approval)
    except CustomException:
        return True, None
    return False, current
