# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 22:13:33
# @Author  : yangyuexiong
# @File    : run_executor.py

"""用持久化检查点执行已排队的文本运行。"""

import asyncio
import hashlib
import hmac
import json
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from uuid import NAMESPACE_URL, UUID, uuid5

from anthropic import APITimeoutError as AnthropicTimeoutError
from httpx import TimeoutException as HttpTimeoutError
from openai import APITimeoutError as OpenAITimeoutError
from loguru import logger

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ExtendedModelResponse, ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, ToolMessage, get_buffer_string
from langchain_core.tools import BaseTool
from langgraph.types import Command
from langgraph.errors import GraphRecursionError
from deepagents.backends.utils import create_file_data
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.enums import (
    ApprovalState,
    HumanPauseStatus,
    ContextBudgetScope,
    McpToolSchemaMode,
    ArtifactOrigin,
    ArtifactState,
    KnowledgeAnswerMode,
    MessageRole,
    ModelCapability,
    ModelThinkingMode,
    ModelOutputLimitReason,
    PromptDataSource,
    RunEventType,
    RunCallKind,
    RunCallFailure,
    SkillActivityPhase,
    ToolKind,
    RunModelFailureReason,
    RunRuntimeFailureReason,
    RunState,
    RunTimeoutReason,
    ToolInvocationState,
    ToolEffect,
    ToolLeaseKind,
    UpstreamRetryOperation,
)
from app.services.tools.call_timeouts import McpTransportLimits, ToolTimeouts
from app.services.sessions.conversation_history import conversation_history_paths as _conversation_history_paths, read_conversation_history
from app.services.models.model_availability import record_model_availability
from app.services.models.model_adapter import build_chat_model, classify_model_failure, is_model_context_overflow
from app.services.models.model_connection_retry import ModelFallback, ModelRetrySettings, ModelRetryWindowExpired, invoke_model_with_connection_retry
from app.services.tools.tool_arguments import is_tool_argument_error
from app.services.runs.run_call_failures import ToolResultUnknownError, call_failure_message, tool_exception_failure, tool_result_failure
from app.services.knowledge.knowledge_policy import load_knowledge_scope, verified_knowledge_answer
from app.services.memory.memory_retrieval import prepare_memory_request, record_memory_search
from app.models.memory.personal_memory import MemorySettings
from app.models.models.provider_connection import ProviderConnection
from app.services.runs.run_pause import HumanPauseMiddleware, human_pause_interrupt, save_human_pause
from app.services.runs.run_recovery import can_rewind_failed_run as _can_rewind_failed_run, cancelled_messages_since, failed_run_messages
from app.services.tools.tool_delivery import request_not_sent
from app.services.tools.tool_execution import CURRENT_TOOL_CALL_ID, ToolAdmissionLimits, ToolCapacityError, tool_execution_slot
from app.core.config import BaseConfig, get_config
from app.core.retrieval_settings import RetrievalSettings
from app.core.custom_exception import CustomException
from app.services.runs.context_budget import count_request_tokens, estimate_context_budget
from app.models.identity.admin import Admin
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.tools.tool import ToolInvocation
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.artifacts.artifact import Artifact
from app.models.base import shanghai_now
from app.models.runs.model_call_record import ModelCallRecord
from app.models.models.model_catalog import ModelCatalog
from app.models.runs.run_approval import RunApproval
from app.services.sessions.session_approval import allowed_session_tools
from app.services.runs.run_approval_policy import approval_preview, bind_actions, denied_in_run, denied_tool_names
from app.models.skills.skill import RunSkill, Skill
from app.models.skills.skill_package import SkillScript
from app.services.agents.agent_access import can_access_run_agent
from app.services.artifacts.artifact_intent import requested_artifact_suffixes
from app.services.artifacts.artifact_store import ArtifactSettings
from app.services.artifacts.message_attachments import (
    AttachmentContextUnavailable,
    attachment_prompt_block,
    load_model_attachment_context,
    load_model_image_context,
)
from app.services.models.model_stream import public_reasoning_text
from app.services.runs.prompt_assembly import wrap_prompt_data, wrap_tool_content
from app.services.runs.run_manager import (
    CostBudgetExceeded,
    ModelCallBudgetExceeded,
    RunConflictError,
    TokenBudgetExceeded,
    ToolCallBudgetExceeded,
    acknowledge_cancel,
    cancel_worker_run,
    append_tool_event,
    append_running_event,
    append_model_boundary,
    append_model_deltas,
    append_text_delta,
    claim_run,
    complete_run,
    create_approval_request,
    fail_run,
    heartbeat_run,
    request_cancel,
    record_model_tokens,
    record_model_cost,
    reserve_tool_call,
    resume_approved_run,
    timeout_run,
)
from app.services.sessions.session_models import handoff_messages
from app.services.runs.runtime_checkpoint import CheckpointSettings, open_async_checkpointer
from app.services.mcp.mcp_policy import McpApprovalSettings
from app.services.tools.tool_observability import measure_tool_execution
from app.services.mcp.mcp_tool_search import McpToolState, make_tool_search, selected_mcp_tools
from app.services.runs.runtime_adapter import CONVERSATION_SUMMARY_PROMPT, DeepAgentsRuntimeAdapter, RuntimeAdapter, RuntimeRunConfig
from app.services.tools.tool_registry import RESERVED_TOOL_NAMES, ToolContext, ToolResultLimits
from app.services.tools.script_sandbox import ScriptSandboxLimits
from app.services.skills.skill_reports import activate_skill_report, required_report_delivered, required_report_skill_ids
from app.services.runs.run_access_monitor import VerifiedRunResources, revalidate_run_access
from app.services.skills.skills import load_run_skill_files, require_run_skill
from app.services.skills.skill_package_runtime import skill_tool_approval_sources
from app.services.tools.user_tools import (
    ScriptEnvironmentNotReady,
    load_run_tool,
    load_run_tools,
    model_tool_name,
    skill_tool_catalog,
    tool_display_name,
    tool_name_aliases,
)
from app.services.workspace.workspace_coordination import workspace_prompt_context
from app.services.workspace.workspace_handoff import (
    WorkspaceHandoffUnavailable,
    can_read_workspace_sources,
    workspace_handoff_text,
    workspace_origin,
    workspace_predecessors,
)

ModelResolver = Callable[[AsyncSession, AgentRun], Awaitable[BaseChatModel]]
ToolResolver = Callable[[AsyncSession, AgentRun], Awaitable[tuple[list[BaseTool], dict[str, bool]]]]


def _summary_messages_without_images(messages: list[BaseMessage]) -> list[BaseMessage]:
    """摘要只保留图片旁的文字，避免把内嵌图片再次发给摘要模型。"""
    result = []
    for message in messages:
        if isinstance(message.content, list):
            text_parts = []
            for block in message.content:
                if isinstance(block, str):
                    text_parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
                elif isinstance(block, dict) and block.get("type") not in {"image", "image_url"}:
                    text_parts.append(str(block))
            result.append(
                message.model_copy(
                    update={
                        "content": "\n".join(text_parts),
                    },
                ),
            )
        else:
            result.append(message)
    return result


class LeaseMonitorError(Exception):
    """表示执行器无法确认运行租约仍有效。"""


class TokenUsageUnavailableError(Exception):
    """表示开启 Token 预算后上游模型未报告完整用量。"""


class CostUsageUnavailableError(Exception):
    """表示开启成本预算后上游模型未报告完整输入和输出用量。"""


class SummaryModelError(Exception):
    """摘要模型失败，当前线程最新检查点可能尚未提交到业务消息。"""


def _model_response_messages(response: ModelResponse | ExtendedModelResponse | AIMessage) -> list:
    """统一读取模型中间件响应和独立摘要的消息。"""
    if isinstance(response, AIMessage):
        return [response]
    return (response.model_response if isinstance(response, ExtendedModelResponse) else response).result


def _reported_cache_read(response: ModelResponse | ExtendedModelResponse | AIMessage) -> int | None:
    """汇总 SDK 报告的缓存命中量，未报告时保留空值。"""
    counts = []
    for message in _model_response_messages(response):
        if not isinstance(message, AIMessage) or not message.usage_metadata:
            continue
        details = message.usage_metadata.get("input_token_details") or {}
        counts.extend(value for key, value in details.items() if key.endswith("cache_read") and type(value) is int and value >= 0)
    return sum(counts) if counts else None


def _reported_model_usage(response: ModelResponse | ExtendedModelResponse | AIMessage) -> tuple[int | None, int | None, int | None]:
    """分别汇总本次响应的总量和可计价的输入、输出 Token。"""
    total = input_total = output_total = 0
    found = False
    complete_total = complete_cost = True
    for message in _model_response_messages(response):
        if not isinstance(message, AIMessage):
            continue
        found = True
        usage = message.usage_metadata
        if not isinstance(usage, dict):
            complete_total = complete_cost = False
            continue
        reported = usage.get("total_tokens")
        input_tokens = usage.get("input_tokens")
        output_tokens = usage.get("output_tokens")
        combined = (
            input_tokens + output_tokens if type(input_tokens) is int and input_tokens >= 0 and type(output_tokens) is int and output_tokens >= 0 else None
        )
        if combined is not None:
            input_total += input_tokens
            output_total += output_tokens
        else:
            complete_cost = False
        if type(reported) is int and reported >= 0:
            total += max(reported, combined) if combined is not None and combined >= 0 else reported
            if combined is not None and reported > combined:
                complete_cost = False
        elif combined is not None and combined >= 0:
            total += combined
        else:
            complete_total = False
    return (
        total if found and complete_total else None,
        input_total if found and complete_cost else None,
        output_total if found and complete_cost else None,
    )


async def _account_model_response(
    response: ModelResponse | ExtendedModelResponse | AIMessage,
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    lease_token: str,
    max_total_tokens: int | None,
    max_estimated_cost: Decimal | None,
    cost_input_price: Decimal | None,
    cost_output_price: Decimal | None,
) -> None:
    """保存模型用量并校验运行的累计 Token 与成本预算。"""
    tokens, input_tokens, output_tokens = _reported_model_usage(response)
    cost = None
    if max_estimated_cost is not None and input_tokens is not None and output_tokens is not None:
        assert cost_input_price is not None and cost_output_price is not None
        cost = (Decimal(input_tokens) * cost_input_price + Decimal(output_tokens) * cost_output_price) / 1_000_000
    token_exceeded = cost_exceeded = False
    if tokens is not None or cost is not None:
        async with sessions.begin() as db:
            if tokens is not None:
                token_exceeded = await record_model_tokens(db, run_id, lease_token, tokens)
            if cost is not None:
                cost_exceeded = await record_model_cost(db, run_id, lease_token, cost)
    if tokens is None and max_total_tokens is not None:
        raise TokenUsageUnavailableError("上游未报告完整 Token 用量")
    if cost is None and max_estimated_cost is not None:
        raise CostUsageUnavailableError("上游未报告完整可计价用量")
    if token_exceeded:
        raise TokenBudgetExceeded("总 Token 用量已超过上限")
    if cost_exceeded:
        raise CostBudgetExceeded("估算成本已超过上限")


class ModelExecutionTimeout(TimeoutError):
    """单次模型调用超过 Agent 的已保存时限。"""


class ModelProviderTimeout(TimeoutError):
    """模型调用未耗尽执行预算，上游读取或流式数据等待已超时。"""


class ModelOutputLimitExceeded(Exception):
    """上游在生成完成前耗尽输出额度，禁止接受半份回答或执行被截断的工具参数。"""


def _check_model_output(message: AIMessage, model_usage: list[AIMessage]) -> None:
    """仅保留脱敏用量快照，按上游明确结束原因识别截断，不推断思考正文或自动扩容重试。"""
    model_usage.append(AIMessage(content="", usage_metadata=message.usage_metadata))
    metadata = message.response_metadata
    reason = metadata.get("finish_reason") or metadata.get("stop_reason") or metadata.get("stopReason")
    if isinstance(reason, str) and reason.casefold() in set(ModelOutputLimitReason):
        raise ModelOutputLimitExceeded("模型输出额度耗尽，请调整智能体单次最大输出 Token")


