# @Time    : 2026-12-10 15:57:00
# @Author  : yangyuexiong
# @File    : __init__.py

# 新增模型后，请在这里导入，供 Alembic 自动发现
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.apps.published_app import PublishedApp
from app.models.aps_task import ApsTask
from app.models.auth.api_key import ApiKey
from app.models.automations.scheduled_task import ScheduledTask
from app.models.inbox.inbox_item_state import InboxItemState
from app.models.knowledge.agent_kb_binding import AgentKbBinding
from app.models.knowledge.kb_chunk import KbChunk
from app.models.knowledge.kb_document import KbDocument
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.llm.model_config import ModelConfig
from app.models.llm.model_provider import ModelProvider
from app.models.prompts.prompt_template import PromptTemplate
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.runs.run_event import RunEvent
from app.models.runs.run_interrupt import RunInterrupt
from app.models.runs.run_plan_task import RunPlanTask
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.models.sessions.session_share import SessionShare
from app.models.skills.agent_skill_binding import AgentSkillBinding
from app.models.skills.skill_definition import SkillDefinition
from app.models.teams.agent_team import AgentTeam
from app.models.tools.agent_mcp_binding import AgentMcpBinding
from app.models.tools.agent_tool_binding import AgentToolBinding
from app.models.tools.mcp_server import McpServer
from app.models.tools.sandbox_audit import SandboxAudit
from app.models.tools.tool_definition import ToolDefinition
from app.models.workshop.workshop_project import WorkshopProject
from app.models.workshop.workshop_section import WorkshopSection

__all__ = [
    "Admin",
    "AgentKbBinding",
    "AgentMcpBinding",
    "AgentProfile",
    "AgentRun",
    "AgentSession",
    "AgentSkillBinding",
    "AgentTeam",
    "AgentToolBinding",
    "ApiKey",
    "ApsTask",
    "Attachment",
    "InboxItemState",
    "KbChunk",
    "KbDocument",
    "KnowledgeBase",
    "McpServer",
    "ModelConfig",
    "ModelProvider",
    "PromptTemplate",
    "PublishedApp",
    "RunArtifact",
    "RunEvent",
    "RunInterrupt",
    "RunPlanTask",
    "RunToolInvocation",
    "SandboxAudit",
    "ScheduledTask",
    "SessionMessage",
    "SessionShare",
    "SkillDefinition",
    "ToolDefinition",
    "WorkshopProject",
    "WorkshopSection",
]
