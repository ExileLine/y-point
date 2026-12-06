# -*- coding: utf-8 -*-
# @Time    : 2026-10-20 14:55:26
# @Author  : yangyuexiong
# @File    : __init__.py

# 新增模型后，请在这里导入，供 Alembic 自动发现
from app.models.workspace_thread import (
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
from app.models.workflow import Workflow
from app.models.admin import Admin
from app.models.aps_task import ApsTask
from app.models.auth_session import AuthSession
from app.models.personal_api_key import PersonalApiKey
from app.models.auth_attempt import AuthAttempt
from app.models.audit_event import AuditEvent
from app.models.provider_connection import ProviderConnection
from app.models.provider_retry_cooldown import ProviderRetryCooldown
from app.models.personal_memory import MemoryExtractionJob, MemorySettings, PersonalMemory, PersonalMemoryConflict, PersonalMemoryVersion
from app.models.model_catalog import ModelCatalog
from app.models.model_call_record import ModelCallRecord
from app.models.agent_run_public_history import AgentRunPublicHistory
from app.models.agent_run import AgentRun
from app.models.agent_config import AgentConfig
from app.models.agent_revision import AgentRevision
from app.models.prompt_history import PromptDataset, PromptEvaluation, PromptVersion
from app.models.agent_share import AgentShare
from app.models.agent_session import AgentSession
from app.models.agent_run_event import AgentRunEvent
from app.models.run_event_cursor import RunEventCursor
from app.models.run_authorization import RunAuthorizationRevision
from app.models.agent_run_message import AgentRunMessage
from app.models.agent_message_attachment import AgentMessageAttachment
from app.models.run_approval import RunApproval
from app.models.run_mcp_resource import RunMcpSessionLease
from app.models.run_worker_heartbeat import RunWorkerHeartbeat
from app.models.artifact import Artifact
from app.models.artifact_source import ArtifactSource
from app.models.run_artifact_read import RunArtifactRead
from app.models.skill import Skill, SkillVersion, AgentSkill, RunSkill
from app.models.script_test_job import ScriptTestJob
from app.models.skill_template import SkillTemplate
from app.models.skill_package import SkillDraft, SkillVersionFile, SkillScript
from app.models.tool_execution import ToolExecutionGate, ToolExecutionLease
from app.models.mcp_elicitation import McpElicitation
from app.models.mcp_connection import AgentMcpTool, McpConnection, McpConnectionShare, McpOAuthGrant, McpOperation
from app.models.tool import UserTool, UserToolVersion, AgentTool, RunTool, ToolInvocation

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

from app.models.knowledge import (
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