def _exception_cause_types(error: BaseException) -> list[str]:
    """仅提取有界底层异常类型，跳过循环引用，不记录异常正文、请求地址或凭据。"""
    names = []
    seen = {id(error)}
    current = error.__cause__ or error.__context__
    while current is not None and id(current) not in seen and len(names) < 5:
        seen.add(id(current))
        names.append(type(current).__name__[:80])
        current = current.__cause__ or current.__context__
    return names


@dataclass(frozen=True, kw_only=True)
class RunContext:
    """在构建运行时固定租约、预算、模型和工具授权。"""

    execution: ToolContext
    approval_signing_key: bytes = field(repr=False)
    tool_parallelism: int
    tool_timeout_seconds: int
    mcp_approval: Callable[[], McpApprovalSettings]
    tool_admission_limits: ToolAdmissionLimits = field(default_factory=ToolAdmissionLimits.capture)
    model_timeout_seconds: int | None = None
    model_retry: ModelRetrySettings = field(default_factory=ModelRetrySettings.capture)
    max_total_tokens: int | None = None
    max_estimated_cost: Decimal | None = None
    cost_input_price: Decimal | None = None
    cost_output_price: Decimal | None = None
    provider_id: int | None = None
    fallback_id: int | None = None
    allowed_names: frozenset[str] = frozenset()
    approved_call_ids: frozenset[str] = frozenset()
    skill_paths: frozenset[str] = frozenset()
    skill_names: frozenset[str] = frozenset()
    skill_approval_sources: Mapping[str, set[str]] = field(default_factory=dict)
    tool_aliases: Mapping[str, str] = field(default_factory=dict)
    deferred_tools: Mapping[str, BaseTool] = field(default_factory=dict)
    fixed_tool_ids: Mapping[str, int] = field(default_factory=dict)
    memory_tool_names: frozenset[str] = frozenset()
    memory_enabled: bool = False

    def __post_init__(self) -> None:
        """复制映射以固定本轮授权，隔离执行期间的可变状态。"""
        object.__setattr__(self, "tool_aliases", MappingProxyType(dict(self.tool_aliases)))
        object.__setattr__(self, "deferred_tools", MappingProxyType(dict(self.deferred_tools)))
        object.__setattr__(self, "fixed_tool_ids", MappingProxyType(dict(self.fixed_tool_ids)))


