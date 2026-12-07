# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 17:22:57
# @Author  : yangyuexiong
# @File    : agent_revisions.py

"""在配置写入事务内固定 Agent 设置及关联。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agents.agent_config import AgentConfig
from app.models.agents.agent_revision import AgentRevision
from app.schemas.agents.agent import AgentCreateIn, AgentOut
from app.services.agents.agent_mcp import connection_selection_output
from app.services.knowledge.knowledge import agent_knowledge_ids
from app.services.skills.skills import agent_skill_rows
from app.services.tools.user_tools import agent_tool_rows


async def save_agent_revision(db: AsyncSession, agent: AgentConfig, editor_id: int, restored_from: int | None = None) -> None:
    """记录当前配置和固定版本，随 Agent 的写入共同提交。"""
    await db.flush()
    await db.refresh(agent)
    config = AgentOut.model_validate(agent).model_dump(mode="json", include=set(AgentCreateIn.model_fields) | {"prompt_version"})
    skills = await agent_skill_rows(db, agent.id)
    config["skill_ids"] = [row.skill_id for row in skills]
    config["skill_versions"] = {str(row.skill_id): row.skill_version for row in skills}
    direct = await agent_tool_rows(db, agent.id, direct_only=True)
    config["tool_ids"] = [row.tool_id for row in direct]
    config["tool_versions"] = {str(row.tool_id): row.tool_version for row in direct}
    config["mcp_connections"] = await connection_selection_output(db, agent.id)
    config["knowledge_base_ids"] = await agent_knowledge_ids(db, agent.id)
    db.add(AgentRevision(agent_id=agent.id, version=agent.version, editor_id=editor_id, restored_from=restored_from, config=config))
