# -*- coding: utf-8 -*-
# @Time    : 2026-10-20 14:55:26
# @Author  : yangyuexiong
# @File    : __init__.py

# 新增模型后，请在这里导入，供 Alembic 自动发现
from app.models.workspace.workspace_thread import (
    ModelOrganizationDailyBudget,
    ModelUserDailyBudget,
    ModelUserMonthlyBudget,
    WorkspaceDispatchProjection,
    WorkspaceMemberProjection,
    WorkspaceModelReservation,
    WorkspacePageProjection,
    WorkspaceSnapshotRevision,
    WorkspaceThread,
    WorkspaceTurnBudget,
    WorkspaceTurnProjection,
)
from app.models.workflows.workflow import Workflow
from app.models.identity.admin import Admin
from app.models.scheduler.aps_task import ApsTask
from app.models.identity.auth_session import AuthSession
from app.models.identity.personal_api_key import PersonalApiKey
from app.models.identity.auth_attempt import AuthAttempt
from app.models.identity.audit_event import AuditEvent
from app.models.models.provider_connection import ProviderConnection
from app.models.models.provider_retry_cooldown import ProviderRetryCooldown
from app.models.memory.personal_memory import MemoryExtractionJob, MemorySettings, PersonalMemory, PersonalMemoryConflict, PersonalMemoryVersion
from app.models.models.model_catalog import ModelCatalog
from app.models.runs.model_call_record import ModelCallRecord
from app.models.runs.agent_run_public_history import AgentRunPublicHistory
from app.models.runs.agent_run import AgentRun
from app.models.agents.agent_config import AgentConfig
from app.models.agents.agent_revision import AgentRevision
from app.models.agents.prompt_history import PromptDataset, PromptEvaluation, PromptVersion
from app.models.agents.agent_share import AgentShare
from app.models.sessions.agent_session import AgentSession
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.runs.run_event_cursor import RunEventCursor
from app.models.runs.run_authorization import RunAuthorizationRevision
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.artifacts.agent_message_attachment import AgentMessageAttachment
from app.models.runs.run_approval import RunApproval
from app.models.runs.run_mcp_resource import RunMcpSessionLease
from app.models.runs.run_worker_heartbeat import RunWorkerHeartbeat
from app.models.artifacts.artifact import Artifact
from app.models.artifacts.artifact_source import ArtifactSource
from app.models.artifacts.run_artifact_read import RunArtifactRead
from app.models.skills.skill import Skill, SkillVersion, AgentSkill, RunSkill
from app.models.tools.script_test_job import ScriptTestJob
from app.models.skills.skill_template import SkillTemplate
from app.models.skills.skill_package import SkillDraft, SkillVersionFile, SkillScript
from app.models.tools.tool_execution import ToolExecutionGate, ToolExecutionLease
from app.models.mcp.mcp_elicitation import McpElicitation
from app.models.mcp.mcp_connection import AgentMcpTool, McpConnection, McpConnectionShare, McpOAuthGrant, McpOperation
from app.models.tools.tool import UserTool, UserToolVersion, AgentTool, RunTool, ToolInvocation

__all__ = [
    "WorkspaceThread",
    "WorkspaceDispatchProjection",
    "WorkspaceMemberProjection",
    "WorkspaceSnapshotRevision",
    "WorkspaceTurnProjection",
    "WorkspaceTurnBudget",
    "ModelOrganizationDailyBudget",
    "ModelUserDailyBudget",
    "ModelUserMonthlyBudget",
    "WorkspaceModelReservation",
    "WorkspacePageProjection",
    "Workflow",
    "PromptDataset",
    "PromptEvaluation",
    "PromptVersion",
    "McpElicitation",
    "McpConnection",
    "McpConnectionShare",
    "McpOAuthGrant",
    "AgentMcpTool",
    "McpOperation",
    "ScriptTestJob",
    "SkillTemplate",
    "SkillDraft",
    "SkillVersionFile",
    "SkillScript",
    "Admin",
    "ApsTask",
    "AuthSession",
    "PersonalApiKey",
    "AuthAttempt",
    "AuditEvent",
    "ProviderConnection",
    "ProviderRetryCooldown",
    "MemorySettings",
    "MemoryExtractionJob",
    "PersonalMemory",
    "PersonalMemoryConflict",
    "PersonalMemoryVersion",
    "ModelCatalog",
    "ModelCallRecord",
    "AgentRun",
    "AgentRunPublicHistory",
    "AgentConfig",
    "AgentRevision",
    "AgentShare",
    "AgentSession",
    "AgentRunEvent",
    "RunEventCursor",
    "RunAuthorizationRevision",
    "AgentRunMessage",
    "AgentMessageAttachment",
    "RunApproval",
    "RunMcpSessionLease",
    "RunWorkerHeartbeat",
    "Artifact",
    "ArtifactSource",
    "RunArtifactRead",
    "Skill",
    "SkillVersion",
    "AgentSkill",
    "RunSkill",
    "UserTool",
    "UserToolVersion",
    "AgentTool",
    "RunTool",
    "ToolInvocation",
    "ToolExecutionGate",
    "ToolExecutionLease",
]

from app.models.knowledge.knowledge import (
    KnowledgeBase,
    KnowledgeShare,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeIndex,
    KnowledgeChunk,
    KnowledgeJob,
    AgentKnowledgeBase,
    RunKnowledgeBase,
    KnowledgeRetrieval,
    KnowledgeEnrichmentCache,
)

__all__ += [
    "KnowledgeBase",
    "KnowledgeShare",
    "KnowledgeDocument",
    "KnowledgeDocumentVersion",
    "KnowledgeIndex",
    "KnowledgeChunk",
    "KnowledgeJob",
    "AgentKnowledgeBase",
    "RunKnowledgeBase",
    "KnowledgeRetrieval",
    "KnowledgeEnrichmentCache",
]