class AuthorizedToolsMiddleware(AgentMiddleware):
    """计数模型调用，只展示获授权的工具并在执行前再次校验。"""

    state_schema = McpToolState

    def __init__(
        self,
        context: RunContext,
        *,
        session_allowed_names: set[str] | None = None,
        activated_skills: set[str] | None = None,
        model_usage: list[AIMessage] | None = None,
        tool_metrics_endpoint: str | None = None,
    ) -> None:
        """从固定的运行上下文初始化本段执行期间的状态。"""
        self.tool_call_semaphore = asyncio.Semaphore(context.tool_parallelism)
        self.allowed_names = context.allowed_names
        self.deferred_tools = context.deferred_tools
        self.fixed_tool_ids = context.fixed_tool_ids
        self.memory_tool_names = context.memory_tool_names
        self.session_allowed_names = session_allowed_names if session_allowed_names is not None else set()
        self.activated_skills = activated_skills if activated_skills is not None else set()
        self.skill_approval_sources = context.skill_approval_sources
        self.approved_call_ids = context.approved_call_ids
        self.approval_signing_key = context.approval_signing_key
        self.sessions = context.execution.sessions
        self.run_id = context.execution.run_id
        self.lease_token = context.execution.lease_token
        self.tool_timeout_seconds = context.tool_timeout_seconds
        self.tool_timeouts = context.execution.timeouts
        self.mcp_approval = context.mcp_approval
        self.tool_admission_limits = context.tool_admission_limits
        self.model_timeout_seconds = context.model_timeout_seconds
        self.model_retry = context.model_retry
        self.provider_id = context.provider_id
        self.fallback_id = context.fallback_id
        self.memory_context = context.execution if context.memory_enabled else None
        self.model_usage = model_usage if model_usage is not None else []
        self.tool_metrics_endpoint = tool_metrics_endpoint
        self.max_total_tokens = context.max_total_tokens
        self.max_estimated_cost = context.max_estimated_cost
        self.cost_input_price = context.cost_input_price
        self.cost_output_price = context.cost_output_price
        self.skill_paths = context.skill_paths
        self.history_read_snapshots: dict[str, list[str]] = {}
        self.tool_aliases = {
            name: target
            for name, target in context.tool_aliases.items()
            if target in self.allowed_names and name not in self.allowed_names
        }

    def tool_loading_diagnostics(self, request: ModelRequest) -> dict:
        """仅报告实际绑定的工具数量，不保存工具名称或完整 Schema。"""
        if not self.deferred_tools:
            return {}
        return {
            "tool_loading": {
                "mode": McpToolSchemaMode.DYNAMIC,
                "available_mcp_tools": len(self.deferred_tools),
                "loaded_mcp_tools": sum(getattr(tool, "name", None) in self.deferred_tools for tool in request.tools),
            },
        }

    async def prepare_model_request(self, request: ModelRequest) -> ModelRequest:
        """预算与实际调用共用当前授权过滤，不计入未开放或本轮已拒绝的 Schema。"""
        has_history = bool(_conversation_history_paths(request.state)) or any(
            message.additional_kwargs.get("lc_source") == "summarization" for message in request.messages
        )
        async with self.sessions() as db:
            denied_tools = await denied_tool_names(db, self.run_id, self.allowed_names)
            current_run = await db.get(AgentRun, self.run_id)
            allowed = await allowed_session_tools(db, current_run) if current_run else {}
            if current_run is not None and self.memory_tool_names:
                preferences = await db.get(MemorySettings, current_run.owner_id)
                if not preferences or not preferences.allow_use:
                    denied_tools.update(self.memory_tool_names)
            self.session_allowed_names.clear()
            self.session_allowed_names.update(allowed)
        selected = selected_mcp_tools(request.state, self.run_id)
        # 从固定全集恢复选择，保证摘要前后多次预算预检得到同一组 Schema。
        candidates = [tool for tool in request.tools if getattr(tool, "name", None) not in self.deferred_tools]
        candidates.extend(tool for name, tool in self.deferred_tools.items() if name in selected)
        visible_tools = [
            tool
            for tool in candidates
            if getattr(tool, "name", None) not in denied_tools
            and not (getattr(tool, "metadata", None) or {}).get("checkpoint_only")
            and (getattr(tool, "name", None) in self.allowed_names or (getattr(tool, "name", None) == "read_file" and (self.skill_paths or has_history)))
        ]

        return request.override(tools=visible_tools)

    async def prepare_private_tool_results(self, request: ModelRequest, input_budget: int | None) -> ModelRequest:
        """只在最后一次模型请求准备中读取带版本的私有工具结果。"""
        if self.memory_context is None:
            return request
        return await prepare_memory_request(self.memory_context, request, input_budget)

    async def load_fallback_model(self, request: ModelRequest) -> tuple[BaseChatModel, int, int] | None:
        """在主模型失败后复核备选模型能力、窗口、价格和运行归属。"""
        async with self.sessions() as db:
            run = await db.get(AgentRun, self.run_id)
            if run is None or not await can_access_run_agent(db, run.agent_id, run.owner_id):
                return None
            primary = await db.get(ModelCatalog, run.model_id) if run.model_id is not None else None
            fallback = await db.get(ModelCatalog, self.fallback_id)
            if (
                primary is None
                or fallback is None
                or primary.id == fallback.id
                or fallback.provider_id == primary.provider_id
                or fallback.availability_failure
                or primary.context_window is None
                or primary.context_window != fallback.context_window
                or (primary.input_price, primary.output_price, primary.price_currency) != (fallback.input_price, fallback.output_price, fallback.price_currency)
                or run.max_estimated_cost is not None
                and (run.cost_input_price, run.cost_output_price, run.cost_currency) != (fallback.input_price, fallback.output_price, fallback.price_currency)
            ):
                return None
            capabilities = set(primary.verified_capabilities or []) - {ModelCapability.EMBEDDING}
            capabilities.add(ModelCapability.TEXT)
            if request.tools:
                capabilities.add(ModelCapability.TOOLS)
            if not capabilities.issubset(fallback.verified_capabilities or []):
                return None
            provider = await db.get(ProviderConnection, fallback.provider_id)
            if provider is None:
                return None
            try:
                model = build_chat_model(
                    fallback,
                    provider,
                    temperature=run.agent_temperature,
                    max_output_tokens=run.agent_max_output_tokens,
                    thinking_mode=run.agent_thinking_mode,
                )
            except (CustomException, ValueError):
                return None
            return model, fallback.id, provider.id

    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelResponse:
        """请求模型前计数，再次复核本轮可见工具集合。"""
        request = await self.prepare_model_request(request)
        messages = ([request.system_message] if request.system_message else []) + request.messages
        estimated_input = count_request_tokens(messages, tools=request.tools)

        async def invoke() -> ModelResponse:
            """只重新请求当前模型，不重新运行已完成工具或整轮图。"""
            return await handler(request)

        async def resolve_fallback() -> ModelFallback[ModelResponse] | None:
            """沿用原消息及工具定义，仅切换供应商适配器。"""
            selected = await self.load_fallback_model(request)
            if selected is None:
                return None
            model, model_id, provider_id = selected

            async def invoke_fallback() -> ModelResponse:
                """在同一模型节点中执行备用模型。"""
                return await handler(request.override(model=model))

            return ModelFallback(model_id, provider_id, invoke_fallback)

        started = time.perf_counter()
        logger.info("模型调用开始 run_id={} timeout_seconds={}", self.run_id, self.model_timeout_seconds)
        model_deadline = asyncio.timeout(self.model_timeout_seconds)
        try:
            async with model_deadline:
                response = await invoke_model_with_connection_retry(
                    invoke,
                    self.sessions,
                    self.run_id,
                    self.lease_token,
                    deadline=model_deadline.when(),
                    provider_id=self.provider_id,
                    reported_usage=_reported_model_usage,
                    reported_cache_read=_reported_cache_read,
                    estimated_input=estimated_input,
                    settings=self.model_retry,
                    resolve_fallback=resolve_fallback if self.fallback_id is not None else None,
                )
        except TimeoutError as exc:
            if not model_deadline.expired() and not isinstance(exc, ModelRetryWindowExpired):
                logger.warning(
                    "模型上游读取超时 run_id={} timeout_seconds={} elapsed_ms={} error_type={} cause_types={}",
                    self.run_id,
                    self.model_timeout_seconds,
                    round((time.perf_counter() - started) * 1000),
                    type(exc).__name__,
                    _exception_cause_types(exc),
                )
                raise ModelProviderTimeout("模型上游读取超时") from exc
            logger.warning(
                "模型调用超时 run_id={} timeout_seconds={} elapsed_ms={}",
                self.run_id,
                self.model_timeout_seconds,
                round((time.perf_counter() - started) * 1000),
            )
            raise ModelExecutionTimeout("单次模型调用超过时限") from exc
        except Exception as exc:
            logger.warning(
                "模型调用失败 run_id={} timeout_seconds={} elapsed_ms={} error_type={} cause_types={}",
                self.run_id,
                self.model_timeout_seconds,
                round((time.perf_counter() - started) * 1000),
                type(exc).__name__,
                _exception_cause_types(exc),
            )
            raise
        logger.info(
            "模型调用完成 run_id={} timeout_seconds={} elapsed_ms={}",
            self.run_id,
            self.model_timeout_seconds,
            round((time.perf_counter() - started) * 1000),
        )
        model_response = response.model_response if isinstance(response, ExtendedModelResponse) else response
        for index, message in enumerate(model_response.result):
            if isinstance(message, AIMessage) and message.tool_calls:
                calls = [
                    {
                        **call,
                        "name": self.tool_aliases.get(call["name"], call["name"]),
                    }
                    for call in message.tool_calls
                ]
                model_response.result[index] = message.model_copy(
                    update={
                        "tool_calls": calls,
                    },
                )
        await _account_model_response(
            response,
            self.sessions,
            self.run_id,
            self.lease_token,
            self.max_total_tokens,
            self.max_estimated_cost,
            self.cost_input_price,
            self.cost_output_price,
        )
        for message in model_response.result:
            if isinstance(message, AIMessage):
                _check_model_output(message, self.model_usage)
        return response

    async def awrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]]) -> ToolMessage | Command:
        """同一运行的突发调用先限流排队，再领取跨进程名额；排队不占数据库连接和工具租约。"""
        async with self.tool_call_semaphore:
            async with self.sessions() as db:
                run = await db.get(AgentRun, self.run_id)
                if run is None:
                    raise PermissionError("运行不存在")
                owner_id = run.owner_id
            async with tool_execution_slot(
                self.sessions,
                owner_id,
                self.run_id,
                ToolLeaseKind.CALL,
                self.tool_timeout_seconds,
                settings=self.tool_admission_limits,
            ):
                token = CURRENT_TOOL_CALL_ID.set(str(uuid5(NAMESPACE_URL, f"{self.run_id}:{request.tool_call['id']}")))
                try:
                    metadata = request.tool.metadata or {} if request.tool is not None else {}
                    with measure_tool_execution(
                        metadata.get("kind"),
                        metadata.get("trace_kind", RunCallKind.TOOL),
                        skill_script=metadata.get("skill_script", False),
                        endpoint=self.tool_metrics_endpoint,
                    ):
                        return await self._execute_authorized_tool_call(request, handler)
                finally:
                    CURRENT_TOOL_CALL_ID.reset(token)

    async def _execute_authorized_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        """授权后记录工具开始和结束事件，外部写结果不明时禁止自动重放。"""
        tool_name = request.tool_call["name"]
        if tool_name not in self.allowed_names and tool_name != "read_file":
            raise PermissionError("运行未授权该工具")
        if tool_name in self.deferred_tools and tool_name not in selected_mcp_tools(request.state, self.run_id):
            return ToolMessage(
                content="该 MCP 工具尚未加载。先用 tool_search 搜索其用途或完整调用标识，取得完整参数 Schema 后再调用；本次未执行。",
                tool_call_id=request.tool_call["id"],
                name=tool_name,
                status="error",
            )
        history_read = False
        if tool_name == "read_file":
            path = request.tool_call.get("args", {}).get("file_path")
            history_read = isinstance(path, str) and path in _conversation_history_paths(request.state)
            if not isinstance(path, str) or path not in self.skill_paths and not history_read:
                return ToolMessage(
                    content="文件未授权或不存在。请只读取已关联 Skill 文件或当前会话摘要提供的历史文件路径。",
                    tool_call_id=request.tool_call["id"],
                    name="read_file",
                    status="error",
                )
        tool_call_id = CURRENT_TOOL_CALL_ID.get() or str(uuid5(NAMESPACE_URL, f"{self.run_id}:{request.tool_call['id']}"))
        event_name = tool_name
        invocation_id = None
        invocation_effect = ToolEffect.READ
        tool_metadata = getattr(request.tool, "metadata", None) or {}
        result_source = tool_metadata.get("result_source")
        result_owned = None
        call_kind = tool_metadata.get("trace_kind", RunCallKind.TOOL)
        call_timeout = self.tool_timeouts.effective(self.tool_timeout_seconds, knowledge=call_kind == RunCallKind.KNOWLEDGE)
        activated_skill_id = None
        skill_phase = None
        display_name = tool_metadata.get("trace_name") or tool_name
        fixed_tool_id = self.fixed_tool_ids.get(tool_name)
        async with self.sessions.begin() as db:
            run = await db.get(AgentRun, self.run_id)
            if await denied_in_run(
                db,
                self.run_id,
                tool_name,
                request.tool_call["id"],
                request.tool_call.get("args", {}),
                signing_key=self.approval_signing_key,
            ):
                return ToolMessage(
                    content="用户已拒绝该操作；本轮禁止以新的调用 ID、修改参数或等价工具绕过。该工具未执行，请继续汇总已完成的结果。",
                    tool_call_id=request.tool_call["id"],
                    name=tool_name,
                    status="error",
                )
            if run is None or not await can_access_run_agent(db, run.agent_id, run.owner_id):
                raise PermissionError("运行授权已失效")
            if tool_name == "read_file" and not history_read:
                skill_name = path.split("/")[2]
                try:
                    fixed_skill = await require_run_skill(db, self.run_id, run.owner_id, skill_name)
                except Exception as exc:
                    raise PermissionError("Skill 授权已失效") from exc
                event_name = f"skill:{skill_name}@v{fixed_skill.skill_version}"
                skill_phase = SkillActivityPhase.INSTRUCTIONS if path == f"/skills/{skill_name}/SKILL.md" else SkillActivityPhase.RESOURCE
                call_kind = RunCallKind.SKILL
                display_name = f"{skill_name}@v{fixed_skill.skill_version}"
                if skill_phase == SkillActivityPhase.INSTRUCTIONS:
                    activated_skill_id = fixed_skill.skill_id
            elif fixed_tool_id is not None:
                try:
                    item, version = await load_run_tool(db, self.run_id, run.owner_id, fixed_tool_id, approval_settings=self.mcp_approval())
                except Exception as exc:
                    raise PermissionError("Tool 授权已失效") from exc
                skill_sources = self.activated_skills.intersection(self.skill_approval_sources.get(tool_name, ()))
                if skill_sources and request.tool_call["id"] not in self.approved_call_ids:
                    # 正文已读取后仍需复核对应 Skill，覆盖对话期间的撤权。
                    for source in sorted(skill_sources):
                        try:
                            await require_run_skill(db, self.run_id, run.owner_id, source.removeprefix("skill:").rsplit("@v", 1)[0])
                        except CustomException:
                            continue
                        break
                    else:
                        raise PermissionError("Skill 授权已失效")
                elif tool_name in self.session_allowed_names and request.tool_call["id"] not in self.approved_call_ids:
                    allowed = await allowed_session_tools(db, run)
                    if tool_name not in allowed:
                        raise PermissionError("会话放行已撤销或策略已变化，请重新确认工具调用")
                    await append_running_event(
                        db,
                        run.id,
                        self.lease_token,
                        RunEventType.MCP_APPROVAL_ALLOWED,
                        tool_name=tool_name,
                        tool_call_id=tool_call_id,
                        details={
                            "tool_id": item.id,
                            "tool_version": version.version,
                            "source": "session",
                        },
                    )
                display_name = tool_display_name(item)
                call_kind = RunCallKind.MCP if item.kind == ToolKind.MCP else RunCallKind.TOOL
                result_source = PromptDataSource.MCP_RESULT if item.kind == ToolKind.MCP else PromptDataSource.SCRIPT_RESULT
                result_owned = item.owner_id == run.owner_id
                if item.skill_id is not None:
                    binding = await db.execute(
                        select(SkillScript, Skill, RunSkill)
                        .join(Skill, Skill.id == SkillScript.skill_id)
                        .join(RunSkill, RunSkill.skill_id == Skill.id)
                        .where(
                            SkillScript.tool_id == item.id,
                            SkillScript.package_hash == version.content_hash,
                            RunSkill.run_id == self.run_id,
                            RunSkill.body_only.is_(False),
                        ),
                    )
                    fixed_script = binding.first()
                    if fixed_script is not None:
                        script, skill, fixed = fixed_script
                        call_kind = RunCallKind.SKILL
                        skill_phase = SkillActivityPhase.SCRIPT
                        display_name = f"{skill.name}@v{fixed.skill_version} / {script.path}"
                call_timeout = self.tool_timeouts.effective(self.tool_timeout_seconds, kind=item.kind)
                invocation_id = CURRENT_TOOL_CALL_ID.get()
                invocation_effect = version.effect
                existing = await db.scalar(select(ToolInvocation).where(ToolInvocation.run_id == self.run_id, ToolInvocation.call_id == invocation_id))
                if existing is not None:
                    raise PermissionError("该工具调用已有执行记录，禁止自动重放")
                arguments_hash = hashlib.sha256(
                    json.dumps(request.tool_call.get("args", {}), sort_keys=True, ensure_ascii=False, default=str).encode(),
                ).hexdigest()
                if invocation_effect == ToolEffect.WRITE:
                    unknown = await db.scalar(
                        select(ToolInvocation.id)
                        .where(
                            ToolInvocation.run_id == self.run_id,
                            ToolInvocation.tool_id == item.id,
                            ToolInvocation.arguments_hash == arguments_hash,
                            ToolInvocation.state == ToolInvocationState.UNKNOWN,
                        )
                        .limit(1),
                    )
                    if unknown is not None:
                        raise PermissionError("同一写操作已有结果未知记录，禁止更换调用 ID 自动补做")
                db.add(
                    ToolInvocation(
                        run_id=self.run_id,
                        call_id=invocation_id,
                        tool_id=item.id,
                        tool_version=version.version,
                        state=ToolInvocationState.RUNNING,
                        arguments_hash=arguments_hash,
                        is_deleted=0,
                        status=1,
                    ),
                )
            await reserve_tool_call(db, self.run_id, self.lease_token)
            await append_tool_event(
                db,
                self.run_id,
                self.lease_token,
                RunEventType.TOOL_STARTED,
                tool_call_id,
                event_name,
                skill_phase=skill_phase,
                call_kind=call_kind,
                display_name=display_name,
            )

        async def invoke_tool() -> ToolMessage | Command:
            """历史原文采用有界分页，其余工具保持原始处理链路。"""
            if history_read:
                return read_conversation_history(request.state, request.tool_call, self.history_read_snapshots)
            return await handler(request)

        try:
            result = await asyncio.wait_for(invoke_tool(), timeout=call_timeout)
        except BaseException as exc:
            confirmed_success = False
            failure = tool_exception_failure(exc)
            result_unknown = invocation_id is not None and invocation_effect == ToolEffect.WRITE and not request_not_sent(exc)
            if invocation_id is not None:
                async with self.sessions.begin() as db:
                    invocation = await db.scalar(select(ToolInvocation).where(ToolInvocation.run_id == self.run_id, ToolInvocation.call_id == invocation_id))
                    if invocation is not None:
                        confirmed_success = invocation.state == ToolInvocationState.COMPLETED
                        result_unknown = result_unknown and not confirmed_success
                        if not confirmed_success:
                            invocation.state = ToolInvocationState.UNKNOWN if result_unknown else ToolInvocationState.FAILED
                            invocation.failure_code = RunCallFailure.RESULT_UNKNOWN if result_unknown else failure
            with suppress(RunConflictError):
                async with self.sessions.begin() as db:
                    await append_tool_event(
                        db,
                        self.run_id,
                        self.lease_token,
                        RunEventType.TOOL_COMPLETED if confirmed_success else RunEventType.TOOL_FAILED,
                        tool_call_id,
                        event_name,
                        failure_code=None if confirmed_success else RunCallFailure.RESULT_UNKNOWN if result_unknown else failure,
                        skill_phase=skill_phase,
                        call_kind=call_kind,
                        display_name=display_name,
                    )
            if not isinstance(exc, Exception):
                raise
            if result_unknown:
                raise ToolResultUnknownError(call_failure_message(RunCallFailure.RESULT_UNKNOWN)) from None
            if confirmed_success:
                return ToolMessage(
                    content="工具已确认执行成功，结果详情暂时不可用。请勿重复本次操作。",
                    tool_call_id=request.tool_call["id"],
                    name=tool_name,
                )
            return _public_tool_error(failure, request.tool_call["id"], tool_name)
        event_type = RunEventType.TOOL_FAILED if isinstance(result, ToolMessage) and result.status == "error" else RunEventType.TOOL_COMPLETED
        argument_error = event_type == RunEventType.TOOL_FAILED and is_tool_argument_error(result.content)
        result_unknown = invocation_id is not None and invocation_effect == ToolEffect.WRITE and event_type == RunEventType.TOOL_FAILED and not argument_error
        failure = RunCallFailure.RESULT_UNKNOWN if result_unknown else tool_result_failure(result.content) if event_type == RunEventType.TOOL_FAILED else None
        async with self.sessions.begin() as db:
            if call_kind == RunCallKind.MEMORY and self.memory_context is not None and isinstance(result, ToolMessage) and isinstance(result.artifact, dict):
                await record_memory_search(db, self.memory_context, tool_call_id, result.artifact)
            await append_tool_event(
                db,
                self.run_id,
                self.lease_token,
                event_type,
                tool_call_id,
                event_name,
                skill_phase=skill_phase,
                failure_code=failure,
                call_kind=call_kind,
                display_name=display_name,
                attachment_range=result.artifact if tool_name == "read_attachment_page" and event_type == RunEventType.TOOL_COMPLETED
                and isinstance(result, ToolMessage) else None,
            )
            if activated_skill_id is not None and event_type == RunEventType.TOOL_COMPLETED:
                await activate_skill_report(db, self.run_id, activated_skill_id)
            if invocation_id is not None:
                invocation = await db.scalar(select(ToolInvocation).where(ToolInvocation.run_id == self.run_id, ToolInvocation.call_id == invocation_id))
                invocation.state = (
                    (ToolInvocationState.UNKNOWN if invocation_effect == ToolEffect.WRITE and not argument_error else ToolInvocationState.FAILED)
                    if event_type == RunEventType.TOOL_FAILED
                    else ToolInvocationState.COMPLETED
                )
                invocation.failure_code = failure
        if activated_skill_id is not None and event_type == RunEventType.TOOL_COMPLETED:
            self.activated_skills.add(event_name)
        if result_unknown:
            raise ToolResultUnknownError(call_failure_message(RunCallFailure.RESULT_UNKNOWN))
        if failure is not None and not argument_error and failure not in (RunCallFailure.INPUT_REJECTED, RunCallFailure.ARTIFACT_UNAVAILABLE):
            return _public_tool_error(failure, request.tool_call["id"], tool_name)
        if result_source and isinstance(result, ToolMessage) and result.status == "success":
            return wrap_tool_content(result, result_source, run_id=self.run_id, agent_id=run.agent_id, owned=result_owned)
        return result


