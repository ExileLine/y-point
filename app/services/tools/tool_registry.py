# -*- coding: utf-8 -*-
# @Time    : 2026-10-25 13:20:00
# @Author  : yangyuexiong
# @File    : tool_registry.py

"""为运行时工具声明权限、审批和恢复边界。"""

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field

from langchain_core.tools import BaseTool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import BaseConfig, get_config
from app.core.retrieval_settings import RetrievalSettings
from app.core.enums import ModelCapability, PromptDataSource, RecoveryPolicy, RunCallKind, RunState, ToolEffect, ToolKind
from app.models.identity.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.base import shanghai_now
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.models.tools.tool import UserTool, UserToolVersion
from app.services.agents.agent_access import can_access_run_agent
from app.services.artifacts.artifact_store import ArtifactSettings
from app.services.tools.call_timeouts import McpTransportLimits, ToolTimeouts
from app.services.tools.script_sandbox import ScriptSandboxLimits

RESERVED_TOOL_NAMES = frozenset({"ls", "read_file", "write_file", "edit_file", "glob", "grep", "execute", "task", "write_todos", "tool_search"})


@dataclass(frozen=True)
class ToolResultLimits:
    """固定本次执行的脚本和 MCP 结果留存与预览上限。"""

    script_bytes: int
    script_preview_bytes: int
    mcp_bytes: int
    mcp_preview_bytes: int
    retention_days: int
    max_per_run: int

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "ToolResultLimits":
        """从执行准备配置读取结果留存和预览容量。"""
        source = config if config is not None else get_config()
        return cls(
            script_bytes=source.SCRIPT_RESULT_MAX_BYTES,
            script_preview_bytes=source.SCRIPT_RESULT_PREVIEW_BYTES,
            mcp_bytes=source.MCP_RESULT_MAX_BYTES,
            mcp_preview_bytes=source.MCP_RESULT_PREVIEW_BYTES,
            retention_days=source.ARTIFACT_RETENTION_DAYS,
            max_per_run=source.MCP_RESULT_MAX_PER_RUN,
        )

    def for_kind(self, tool_kind: str | None) -> tuple[int, int]:
        """按工具类型选择上限，历史未知来源沿用 MCP 容量。"""
        return (self.script_bytes, self.script_preview_bytes) if tool_kind == ToolKind.SCRIPT else (self.mcp_bytes, self.mcp_preview_bytes)


@dataclass(frozen=True)
class ToolContext:
    sessions: async_sessionmaker[AsyncSession]
    run_id: str
    owner_id: int
    lease_token: str
    mcp_limits: McpTransportLimits = field(default_factory=McpTransportLimits.capture, kw_only=True)
    timeouts: ToolTimeouts = field(default_factory=ToolTimeouts.capture, kw_only=True)
    result_limits: ToolResultLimits = field(default_factory=ToolResultLimits.capture, kw_only=True)
    artifacts: ArtifactSettings = field(default_factory=ArtifactSettings.capture, kw_only=True)
    sandbox_limits: ScriptSandboxLimits = field(default_factory=ScriptSandboxLimits.capture, kw_only=True)
    retrieval: RetrievalSettings = field(default_factory=RetrievalSettings.capture, kw_only=True)

    async def require_active(self, db: AsyncSession, *, enabled: Callable[[AgentRun], bool]) -> AgentRun:
        """每次工具调用重新核对租约、用户、模型和当前功能开关。"""
        return await require_active_tool_run(db, self.run_id, self.owner_id, self.lease_token, enabled=enabled)


async def require_active_tool_run(db: AsyncSession, run_id: str, owner_id: int, lease_token: str, *, enabled: Callable[[AgentRun], bool]) -> AgentRun:
    """核对工具调用所需的运行租约和实时授权。"""
    run = await db.get(AgentRun, run_id)
    owner = await db.get(Admin, owner_id)
    now = shanghai_now(naive=True)
    if (
        run is None
        or run.owner_id != owner_id
        or run.state != RunState.RUNNING
        or not lease_token
        or run.lease_token != lease_token
        or run.lease_expires_at is None
        or run.lease_expires_at <= now
        or not enabled(run)
        or owner is None
        or owner.status != 1
        or owner.is_deleted != 0
    ):
        raise ValueError("工具授权已失效")
    if not await can_access_run_agent(db, run.agent_id, owner_id):
        raise ValueError("工具授权已失效")
    if run.model_id is not None:
        model = await db.get(ModelCatalog, run.model_id)
        if model is None or model.status != 1 or model.is_deleted != 0 or ModelCapability.TOOLS not in (model.verified_capabilities or []):
            raise ValueError("工具授权已失效")
        provider = await db.get(ProviderConnection, model.provider_id)
        if provider is None or provider.status != 1 or provider.is_deleted != 0:
            raise ValueError("工具授权已失效")
    return run