def _public_tool_error(failure: RunCallFailure, call_id: str, name: str) -> ToolMessage:
    """用调用 ID 及公开失败原因把可继续的错误交回模型。"""
    content = {
        "error": failure,
        "message": call_failure_message(failure),
    }
    return ToolMessage(content=json.dumps(content, ensure_ascii=False), tool_call_id=call_id, name=name, status="error")


def _record_runtime_call(
    db: AsyncSession,
    run: AgentRun,
    catalog_model: ModelCatalog | None,
    started: float | None,
    *,
    failure: str | None,
    upstream_status_code: int | None = None,
    messages: Sequence | None = None,
) -> None:
    """按本次新消息汇总上游用量，并在当前事务写入脱敏调用记录。"""
    if catalog_model is None or started is None:
        return
    input_tokens = None
    output_tokens = None
    for message in messages or ():
        if not isinstance(message, AIMessage) or not isinstance(message.usage_metadata, dict):
            continue
        reported_input = message.usage_metadata.get("input_tokens")
        reported_output = message.usage_metadata.get("output_tokens")
        if type(reported_input) is int and reported_input >= 0:
            input_tokens = (input_tokens or 0) + reported_input
        if type(reported_output) is int and reported_output >= 0:
            output_tokens = (output_tokens or 0) + reported_output
    estimated_cost = None
    input_price = run.cost_input_price if run.max_estimated_cost is not None else catalog_model.input_price
    output_price = run.cost_output_price if run.max_estimated_cost is not None else catalog_model.output_price
    currency = run.cost_currency if run.max_estimated_cost is not None else catalog_model.price_currency
    if input_tokens is not None and output_tokens is not None and input_price is not None and output_price is not None:
        estimated_cost = (Decimal(input_tokens) * input_price + Decimal(output_tokens) * output_price) / 1000000
    db.add(
        ModelCallRecord(
            actor_id=run.owner_id,
            provider_id=catalog_model.provider_id,
            model_id=catalog_model.id,
            run_id=run.id,
            external_id=catalog_model.external_id,
            call_type="runtime_run",
            available=failure is None,
            latency_ms=round((time.perf_counter() - started) * 1000),
            upstream_status_code=upstream_status_code,
            failure=failure,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost=estimated_cost,
            price_currency=currency if estimated_cost is not None else None,
        ),
    )