@dataclass(frozen=True)
class ToolSpec:
    name: str
    factory: Callable[[ToolContext], BaseTool]
    enabled: Callable[[AgentRun], bool]
    requires_approval: bool
    effect: ToolEffect
    recovery: RecoveryPolicy
    staged: bool = False
    kind: ToolKind | None = None
    trace_kind: RunCallKind = RunCallKind.TOOL
    trace_name: str | None = None
    fixed_tool_id: int | None = None
    prompt: str | None = None
    verified_write_contract: bool = False
    approval_resource_field: str | None = None
    artifact_suffixes: tuple[str, ...] = ()
    renders_skill_report: bool = False
    result_source: PromptDataSource | None = None
    cache_ttl_seconds: int | None = None
    skill_script: bool = False


@dataclass(frozen=True)
class ToolSourceContext:
    """提供本次组装的模型能力、固定工具及其审批策略。"""

    model_has_tools: bool
    user_tools: Sequence[tuple[UserTool, UserToolVersion]]
    approval_policies: Mapping[int, bool | None]


type ToolSource = Callable[[AsyncSession, AgentRun, ToolSourceContext], Awaitable[list[ToolSpec]]]


class ToolRegistry:
    """保持工具名唯一，并拒绝未声明可核对恢复策略的写工具。"""

    def __init__(self) -> None:
        """初始化按名称索引的工具规格集合。"""
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        """校验工具名称、审批与恢复声明后登记工具规格。"""
        if re.fullmatch(r"[a-z][a-z0-9_]*", spec.name) is None or spec.name in RESERVED_TOOL_NAMES:
            raise ValueError("工具名无效或与运行时内置工具冲突")
        if spec.name in self._specs:
            raise ValueError("工具名重复")
        if spec.effect not in ToolEffect or spec.recovery not in RecoveryPolicy:
            raise ValueError("工具副作用或恢复策略无效")
        idempotent = spec.recovery == RecoveryPolicy.IDEMPOTENT and (spec.staged or spec.verified_write_contract)
        if spec.effect == ToolEffect.WRITE and (
            spec.recovery == RecoveryPolicy.SAFE or not (spec.requires_approval or idempotent)
        ):
            raise ValueError("写工具必须经过审批，或具有可验证的幂等策略")
        self._specs[spec.name] = spec

    async def resolve(self, db: AsyncSession, run: AgentRun, context: ToolContext, *, preflight: bool = False) -> tuple[list[BaseTool], dict[str, bool]]:
        """仅实例化当前运行获准使用的工具，并返回审批配置。"""
        selected = [spec for spec in self._specs.values() if spec.enabled(run)]
        if not selected:
            return [], {}
        builtins = [spec for spec in selected if spec.kind is None]
        if builtins and not preflight:
            await context.require_active(db, enabled=lambda current: all(spec.enabled(current) for spec in builtins))
        tools = [spec.factory(context) for spec in selected]
        if any(tool.name != spec.name for tool, spec in zip(tools, selected, strict=True)):
            raise ValueError("工具实现名称与注册声明不一致")
        for tool, spec in zip(tools, selected, strict=True):
            tool.metadata = {
                **(tool.metadata or {}),
                "kind": spec.kind or "builtin",
                "trace_kind": spec.trace_kind,
                "trace_name": spec.trace_name,
                "fixed_tool_id": spec.fixed_tool_id,
                "cache_ttl_seconds": spec.cache_ttl_seconds,
                "skill_script": spec.skill_script,
                "prompt": spec.prompt,
                "approval_resource_field": spec.approval_resource_field,
                "artifact_suffixes": spec.artifact_suffixes,
                "renders_skill_report": spec.renders_skill_report,
                "result_source": spec.result_source,
            }
        return tools, {spec.name: True for spec in selected if spec.requires_approval}