def _approval_actions(snapshot, signing_key: bytes, tools: Sequence[BaseTool] = ()) -> list[dict]:
    """提取中断中的工具名和参数摘要，丢弃可能包含凭据的原始参数。"""
    actions = []
    resource_fields = {tool.name: (tool.metadata or {}).get("approval_resource_field") for tool in tools}
    calls = next(
        (
            message.tool_calls
            for message in reversed((getattr(snapshot, "values", {}) or {}).get("messages", []))
            if isinstance(message, AIMessage) and message.tool_calls
        ),
        [],
    )
    used_calls = set()
    for task in snapshot.tasks:
        for interrupt in task.interrupts:
            value = interrupt.value
            if not isinstance(value, dict) or not isinstance(value.get("action_requests"), list):
                raise ValueError("不支持的审批中断格式")
            for action in value["action_requests"]:
                if not isinstance(action, dict) or not isinstance(action.get("name"), str) or not isinstance(action.get("args"), dict):
                    raise ValueError("不支持的审批动作格式")
                arguments = json.dumps(action["args"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                digest = hmac.new(signing_key, arguments.encode(), hashlib.sha256).hexdigest()
                approved_action = {
                    "name": action["name"],
                    "arguments_hash": digest,
                }
                preview = approval_preview(action["args"])
                if preview:
                    approved_action["preview"] = preview
                for call in calls:
                    if call["id"] not in used_calls and call["name"] == action["name"] and call["args"] == action["args"]:
                        approved_action["call_id"] = call["id"]
                        used_calls.add(call["id"])
                        break
                if resource_field := resource_fields.get(action["name"]):
                    resource_id = action["args"].get(resource_field)
                    try:
                        if not isinstance(resource_id, str) or str(UUID(resource_id)) != resource_id:
                            raise ValueError("无效的文件资源 ID")
                    except (ValueError, AttributeError):
                        raise ValueError("无效的文件资源 ID") from None
                    approved_action["resource_id"] = resource_id
                actions.append(approved_action)
    if not actions:
        raise ValueError("审批中断没有待审核动作")
    return actions


def _approval_matches(actual: list[dict], approved: list[dict]) -> bool:
    """兼容旧版仅保存摘要的审批，同时核对新版资源 ID。"""
    return len(actual) == len(approved) and all(
        item.get("name") == saved.get("name")
        and item.get("arguments_hash") == saved.get("arguments_hash")
        and ("resource_id" not in saved or item.get("resource_id") == saved["resource_id"])
        and ("action_id" not in saved or item.get("action_id") == saved["action_id"])
        for item, saved in zip(actual, approved, strict=True)
    )


async def _stream_model_text(
    runtime: RuntimeAdapter,
    invocation: dict | Command,
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    lease_token: str,
    *,
    publish_text: bool = True,
    check_skill_reports: bool = False,
    publish_reasoning: bool = True,
) -> None:
    """在 150 毫秒、2 KiB 或模型消息边界处刷出公开增量。"""
    events: asyncio.Queue[tuple[str, object] | Exception | None] = asyncio.Queue(maxsize=1)
    loop = asyncio.get_running_loop()

    async def read_events() -> None:
        """在同一任务内推进并关闭模型异步流，保留其上下文变量。"""
        try:
            async with aclosing(runtime.events(invocation)) as source:
                async for event in source:
                    await events.put(event)
                    await events.join()
        except Exception as exc:
            await events.put(exc)
        else:
            await events.put(None)

    async def write_events() -> None:
        """按源事件顺序保存公开正文和思考，空闲时也按时刷出。"""
        segment_id = None
        fragments: list[tuple[RunEventType, str]] = []
        size = 0
        deadline = None
        handled = False

        async def flush() -> None:
            """在一次事务中保留相邻增量及其顺序。"""
            nonlocal size, deadline
            if fragments:
                async with sessions.begin() as db:
                    visible = fragments
                    if check_skill_reports and any(kind == RunEventType.TEXT_DELTA for kind, _ in fragments) and await required_report_skill_ids(db, run_id):
                        visible = [(kind, text) for kind, text in fragments if kind == RunEventType.REASONING_DELTA]
                    await append_model_deltas(db, run_id, lease_token, visible)
                fragments.clear()
            size = 0
            deadline = None

        async def buffer(kind: RunEventType, text: str) -> None:
            """按 UTF-8 字符边界分批，并合并相邻同类增量。"""
            nonlocal size, deadline
            remaining = text.encode()
            while remaining:
                part = remaining[: 2048 - size].decode(errors="ignore")
                if not part:
                    await flush()
                    continue
                if not fragments:
                    deadline = loop.time() + 0.15
                length = len(part.encode())
                remaining = remaining[length:]
                size += length
                if fragments and fragments[-1][0] == kind:
                    fragments[-1] = (kind, fragments[-1][1] + part)
                else:
                    fragments.append((kind, part))
                if size == 2048:
                    await flush()

        while True:
            if handled:
                events.task_done()
                handled = False
            try:
                async with asyncio.timeout_at(deadline):
                    event = await events.get()
            except TimeoutError:
                await flush()
                continue
            if event is None or isinstance(event, Exception):
                await flush()
                if event is not None:
                    raise event
                return
            handled = True
            mode, payload = event
            if mode == "updates" and isinstance(payload, dict) and "model" in payload and segment_id is not None:
                await flush()
                async with sessions.begin() as db:
                    await append_model_boundary(db, run_id, lease_token, segment_id, finished=True)
                segment_id = None
            if mode != "messages":
                continue
            message, metadata = payload
            if metadata.get("langgraph_node") != "model" or not isinstance(message, (AIMessage, AIMessageChunk)):
                continue
            identity = str(message.id or f"step:{metadata.get('langgraph_step', 0)}")
            if segment_id != identity:
                await flush()
                async with sessions.begin() as db:
                    await append_model_boundary(db, run_id, lease_token, identity)
                segment_id = identity
            if publish_reasoning:
                await buffer(RunEventType.REASONING_DELTA, public_reasoning_text(message))
            if publish_text:
                await buffer(RunEventType.TEXT_DELTA, str(message.text))

    tasks = (asyncio.create_task(read_events()), asyncio.create_task(write_events()))
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _has_required_artifacts(db: AsyncSession, run_id: str, owner_id: int, suffixes: frozenset[str]) -> bool:
    """检查本轮暂存的模型产物是否覆盖用户要求的文件格式。"""
    filenames = (
        await db.scalars(
            select(Artifact.filename).where(
                Artifact.run_id == run_id,
                Artifact.owner_id == owner_id,
                Artifact.source == ArtifactOrigin.GENERATED,
                Artifact.state == ArtifactState.PENDING,
                Artifact.tool_result.is_(None),
                Artifact.is_deleted == 0,
                Artifact.status == 1,
                Artifact.publication_key.like("model-%"),
            ),
        )
    ).all()
    return bool(filenames) and suffixes <= {Path(filename).suffix.lower() for filename in filenames}


def _artifact_retry_tools_available(suffixes: frozenset[str], tools: list[BaseTool]) -> bool:
    """判断当前工具集合能否补救所要求格式的缺失产物。"""
    available = {suffix for tool in tools for suffix in (tool.metadata or {}).get("artifact_suffixes", ())}
    return bool(available) and suffixes <= available


async def _watch_run(
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    lease_token: str,
    task: asyncio.Task,
    *,
    stop: asyncio.Event,
    poll_seconds: float,
    lease_seconds: int,
    approval_settings: Callable[[], McpApprovalSettings],
    watched_tool_ids: Callable[[str], set[int]] | None = None,
    skill_names: frozenset[str] = frozenset(),
) -> None:
    """续租并周期复核用户、Agent、交接资料和在途工具的访问权限。"""
    verified_resources: VerifiedRunResources | None = None
    while not stop.is_set() and not task.done():
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
            return
        except TimeoutError:
            pass
        if task.done():
            return
        try:
            should_cancel = False
            async with sessions.begin() as db:
                run = await db.get(AgentRun, run_id)
                if run is None or run.state != RunState.RUNNING or run.lease_token != lease_token:
                    should_cancel = True
                else:
                    session_tools = watched_tool_ids(run_id) if watched_tool_ids is not None else set()
                    should_cancel, verified_resources = await revalidate_run_access(
                        db,
                        run,
                        session_tools,
                        skill_names,
                        verified_resources,
                        approval_settings,
                        running=True,
                    )
                    if should_cancel:
                        await request_cancel(db, run_id, run.owner_id)
                    else:
                        await heartbeat_run(db, run_id, lease_token, lease_seconds=lease_seconds)
            if should_cancel:
                task.cancel()
                return
        except RunConflictError as exc:
            task.cancel()
            raise LeaseMonitorError("运行租约状态已变化") from exc
        except Exception as exc:
            task.cancel()
            raise LeaseMonitorError("运行租约监视失败") from exc


async def _finish_interrupted(
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    lease_token: str,
    failure_code: str,
    *,
    catalog_model: ModelCatalog | None = None,
    started: float | None = None,
    model_usage: Sequence | None = None,
    upstream_status_code: int | None = None,
) -> AgentRun:
    """优先确认已请求的取消，否则将当前执行失败分类入库。"""
    for attempt in range(3):
        try:
            async with sessions.begin() as db:
                run = await db.get(AgentRun, run_id)
                if run is None:
                    raise RunConflictError("运行已不存在")
                if run.state == RunState.CANCEL_REQUESTED and run.lease_token == lease_token:
                    result = await acknowledge_cancel(db, run_id, lease_token)
                    _record_runtime_call(db, run, catalog_model, started, failure="cancelled", messages=model_usage)
                    return result
                if run.state == RunState.RUNNING and run.lease_token == lease_token:
                    if failure_code in set(RunTimeoutReason):
                        result = await timeout_run(db, run_id, lease_token, failure_code)
                    else:
                        result = await fail_run(db, run_id, lease_token, failure_code)
                    if failure_code in {RunModelFailureReason.AUTHENTICATION, RunModelFailureReason.ACCESS_DENIED, RunModelFailureReason.NOT_FOUND}:
                        attempt = await db.scalar(
                            select(AgentRunEvent.details)
                            .where(AgentRunEvent.run_id == run.id, AgentRunEvent.event_type == RunEventType.MODEL_ATTEMPT_STARTED)
                            .order_by(AgentRunEvent.sequence.desc())
                            .limit(1),
                        )
                        attempted_model_id = (attempt or {}).get("trace", {}).get("model_id")
                        failed_model = catalog_model
                        if attempted_model_id is not None:
                            failed_model = await db.get(ModelCatalog, attempted_model_id)
                        await record_model_availability(db, failed_model, failure=failure_code)
                    _record_runtime_call(db, run, catalog_model, started, failure=failure_code, messages=model_usage, upstream_status_code=upstream_status_code)
                    return result
                return run
        except RunConflictError:
            continue
        except OperationalError as exc:
            error_code = getattr(exc.orig, "sqlite_errorcode", None)
            if error_code is None or error_code & 0xFF not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt == 2:
                raise
            # SQLite 读事务升级遇到并发写入时，回滚后重新读取状态和租约。
            await asyncio.sleep(0.02 * (attempt + 1))
    async with sessions() as db:
        latest = await db.get(AgentRun, run_id)
        if latest is None:
            raise RunConflictError("运行已不存在")
        return latest


@dataclass(frozen=True, kw_only=True)
class RunExecutionSettings:
    """保存一次运行准备所需的部署配置。"""

    approval_signing_key: bytes = field(repr=False)
    approval_ttl_seconds: int
    artifacts: ArtifactSettings
    artifact_retention_days: int
    recursion_limit: int
    attachment_context_max_bytes: int
    mcp_approval: Callable[[], McpApprovalSettings]
    mcp_schema_mode: McpToolSchemaMode
    mcp_limits: McpTransportLimits
    tool_timeouts: ToolTimeouts
    tool_admission: ToolAdmissionLimits
    result_limits: ToolResultLimits
    sandbox_limits: ScriptSandboxLimits
    model_retry: ModelRetrySettings
    checkpoint: CheckpointSettings
    retrieval: RetrievalSettings = field(default_factory=RetrievalSettings.capture)
    tool_metrics_endpoint: str | None = None
    model_fallback_ids: Mapping[int, int] = field(default_factory=dict)

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "RunExecutionSettings":
        """从部署配置提取供运行准备和工具使用的值。"""
        source = config if config is not None else get_config()

        def current_mcp_approval() -> McpApprovalSettings:
            """复核授权时重新采集审批约束，使收紧策略可以中断在途调用。"""
            return McpApprovalSettings.capture(config if config is not None else get_config())

        return cls(
            approval_signing_key=source.SECRET_KEY.encode(),
            approval_ttl_seconds=source.AGENT_APPROVAL_TTL_SECONDS,
            artifacts=ArtifactSettings.capture(source),
            artifact_retention_days=source.ARTIFACT_RETENTION_DAYS,
            recursion_limit=source.RUNTIME_RECURSION_LIMIT,
            attachment_context_max_bytes=source.ATTACHMENT_CONTEXT_MAX_BYTES,
            mcp_approval=current_mcp_approval,
            mcp_schema_mode=source.MCP_TOOL_SCHEMA_MODE,
            mcp_limits=McpTransportLimits.capture(source),
            tool_timeouts=ToolTimeouts.capture(source),
            tool_admission=ToolAdmissionLimits.capture(source),
            result_limits=ToolResultLimits.capture(source),
            sandbox_limits=ScriptSandboxLimits.capture(source),
            model_retry=ModelRetrySettings.capture(source),
            model_fallback_ids=dict(source.MODEL_FALLBACK_IDS),
            checkpoint=CheckpointSettings.capture(source),
            retrieval=RetrievalSettings.capture(source),
            tool_metrics_endpoint=str(source.TOOL_OTEL_METRICS_ENDPOINT) if source.TOOL_OTEL_METRICS_ENDPOINT else None,
        )


async def execute_text_run(
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    model: BaseChatModel | None,
    checkpoint_path: Path,
    *,
    resolve_model: ModelResolver | None = None,
    resolve_tools: ToolResolver | None = None,
    resume: bool = False,
    mcp_worker_id: str | None = None,
    timeout_seconds: float | None = None,
    lease_seconds: int = 30,
    poll_seconds: float = 5,
    worker_shutdown: asyncio.Event | None = None,
    claimed_run: AgentRun | None = None,
    settings: RunExecutionSettings | None = None,
) -> AgentRun:
    """领取或恢复运行，在剩余执行预算内准备上下文、运行模型和保存结果。"""
    if timeout_seconds is not None and timeout_seconds <= 0 or lease_seconds <= 0 or not 0 < poll_seconds < lease_seconds / 2:
        raise ValueError("无效的执行超时或租约参数")
    if (model is None) == (resolve_model is None):
        raise ValueError("必须且只能指定一种模型来源")
    if resume and resolve_tools is None:
        raise ValueError("恢复审批运行必须重新解析可用工具")
    settings = settings if settings is not None else RunExecutionSettings.capture()
    if claimed_run is None:
        async with sessions.begin() as db:
            candidate = await db.get(AgentRun, run_id)
            if candidate is not None and candidate.mcp_worker_id is not None and candidate.mcp_worker_id != mcp_worker_id:
                raise RunConflictError("MCP 会话属于另一 Worker，禁止跨进程恢复")
            acquire = resume_approved_run if resume else claim_run
            run = await acquire(db, run_id, lease_seconds=lease_seconds, policies=settings.model_retry.run_policies)
    else:
        if claimed_run.id != run_id or claimed_run.state != RunState.RUNNING or not claimed_run.lease_token:
            raise RunConflictError("批量领取的运行租约无效")
        run = claimed_run
    remaining = (run.execution_deadline_at - shanghai_now(naive=True)).total_seconds() if run.execution_deadline_at is not None else None
    deadline = asyncio.timeout(remaining)
    try:
        async with deadline:
            return await _execute_claimed_text_run(
                sessions,
                run,
                model,
                checkpoint_path,
                resolve_model,
                resolve_tools,
                resume,
                timeout_seconds,
                lease_seconds,
                poll_seconds,
                settings=settings,
            )
    except TimeoutError:
        if not deadline.expired():
            raise
        return await _finish_interrupted(sessions, run_id, run.lease_token, RunTimeoutReason.EXECUTION)
    except asyncio.CancelledError:
        if worker_shutdown is None or not worker_shutdown.is_set():
            raise
        async with sessions.begin() as db:
            return await cancel_worker_run(db, run_id, run.lease_token) or run


@dataclass(frozen=True)
class RunAnswerPolicy:
    """决定模型草稿能否直接发布，以及如何生成可交付的答复。"""

    verify: Callable[[AsyncSession, AgentRun, str], Awaitable[str]] | None = None

    @property
    def requires_verification(self) -> bool:
        """有证据复核时，草稿和推理都先留在内部。"""
        return self.verify is not None

    async def resolve(self, db: AsyncSession, run: AgentRun, draft: str) -> str:
        """把草稿交给已选的复核器，普通对话直接使用草稿。"""
        return await self.verify(db, run, draft) if self.verify is not None else draft


@dataclass(frozen=True, kw_only=True)
class PreparedRunContext:
    """保存一次运行准备阶段的权限快照、模型及交付约束。"""

    run: AgentRun
    model: BaseChatModel
    config: RuntimeRunConfig
    middleware: RunContext
    approval_ttl_seconds: int
    artifact_retention_days: int
    input_content: str | list[dict]
    tools: list[BaseTool]
    interrupt_on: dict[str, bool]
    skill_files: dict[str, str]
    approval: RunApproval | None
    denied_names: set[str]
    original_calls: set[str | None]
    session_allowed_names: set[str]
    activated_skills: set[str]
    catalog_model: ModelCatalog | None
    workspace_thread_id: str | None
    answer: RunAnswerPolicy
    delivery: "ArtifactDelivery"

    @property
    def defer_text(self) -> bool:
        """需要复核证据、用量或产物时，等约束检查通过后再交付正文。"""
        return (
            self.answer.requires_verification
            or self.run.max_total_tokens is not None
            or self.run.max_estimated_cost is not None
            or self.delivery.suffixes is not None
        )


async def _prepare_run_context(
    sessions: async_sessionmaker[AsyncSession],
    run: AgentRun,
    model: BaseChatModel | None,
    resolve_model: ModelResolver | None,
    resolve_tools: ToolResolver | None,
    resume: bool,
    lease_seconds: int,
    *,
    settings: RunExecutionSettings,
) -> PreparedRunContext | AgentRun:
    """读取并验证运行开始所需的模型、授权、输入和交付约束。"""
    run_id = run.id
    lease_token = run.lease_token
    async with sessions.begin() as db:
        run = await db.get(AgentRun, run_id)
        if run is None:
            raise RunConflictError("运行已不存在")
        if run.state == RunState.CANCEL_REQUESTED and run.lease_token == lease_token:
            return await acknowledge_cancel(db, run_id, lease_token)
        if run.state != RunState.RUNNING or run.lease_token != lease_token:
            return run
        user = await db.get(Admin, run.owner_id)
        if user is None or user.status != 1 or user.is_deleted != 0:
            return await fail_run(db, run_id, lease_token, "runtime_error")
        if not await can_access_run_agent(db, run.agent_id, run.owner_id):
            return await fail_run(db, run_id, lease_token, "agent_access_revoked")
        if run.workspace_step is not None:
            agent = await db.get(AgentConfig, run.agent_id)
            if agent is None or agent.is_deleted or not agent.enabled:
                return await fail_run(db, run_id, lease_token, "agent_access_revoked")
        try:
            skill_files = await load_run_skill_files(db, run_id, run.owner_id)
        except Exception:
            return await fail_run(db, run_id, lease_token, RunRuntimeFailureReason.SKILL_ACCESS_REVOKED)
        input_text = await db.scalar(select(AgentRunMessage.content).where(AgentRunMessage.run_id == run_id, AgentRunMessage.role == MessageRole.USER))
        if input_text is None:
            return await fail_run(db, run_id, lease_token, "runtime_error")
        required_report_ids = await required_report_skill_ids(db, run_id)
        origin = await workspace_origin(db, run)
        workspace_thread_id = origin[0] if origin is not None and run.session_id is None else None
        enforce_artifact = run.session_id is not None or (workspace_thread_id is not None and run.enable_text_artifact_tool)
        input_text, workspace_guidance, workspace_data = await workspace_prompt_context(db, run, input_text)
        knowledge_question = input_text
        strict_knowledge = run.agent_knowledge_mode == KnowledgeAnswerMode.KNOWLEDGE_ONLY
        required_artifact_suffixes = requested_artifact_suffixes(input_text) if enforce_artifact else None
        if required_report_ids:
            required_artifact_suffixes = (required_artifact_suffixes or frozenset()) | {".docx"}
        image_blocks: list[dict] = []
        data_blocks: list[dict] = []
        if workspace_data:
            data_blocks.append(dict(type="text", text=workspace_data))
        try:
            if resume:
                await workspace_predecessors(db, run)
                if not await can_read_workspace_sources(db, run):
                    raise WorkspaceHandoffUnavailable("交付资料的访问权限已变化")
            else:
                handoff = await workspace_handoff_text(db, run)
                if handoff:
                    data_blocks.append(
                        {
                            "type": "text",
                            "text": handoff,
                        }
                    )
        except WorkspaceHandoffUnavailable:
            return await fail_run(db, run_id, lease_token, RunRuntimeFailureReason.WORKSPACE_HANDOFF_UNAVAILABLE)
        human_resume = resume and (run.human_pause or {}).get("status") == HumanPauseStatus.READY
        if not resume or human_resume:
            try:
                attachment_context = await asyncio.wait_for(
                    load_model_attachment_context(db, run_id, run.owner_id, max_bytes=settings.attachment_context_max_bytes, artifacts=settings.artifacts),
                    timeout=min(10, lease_seconds / 2),
                )
                image_blocks = await asyncio.wait_for(
                    load_model_image_context(db, run_id, run.owner_id, agent_id=run.agent_id, artifacts=settings.artifacts),
                    timeout=min(10, lease_seconds / 2),
                )
            except (AttachmentContextUnavailable, TimeoutError):
                return await fail_run(db, run_id, lease_token, "attachment_unavailable")
            block = attachment_prompt_block(attachment_context, run.paged_attachment_ids or [], run_id=run_id, agent_id=run.agent_id)
            if block is not None:
                data_blocks.append(block)
        if resolve_model is not None:
            try:
                model = await resolve_model(db, run)
            except Exception:  # noqa: BLE001 - 配置和凭据异常只保存脱敏故障类别。
                return await fail_run(db, run_id, lease_token, "runtime_error")
        try:
            authorized_tools = await load_run_tools(db, run_id, run.owner_id, approval_settings=settings.mcp_approval())
        except ScriptEnvironmentNotReady:
            return await fail_run(db, run_id, lease_token, RunRuntimeFailureReason.SCRIPT_ENVIRONMENT_NOT_READY)
        except Exception:
            return await fail_run(db, run_id, lease_token, RunRuntimeFailureReason.TOOL_ACCESS_REVOKED)
        tools: list[BaseTool] = []
        interrupt_on: dict[str, bool] = {}
        execution = ToolContext(
            sessions,
            run_id,
            run.owner_id,
            lease_token,
            mcp_limits=settings.mcp_limits,
            timeouts=settings.tool_timeouts,
            result_limits=settings.result_limits,
            artifacts=settings.artifacts,
            sandbox_limits=settings.sandbox_limits,
            retrieval=settings.retrieval,
        )
        if resolve_tools is not None:
            try:
                resolve_authorized = getattr(resolve_tools, "resolve_authorized", None)
                if resolve_authorized is None:
                    tools, interrupt_on = await resolve_tools(db, run)
                else:
                    tools, interrupt_on = await resolve_authorized(db, run, authorized_tools, execution=execution)
            except Exception:  # noqa: BLE001 - 工具授权或配置异常不包含在公开结果中。
                return await fail_run(db, run_id, lease_token, "runtime_error")
            tool_names = [tool.name for tool in tools]
            if len(tool_names) != len(set(tool_names)) or set(tool_names) & RESERVED_TOOL_NAMES:
                return await fail_run(db, run_id, lease_token, "runtime_error")
            if not set(interrupt_on) <= set(tool_names):
                return await fail_run(db, run_id, lease_token, "runtime_error")
        approval = await db.scalar(
            select(RunApproval).where(RunApproval.run_id == run_id, RunApproval.checkpoint_id == run.checkpoint_id),
        ) if resume else None
        if resume and tools:
            pending = {action["name"] for action in approval.actions} if approval is not None else set()
            if human_resume:
                pending.update((run.human_pause or {}).get("tool_names", []))
            by_name = {tool.name: tool for tool in tools}
            for old, current in (
                ("list_text_artifacts", "list_session_files"), ("list_session_artifacts", "list_session_files"),
                ("read_text_artifact", "read_session_file"), ("read_generated_artifact", "read_session_file"),
            ):
                if old in pending and old not in by_name and current in by_name:
                    target = by_name[current]
                    metadata = {**(target.metadata or {}), "checkpoint_only": True}
                    tools.append(target.model_copy(update={"name": old, "metadata": metadata}))
                    if old == "read_text_artifact":
                        interrupt_on[old] = True
        available_tools = [item for item, _ in authorized_tools]
        fixed_tools = {model_tool_name(item): item for item in available_tools}
        fixed_tool_ids = {tool.name: fixed_tools[tool.name].id for tool in tools if tool.name in fixed_tools}
        for tool in tools:
            declared_id = (tool.metadata or {}).get("fixed_tool_id")
            if declared_id is not None and fixed_tool_ids.get(tool.name) != declared_id:
                return await fail_run(db, run_id, lease_token, RunRuntimeFailureReason.TOOL_ACCESS_REVOKED)
        deferred_names = {name for name, item in fixed_tools.items() if item.kind == ToolKind.MCP}
        deferred_tools = (
            {tool.name: tool for tool in tools if tool.name in deferred_names} if settings.mcp_schema_mode == McpToolSchemaMode.DYNAMIC else {}
        )
        if deferred_tools:
            tools.append(make_tool_search(execution, deferred_tools, authorized_tools))
        aliases = tool_name_aliases(available_tools, {tool.name for tool in tools} | RESERVED_TOOL_NAMES)
        catalog = skill_tool_catalog(available_tools, aliases)
        skill_files = {path: content + catalog if path.endswith("/SKILL.md") else content for path, content in skill_files.items()}
        if resume and not human_resume and not tools:
            return await fail_run(db, run_id, lease_token, "runtime_error")
        denied_names = await denied_tool_names(db, run_id, (tool.name for tool in tools))
        original_calls = {action.get("call_id") for action in approval.actions} if approval is not None else set()
        session_allowed_names = set(await allowed_session_tools(db, run))
        skill_approval_sources = await skill_tool_approval_sources(
            db, run_id, available_tools, require_mcp_approval=run.require_mcp_approval or settings.mcp_approval().force_approval,
        ) if skill_files else {}
        activated_skills = set()
        if skill_approval_sources:
            completed_skill_reads = await db.execute(
                select(AgentRunEvent.tool_name, AgentRunEvent.details).where(
                    AgentRunEvent.run_id == run_id,
                    AgentRunEvent.event_type == RunEventType.TOOL_COMPLETED,
                    AgentRunEvent.tool_name.in_(set().union(*skill_approval_sources.values())),
                )
            )
            activated_skills = {name for name, details in completed_skill_reads if (details or {}).get("skill_phase") == SkillActivityPhase.INSTRUCTIONS}
        knowledge_scope = await load_knowledge_scope(db, run) if any((tool.metadata or {}).get("trace_kind") == RunCallKind.KNOWLEDGE for tool in tools) else []
        catalog_model = await db.get(ModelCatalog, run.model_id) if run.model_id is not None else None
        if image_blocks and (catalog_model is None or ModelCapability.VISION not in (catalog_model.verified_capabilities or [])):
            return await fail_run(db, run_id, lease_token, "attachment_unavailable")

    if catalog_model is not None and catalog_model.availability_failure:
        return await _finish_interrupted(sessions, run_id, lease_token, catalog_model.availability_failure)
    assert model is not None
    runtime_config = RuntimeRunConfig.from_run(
        run,
        tools,
        context_window=catalog_model.context_window if catalog_model is not None else None,
        model_name=catalog_model.display_name if catalog_model is not None else None,
        model_external_id=catalog_model.external_id if catalog_model is not None else None,
        knowledge_scope=knowledge_scope,
        workspace_guidance=workspace_guidance,
        recursion_limit=settings.recursion_limit,
        attachment_context_max_bytes=settings.attachment_context_max_bytes,
    )
    input_content = (
        [
            {
                "type": "text",
                "text": input_text,
            },
            *data_blocks,
            *image_blocks,
        ]
        if data_blocks or image_blocks
        else input_text
    )

    async def transform_knowledge_answer(db: AsyncSession, current: AgentRun, answer: str) -> str:
        """按当前证据与权限验证严格知识库模式的最终回复。"""
        return await verified_knowledge_answer(db, current, knowledge_question, answer)

    tool_limits = settings.tool_admission
    middleware = RunContext(
        execution=execution,
        approval_signing_key=settings.approval_signing_key,
        mcp_approval=settings.mcp_approval,
        tool_parallelism=min(tool_limits.call_run, tool_limits.call_user, tool_limits.call_global),
        tool_timeout_seconds=run.tool_timeout_seconds,
        tool_admission_limits=tool_limits,
        model_timeout_seconds=run.model_timeout_seconds,
        model_retry=settings.model_retry,
        max_total_tokens=run.max_total_tokens,
        max_estimated_cost=run.max_estimated_cost,
        cost_input_price=run.cost_input_price,
        cost_output_price=run.cost_output_price,
        allowed_names=frozenset(tool.name for tool in tools),
        approved_call_ids=frozenset(call_id for call_id in original_calls if call_id is not None),
        skill_paths=frozenset(skill_files),
        skill_names=frozenset(path.split("/", 3)[2] for path in skill_files),
        skill_approval_sources=skill_approval_sources,
        tool_aliases=aliases,
        deferred_tools=deferred_tools,
        fixed_tool_ids=fixed_tool_ids,
        memory_tool_names=frozenset(tool.name for tool in tools if (tool.metadata or {}).get("trace_kind") == RunCallKind.MEMORY),
        provider_id=catalog_model.provider_id if catalog_model is not None else None,
        fallback_id=settings.model_fallback_ids.get(run.model_id) if resolve_model is not None else None,
        memory_enabled=run.session_id is not None,
    )
    return PreparedRunContext(
        run=run,
        model=model,
        config=runtime_config,
        middleware=middleware,
        approval_ttl_seconds=settings.approval_ttl_seconds,
        artifact_retention_days=settings.artifact_retention_days,
        input_content=input_content,
        tools=tools,
        interrupt_on=interrupt_on,
        skill_files=skill_files,
        approval=approval,
        denied_names=denied_names,
        original_calls=original_calls,
        session_allowed_names=session_allowed_names,
        activated_skills=activated_skills,
        catalog_model=catalog_model,
        workspace_thread_id=workspace_thread_id,
        answer=RunAnswerPolicy(verify=transform_knowledge_answer if strict_knowledge else None),
        delivery=ArtifactDelivery(required_artifact_suffixes),
    )


@dataclass(frozen=True, kw_only=True)
class RunInvocation:
    """已核对的运行输入及记录本次新增消息的起点。"""

    value: Command | dict
    previous_message_count: int


async def _reconcile_checkpoint(
    sessions: async_sessionmaker[AsyncSession],
    context: PreparedRunContext,
    runtime: DeepAgentsRuntimeAdapter,
    *,
    resume: bool,
) -> RunInvocation | None:
    """核对已发布检查点、审批与权限，准备新的输入或审批恢复指令。"""
    run, approval = context.run, context.approval
    run_id, thread_id, lease_token = run.id, run.thread_id, run.lease_token
    tools, interrupt_on = context.tools, context.interrupt_on
    workspace_thread_id = context.workspace_thread_id
    input_content, skill_files = context.input_content, context.skill_files
    snapshot = await runtime.state()
    actual_checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
    async with sessions() as db:
        statement = (
            select(AgentRun)
            .where(
                AgentRun.thread_id == thread_id,
                AgentRun.owner_id == run.owner_id,
                (AgentRun.state == RunState.COMPLETED) | (AgentRun.state == RunState.FAILED) & (AgentRun.failure_code == "artifact_required"),
                AgentRun.checkpoint_id.is_not(None),
            )
            .order_by(AgentRun.update_time.desc(), AgentRun.id.desc())
            .limit(1)
        )
        expected_run = await db.scalar(statement)
        expected_checkpoint_id = expected_run.checkpoint_id if expected_run is not None else None
        checkpoint_run_id = (snapshot.metadata or {}).get("run_id")
        if isinstance(checkpoint_run_id, str):
            checkpoint_run_id = checkpoint_run_id.removesuffix(":retry")
        checkpoint_run = await db.get(AgentRun, checkpoint_run_id) if isinstance(checkpoint_run_id, str) else None
    recovered_messages = []
    if (
        not resume
        and actual_checkpoint_id != expected_checkpoint_id
        and checkpoint_run is not None
        and checkpoint_run.owner_id == run.owner_id
        and checkpoint_run.agent_id == run.agent_id
        and checkpoint_run.session_id == run.session_id
        and checkpoint_run.thread_id == thread_id
        and checkpoint_run.state in {RunState.FAILED, RunState.CANCELLED, RunState.TIMED_OUT}
        and checkpoint_run.create_time < run.create_time
        and (expected_run is None or expected_run.create_time < checkpoint_run.create_time)
    ):
        async with sessions() as db:
            safe_rewind = await _can_rewind_failed_run(db, checkpoint_run)
            if (
                not safe_rewind
                and run.session_id is not None
                and run.workspace_step is None
                and workspace_thread_id is None
                and checkpoint_run.state in {RunState.FAILED, RunState.TIMED_OUT}
                and await _can_rewind_failed_run(db, checkpoint_run, allow_completed_effects=True)
            ):
                recovered_messages = await failed_run_messages(db, checkpoint_run)
        if safe_rewind or recovered_messages:
            if expected_run is not None:
                runtime.config["configurable"]["checkpoint_id"] = expected_checkpoint_id
                snapshot = await runtime.state()
                actual_checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
            elif await runtime.rewind_to_empty_start():
                snapshot = await runtime.state()
                actual_checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
                expected_checkpoint_id = actual_checkpoint_id
    # 检查点可能先于业务事务提交；恢复审批还须核对已批准动作与当前工具授权。
    pause = run.human_pause or {}
    if resume and pause.get("status") == HumanPauseStatus.READY:
        pending = human_pause_interrupt(snapshot)
        if (
            actual_checkpoint_id != run.checkpoint_id
            or pending is None
            or pending["version"] != pause["version"]
            or pending["boundary"] != pause["boundary"]
            or pending["tool_names"] != pause["tool_names"]
            or pending.get("question") != pause.get("question")
        ):
            return None
        return RunInvocation(value=Command(resume=pause["version"]), previous_message_count=len(snapshot.values.get("messages", [])))
    if resume:
        try:
            signing_key = context.middleware.approval_signing_key
            actions = _approval_actions(snapshot, signing_key, tools) if snapshot.next else []
            async with sessions() as db:
                actions = await bind_actions(
                    db,
                    run_id,
                    actual_checkpoint_id,
                    actions,
                    signing_key=signing_key,
                    saved_actions=approval.actions if approval is not None else None,
                )
        except ValueError:
            return None
        allowed_names = {tool.name for tool in tools if interrupt_on.get(tool.name)}
        checkpoint_valid = (
            actual_checkpoint_id == run.checkpoint_id
            and approval is not None
            and approval.state in {ApprovalState.APPROVED, ApprovalState.RESOLVED}
            and _approval_matches(actions, approval.actions)
            and all(action["name"] in allowed_names for action in actions)
        )
    else:
        checkpoint_valid = actual_checkpoint_id == expected_checkpoint_id
    if not checkpoint_valid:
        return None
    history_seed = []
    if not resume:
        async with sessions() as db:
            if expected_run is None and (run.session_id is not None or workspace_thread_id is not None):
                history_seed = await handoff_messages(db, run, workspace_thread_id=workspace_thread_id)
            else:
                history_seed = await cancelled_messages_since(db, run, expected_run)
        history_seed.extend(recovered_messages)
    if resume and approval.decisions:
        async with sessions.begin() as db:
            for index, (action, decision) in enumerate(zip(approval.actions, approval.decisions, strict=True)):
                if decision == "reject":
                    await append_tool_event(
                        db,
                        run_id,
                        lease_token,
                        RunEventType.TOOL_FAILED,
                        str(uuid5(NAMESPACE_URL, f"{run_id}:{action.get('call_id', action.get('action_id', index))}")),
                        action["name"],
                        failure_code=RunCallFailure.USER_REJECTED,
                    )
    previous_message_count = len(snapshot.values.get("messages", [])) + len(history_seed)
    invocation = (
        Command(
            resume={
                "decisions": [
                    {
                        "type": decision,
                        **(
                            {
                                "message": "用户拒绝了本次操作，工具未执行。继续整理已完成的结果；本轮禁止更换调用 ID、参数或等价工具绕过拒绝。",
                            }
                            if decision == "reject"
                            else {}
                        ),
                    }
                    for decision in (approval.decisions or ["approve"] * len(actions))
                ],
            },
        )
        if resume
        else {
            "messages": [
                *history_seed,
                HumanMessage(content=input_content),
            ],
        }
    )
    if not resume:
        previous_files = snapshot.values.get("files") or {}
        invocation["files"] = {
            **{path: None for path in previous_files if path.startswith("/skills/")},
            **{path: create_file_data(content) for path, content in skill_files.items()},
        }
        invocation["skills_metadata"] = None
    return RunInvocation(value=invocation, previous_message_count=previous_message_count)


@dataclass
class ArtifactDelivery:
    """复核本轮实际交付格式，并在预算允许时准备一次补救输入。"""

    suffixes: frozenset[str] | None

    async def retry_input(
        self,
        sessions: async_sessionmaker[AsyncSession],
        run: AgentRun,
        tools: list[BaseTool],
        *,
        may_retry: bool,
    ) -> dict | None:
        """刷新执行中动态增加的 Skill 报告要求，再检查可用工具和剩余额度。"""
        async with sessions() as db:
            report_ids = await required_report_skill_ids(db, run.id)
            if report_ids:
                self.suffixes = (self.suffixes or frozenset()) | {".docx"}
            if not may_retry or self.suffixes is None or await self.delivered(db, run):
                return None
            current = await db.get(AgentRun, run.id)
        if (
            current is None
            or current.state != RunState.RUNNING
            or current.lease_token != run.lease_token
            or not _artifact_retry_tools_available(self.suffixes, tools)
            or current.max_model_calls is not None and current.model_call_count + 2 > current.max_model_calls
            or current.max_tool_calls is not None and current.tool_call_count >= current.max_tool_calls
        ):
            return None
        formats = ", ".join(sorted(self.suffixes)) or "用户要求的文件格式"
        return {
            "messages": [
                {
                    "role": MessageRole.USER.value,
                    "content": (
                        "系统内部纠正提示（不是新的用户消息）：上一轮尚未交付满足本轮要求的文件。"
                        f"请调用文件生成工具交付 {formats} 文件，再给出最终回复；代码块不能代替文件。"
                        + (f"必须调用 render_skill_document，逐一交付 Skill {report_ids} 的模板报告。" if report_ids else "")
                    ),
                },
            ],
        }

    async def delivered(self, db: AsyncSession, run: AgentRun) -> bool:
        """核对要求的文件和模板报告均已交付。"""
        return self.suffixes is None or (
            await _has_required_artifacts(db, run.id, run.owner_id, self.suffixes)
            and await required_report_delivered(db, run.id)
        )


async def _run_loop(
    sessions: async_sessionmaker[AsyncSession],
    context: PreparedRunContext,
    build_runtime: Callable[[], DeepAgentsRuntimeAdapter],
    runtime: DeepAgentsRuntimeAdapter,
    invocation: RunInvocation,
    *,
    started: float,
    resume: bool,
    timeout_seconds: float | None,
    lease_seconds: int,
    poll_seconds: float,
    resolve_tools: ToolResolver | None,
) -> AgentRun:
    """运行模型图、持久化审批中断，并在符合条件时发起一次产物补救。"""
    run, tools, catalog_model = context.run, context.tools, context.catalog_model
    run_id, lease_token = run.id, run.lease_token
    check_skill_reports = any((tool.metadata or {}).get("renders_skill_report") for tool in tools)
    previous_message_count = invocation.previous_message_count
    current_input = invocation.value
    deadline = time.monotonic() + timeout_seconds if timeout_seconds is not None else None
    for attempt in range(2):
        task = asyncio.create_task(
            _stream_model_text(
                runtime,
                current_input,
                sessions,
                run_id,
                lease_token,
                publish_text=not context.defer_text,
                check_skill_reports=check_skill_reports,
                publish_reasoning=not context.answer.requires_verification and run.agent_thinking_mode != ModelThinkingMode.DISABLED,
            ),
        )
        stop_watch = asyncio.Event()
        watcher = asyncio.create_task(
            _watch_run(
                sessions,
                run_id,
                lease_token,
                task,
                stop=stop_watch,
                poll_seconds=poll_seconds,
                lease_seconds=lease_seconds,
                approval_settings=context.middleware.mcp_approval,
                watched_tool_ids=getattr(resolve_tools, "watched_tool_ids", None),
                skill_names=context.middleware.skill_names,
            ),
        )
        try:
            await asyncio.wait_for(task, timeout=max(0, deadline - time.monotonic()) if deadline is not None else None)
        finally:
            stop_watch.set()
            await watcher
        runtime.config["configurable"].pop("checkpoint_id", None)
        snapshot = await runtime.state()
        checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
        if not checkpoint_id:
            return await _finish_interrupted(
                sessions,
                run_id,
                lease_token,
                "checkpoint_error",
                catalog_model=catalog_model,
                started=started,
            )
        messages = snapshot.values.get("messages", [])
        new_messages = messages[previous_message_count:]
        if snapshot.next:
            if plan := human_pause_interrupt(snapshot):
                async with sessions.begin() as db:
                    paused = await save_human_pause(db, run_id, lease_token, checkpoint_id, plan, context.approval_ttl_seconds)
                    _record_runtime_call(db, run, catalog_model, started, failure=None, messages=new_messages)
                if close_connections := getattr(resolve_tools, "pause_for_approval", None):
                    close_connections(run_id)
                return paused
            signing_key = context.middleware.approval_signing_key
            actions = _approval_actions(snapshot, signing_key, tools)
            async with sessions.begin() as db:
                actions = await bind_actions(db, run_id, checkpoint_id, actions, signing_key=signing_key)
                pause_for_approval = getattr(resolve_tools, "pause_for_approval", None)
                await create_approval_request(
                    db,
                    run_id,
                    lease_token,
                    checkpoint_id,
                    actions,
                    ttl_seconds=context.approval_ttl_seconds,
                )
                if pause_for_approval is not None:
                    pause_for_approval(run_id)
                _record_runtime_call(db, run, catalog_model, started, failure=None, messages=new_messages)
                return await db.get(AgentRun, run_id)
        retry_input = await context.delivery.retry_input(sessions, run, tools, may_retry=attempt == 0 and not resume)
        if retry_input is not None:
            current_input = retry_input
            runtime = build_runtime()
            # 检查点按 run_id 去重；纠正尝试不参与无工具运行的自动补偿。
            runtime.config["metadata"]["run_id"] = f"{run_id}:retry"
            continue
        break
    return await _finalize_run(sessions, context, checkpoint_id, messages, new_messages, started)


async def _finalize_run(
    sessions: async_sessionmaker[AsyncSession],
    context: PreparedRunContext,
    checkpoint_id: str,
    messages: Sequence[BaseMessage],
    new_messages: Sequence[BaseMessage],
    started: float,
) -> AgentRun:
    """复核账号和交付约束后，在同一事务内发布终态及模型用量。"""
    run, catalog_model = context.run, context.catalog_model
    run_id, lease_token = run.id, run.lease_token
    final_text = str(messages[-1].text) if messages and isinstance(messages[-1], AIMessage) else ""
    if not final_text.strip() and not context.answer.requires_verification:
        return await _finish_interrupted(
            sessions,
            run_id,
            lease_token,
            RunModelFailureReason.EMPTY,
            catalog_model=catalog_model,
            started=started,
        )
    async with sessions.begin() as db:
        user = await db.get(Admin, run.owner_id)
        if user is None or user.status != 1 or user.is_deleted != 0:
            await request_cancel(db, run_id, run.owner_id)
            result = await acknowledge_cancel(db, run_id, lease_token)
            _record_runtime_call(db, run, catalog_model, started, failure="cancelled", messages=new_messages)
            return result
        if not await context.delivery.delivered(db, run):
            result = await fail_run(db, run_id, lease_token, "artifact_required", checkpoint_id=checkpoint_id)
            _record_runtime_call(db, run, catalog_model, started, failure="artifact_required", messages=new_messages)
            return result
        final_text = await context.answer.resolve(db, run, final_text)
        if context.defer_text:
            for offset in range(0, len(final_text), 2048):
                await append_text_delta(db, run_id, lease_token, final_text[offset : offset + 2048])
        result = await complete_run(
            db,
            run_id,
            lease_token,
            checkpoint_id=checkpoint_id,
            final_text=final_text,
            artifact_retention_days=context.artifact_retention_days,
        )
        _record_runtime_call(db, run, catalog_model, started, failure=None, messages=new_messages)
        return result


async def _execute_claimed_text_run(
    sessions: async_sessionmaker[AsyncSession],
    run: AgentRun,
    model: BaseChatModel | None,
    checkpoint_path: Path,
    resolve_model: ModelResolver | None,
    resolve_tools: ToolResolver | None,
    resume: bool,
    timeout_seconds: float | None,
    lease_seconds: int,
    poll_seconds: float,
    *,
    settings: RunExecutionSettings,
) -> AgentRun:
    """连接运行准备、检查点核对、模型图执行以及终态落库。"""
    prepared = await _prepare_run_context(sessions, run, model, resolve_model, resolve_tools, resume, lease_seconds, settings=settings)
    if isinstance(prepared, AgentRun):
        return prepared
    run, model, runtime_config = prepared.run, prepared.model, prepared.config
    run_id, lease_token = run.id, run.lease_token
    catalog_model, input_content = prepared.catalog_model, prepared.input_content
    tools, interrupt_on = prepared.tools, prepared.interrupt_on
    denied_names, original_calls, session_allowed_names = prepared.denied_names, prepared.original_calls, prepared.session_allowed_names
    skill_files = prepared.skill_files

    async def observe_context_budget(budget):
        """只保存数值与建议，不保存模型请求或工具 Schema 正文。"""
        async with sessions.begin() as db:
            await db.execute(
                update(AgentRun)
                .where(AgentRun.id == run_id, AgentRun.lease_token == lease_token, AgentRun.state == RunState.RUNNING)
                .values(context_budget=budget)
            )

    try:
        runtime_config.input_budget()
    except ValueError:
        output_reserve = runtime_config.max_output_tokens if runtime_config.max_output_tokens is not None else (runtime_config.context_window or 0) // 4
        budget = estimate_context_budget(
            [HumanMessage(content=input_content)],
            None,
            [],
            context_window=runtime_config.context_window,
            output_reserve=output_reserve,
            input_limit=max(0, (runtime_config.context_window or 0) - output_reserve - 512),
        )
        budget["scope"] = ContextBudgetScope.CURRENT_INPUT_LOWER_BOUND
        budget["fits"] = False
        budget["notice"] += " 当前输出配置未留下最小输入空间；本次仅统计当前输入下限，尚未构造系统提示和工具集合。"
        budget["suggestions"] = ["降低输出预留或选择更大窗口模型"]
        await observe_context_budget(budget)
        return await _finish_interrupted(sessions, run_id, lease_token, RunModelFailureReason.CONTEXT)

    # 当前输入本身就放不下时，摘要历史无法解决；用同一估计器直接诊断，避免无意义的模型摘要请求。
    current_budget = estimate_context_budget(
        [HumanMessage(content=input_content)],
        None,
        [],
        context_window=runtime_config.context_window,
        output_reserve=runtime_config.max_output_tokens
        if runtime_config.max_output_tokens is not None
        else (runtime_config.context_window // 4 if runtime_config.context_window else None),
        input_limit=runtime_config.request_input_budget(),
    )
    if current_budget["fits"] is False:
        current_budget["scope"] = ContextBudgetScope.CURRENT_INPUT_LOWER_BOUND
        current_budget["notice"] += " 当前输入本身已超限；本次仅统计当前输入下限，尚未构造系统提示和工具集合。"
        await observe_context_budget(current_budget)
        return await _finish_interrupted(sessions, run_id, lease_token, RunModelFailureReason.CONTEXT)

    model_usage: list[AIMessage] = []

    async def summarize_history(messages: list[BaseMessage]) -> str:
        """在运行预算内调用模型压缩历史，记录用量并拒绝空摘要。"""
        history = wrap_prompt_data(
            get_buffer_string(_summary_messages_without_images(messages)),
            PromptDataSource.CONVERSATION_HISTORY,
            run_id=run.id,
            agent_id=run.agent_id,
            owned=True,
        )
        prompt = CONVERSATION_SUMMARY_PROMPT.format(messages=history)

        async def invoke() -> AIMessage:
            """在同一摘要调用和时限内重试响应前连接失败。"""
            return await model.ainvoke([HumanMessage(content=prompt)])

        model_deadline = asyncio.timeout(run.model_timeout_seconds)
        try:
            async with model_deadline:
                response = await invoke_model_with_connection_retry(
                    invoke,
                    sessions,
                    run_id,
                    lease_token,
                    deadline=model_deadline.when(),
                    provider_id=catalog_model.provider_id if catalog_model is not None else None,
                    operation=UpstreamRetryOperation.SUMMARY,
                    reported_usage=_reported_model_usage,
                    reported_cache_read=_reported_cache_read,
                    estimated_input=count_request_tokens([HumanMessage(content=prompt)]),
                    settings=prepared.middleware.model_retry,
                )
        except TimeoutError as exc:
            if model_deadline.expired() or isinstance(exc, ModelRetryWindowExpired):
                raise ModelExecutionTimeout("摘要模型调用超过时限") from exc
            raise ModelProviderTimeout("摘要模型上游读取超时") from exc
        except (
            OpenAITimeoutError,
            AnthropicTimeoutError,
            HttpTimeoutError,
            ModelCallBudgetExceeded,
            TokenBudgetExceeded,
            CostBudgetExceeded,
            RunConflictError,
        ):
            raise
        except Exception as exc:
            if is_model_context_overflow(exc) or classify_model_failure(exc)[0] != RunModelFailureReason.UPSTREAM:
                raise
            raise SummaryModelError("摘要模型调用失败") from exc
        await _account_model_response(
            response,
            sessions,
            run_id,
            lease_token,
            run.max_total_tokens,
            run.max_estimated_cost,
            run.cost_input_price,
            run.cost_output_price,
        )
        _check_model_output(response, model_usage)
        summary = str(response.text).strip()
        if not summary:
            raise SummaryModelError("对话摘要为空")
        return summary

    started = None
    try:
        async with open_async_checkpointer(checkpoint_path, settings.checkpoint) as checkpointer:

            pause_instructions = (run.human_pause or {}).get("instructions", [])
            pause_middleware = [HumanPauseMiddleware(sessions, run_id, lease_token)] if run.session_id and run.workspace_step is None else []

            def build_runtime() -> DeepAgentsRuntimeAdapter:
                """使用当前检查点、授权中间件和摘要回调构建运行时。"""
                return DeepAgentsRuntimeAdapter(
                    runtime_config,
                    model=model,
                    tools=tools,
                    interrupt_on={
                        name: {
                            "allowed_decisions": ["approve", "reject"],
                            "when": lambda request: (
                                request.tool_call["id"] in original_calls
                                or request.tool_call["name"] not in denied_names
                                and request.tool_call["name"] not in session_allowed_names
                                and not prepared.activated_skills.intersection(
                                    prepared.middleware.skill_approval_sources.get(request.tool_call["name"], ()),
                                )
                            ),
                        }
                        if enabled
                        else False
                        for name, enabled in interrupt_on.items()
                    },
                    checkpointer=checkpointer,
                    middleware=[
                        *pause_middleware,
                        AuthorizedToolsMiddleware(
                            prepared.middleware,
                            model_usage=model_usage,
                            session_allowed_names=session_allowed_names,
                            activated_skills=prepared.activated_skills,
                            tool_metrics_endpoint=settings.tool_metrics_endpoint,
                        ),
                    ],
                    summarizer=summarize_history,
                    budget_observer=observe_context_budget,
                    skill_files=skill_files,
                    pause_instructions=pause_instructions,
                )

            runtime = build_runtime()
            invocation = await _reconcile_checkpoint(sessions, prepared, runtime, resume=resume)
            if invocation is None:
                return await _finish_interrupted(sessions, run_id, lease_token, "checkpoint_mismatch")
            started = time.perf_counter()
            return await _run_loop(
                sessions,
                prepared,
                build_runtime,
                runtime,
                invocation,
                started=started,
                resume=resume,
                timeout_seconds=timeout_seconds,
                lease_seconds=lease_seconds,
                poll_seconds=poll_seconds,
                resolve_tools=resolve_tools,
            )
    except (Exception, asyncio.CancelledError) as error:
        return await _finalize_run_exception(sessions, run_id, lease_token, catalog_model, started, model_usage, error)


# 按原先捕获顺序排列，细分的超时类型先于通用 TimeoutError。
RUN_EXECUTION_FAILURES: dict[type[Exception], str] = {
    ModelCallBudgetExceeded: "model_call_budget_exceeded",
    ModelOutputLimitExceeded: RunModelFailureReason.OUTPUT_LIMIT,
    GraphRecursionError: RunRuntimeFailureReason.GRAPH_STEP_LIMIT,
    SummaryModelError: RunModelFailureReason.SUMMARY,
    TokenBudgetExceeded: "token_budget_exceeded",
    TokenUsageUnavailableError: "token_usage_unavailable",
    CostBudgetExceeded: "cost_budget_exceeded",
    CostUsageUnavailableError: "cost_usage_unavailable",
    ToolCallBudgetExceeded: "tool_call_budget_exceeded",
    ToolCapacityError: RunRuntimeFailureReason.TOOL_CAPACITY,
    ToolResultUnknownError: RunRuntimeFailureReason.TOOL_RESULT_UNKNOWN,
    LeaseMonitorError: "lease_monitor_error",
    ModelProviderTimeout: RunTimeoutReason.PROVIDER,
    OpenAITimeoutError: RunTimeoutReason.PROVIDER,
    AnthropicTimeoutError: RunTimeoutReason.PROVIDER,
    HttpTimeoutError: RunTimeoutReason.PROVIDER,
    ModelExecutionTimeout: RunTimeoutReason.MODEL,
    TimeoutError: RunTimeoutReason.EXECUTION,
}


async def _finalize_run_exception(
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    lease_token: str,
    catalog_model: ModelCatalog | None,
    started: float | None,
    model_usage: Sequence[AIMessage],
    error: Exception | asyncio.CancelledError,
) -> AgentRun:
    """保留取消和租约失效语义，并使用统一表将执行异常转成脱敏终态。"""
    if isinstance(error, asyncio.CancelledError):
        async with sessions() as db:
            run = await db.get(AgentRun, run_id)
            cancel_requested = run is not None and run.state == RunState.CANCEL_REQUESTED
        if cancel_requested:
            return await _finish_interrupted(sessions, run_id, lease_token, "runtime_error", catalog_model=catalog_model, started=started)
        if run is not None and (run.state != RunState.RUNNING or run.lease_token != lease_token):
            return run
        raise error
    if isinstance(error, RunConflictError):
        async with sessions.begin() as db:
            run = await db.get(AgentRun, run_id)
            if run is not None and run.state == RunState.CANCEL_REQUESTED and run.lease_token == lease_token:
                result = await acknowledge_cancel(db, run_id, lease_token)
                _record_runtime_call(db, run, catalog_model, started, failure="cancelled")
                return result
            return run

    failure = next((code for exception_type, code in RUN_EXECUTION_FAILURES.items() if isinstance(error, exception_type)), None)
    upstream_status = None
    if failure is None:
        failure, upstream_status = classify_model_failure(error)
    return await _finish_interrupted(
        sessions,
        run_id,
        lease_token,
        failure,
        catalog_model=catalog_model,
        started=started,
        model_usage=model_usage if isinstance(error, ModelOutputLimitExceeded) else None,
        upstream_status_code=upstream_status,
    )
