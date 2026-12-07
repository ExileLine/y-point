# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 21:58:51
# @Author  : yangyuexiong
# @File    : run_manager.py

"""运行任务的持久化状态、租约和事件游标管理。"""

from datetime import datetime, timedelta
from dataclasses import dataclass
from decimal import Decimal
from types import EllipsisType
import re
from uuid import uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import current_request_id

from app.core.enums import (
    AuditResourceType,
    HumanPauseStatus,
    ApprovalDecision,
    ApprovalState,
    SessionApprovalScope,
    ArtifactOrigin,
    ArtifactState,
    MessageRole,
    ModelThinkingMode,
    KnowledgeAnswerMode,
    RunEventType,
    RunCallFailure,
    RunCancellationReason,
    RunCallKind,
    SkillActivityPhase,
    RunModelFailureReason,
    RunRuntimeFailureReason,
    RunState,
    RunTimeoutReason,
    ToolInvocationState,
)
from app.core.config import BaseConfig, get_config
from app.core.session_settings import SessionPreflightSettings
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.sessions.agent_session import AgentSession
from app.models.artifacts.artifact import Artifact
from app.models.runs.run_approval import RunApproval
from app.models.runs.run_event_cursor import RunEventCursor
from app.models.tools.tool import ToolInvocation
from app.models.base import shanghai_now
from app.services.ag_ui.ag_ui_projection import load_projection
from app.services.identity.identity import audit
from app.services.runs.run_errors import RunConflictError as RunConflictError, TokenBudgetExceeded as TokenBudgetExceeded
from app.services.runs.run_event_cursor import reserve_event_sequences, reserve_stream_sequences, set_stream_lease
from app.services.runs.run_policies import DEFAULT_RUN_POLICIES, ModelCallSettlement, RunPolicies, run_dependencies_completed
from app.services.sessions.session_approval import prepare_session_grant, save_session_grant


class RunNotFoundError(Exception):
    """表示运行不存在或不属于当前用户。"""


class ModelCallBudgetExceeded(Exception):
    """表示本次运行已用完允许的模型调用次数。"""


class CostBudgetExceeded(Exception):
    """表示本次运行的估算成本已达到上限。"""


class ToolCallBudgetExceeded(Exception):
    """表示本次运行已用完允许的工具调用次数。"""


TERMINAL_STATES = frozenset({RunState.COMPLETED, RunState.FAILED, RunState.CANCELLED, RunState.TIMED_OUT})
ALLOWED_TRANSITIONS = {
    RunState.QUEUED: frozenset({RunState.RUNNING, RunState.CANCELLED, RunState.TIMED_OUT, RunState.FAILED}),
    RunState.RUNNING: frozenset({
        RunState.WAITING_FOR_APPROVAL,
        RunState.COMPLETED,
        RunState.FAILED,
        RunState.CANCEL_REQUESTED,
        RunState.CANCELLED,
        RunState.TIMED_OUT,
    }),
    RunState.WAITING_FOR_APPROVAL: frozenset({RunState.RUNNING, RunState.CANCELLED, RunState.TIMED_OUT, RunState.FAILED}),
    RunState.CANCEL_REQUESTED: frozenset({RunState.CANCELLED, RunState.FAILED, RunState.TIMED_OUT}),
}


@dataclass(frozen=True, kw_only=True)
class RunDefaults:
    """固定一次提交所需的运行默认值和部署限制。"""

    model_timeout_seconds: int | None
    tool_timeout_seconds: int
    max_model_timeout_seconds: int
    max_tool_timeout_seconds: int
    max_output_tokens: int | None
    execution_timeout_seconds: int
    max_model_calls: int
    max_tool_calls: int
    preflight: SessionPreflightSettings | None = None

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "RunDefaults":
        """从提交入口的部署配置读取创建运行所需的字段。"""
        source = config if config is not None else get_config()
        return cls(
            model_timeout_seconds=source.AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS,
            tool_timeout_seconds=source.AGENT_DEFAULT_TOOL_TIMEOUT_SECONDS,
            max_model_timeout_seconds=source.AGENT_MAX_MODEL_TIMEOUT_SECONDS,
            max_tool_timeout_seconds=source.AGENT_MAX_TOOL_TIMEOUT_SECONDS,
            max_output_tokens=source.AGENT_DEFAULT_MAX_OUTPUT_TOKENS,
            execution_timeout_seconds=source.AGENT_DEFAULT_RUN_TIMEOUT_SECONDS,
            max_model_calls=source.AGENT_DEFAULT_MAX_MODEL_CALLS,
            max_tool_calls=source.AGENT_DEFAULT_MAX_TOOL_CALLS,
            preflight=SessionPreflightSettings.capture(source),
        )


async def create_run(
    db: AsyncSession,
    owner_id: int,
    *,
    agent_id: int | None = None,
    model_id: int | None = None,
    session_id: str | None = None,
    agent_config_version: int | None = None,
    agent_system_prompt: str | None = None,
    prompt_version: int | None = None,
    agent_temperature: Decimal | None = None,
    agent_max_output_tokens: int | None | EllipsisType = ...,
    agent_thinking_mode: str = ModelThinkingMode.AUTO,
    agent_knowledge_mode: str = KnowledgeAnswerMode.AUTO,
    thread_id: str | None = None,
    request_key: str | None = None,
    input_text: str | None = None,
    model_timeout_seconds: int | None | EllipsisType = ...,
    tool_timeout_seconds: int | None = None,
    max_queue_wait_seconds: int | None = None,
    enable_text_artifact_tool: bool = False,
    publish_answer_artifact: bool = False,
    max_model_calls: int | None = None,
    max_total_tokens: int | None = None,
    max_tool_calls: int | None = None,
    require_mcp_approval: bool = False,
    max_estimated_cost: Decimal | None = None,
    cost_pricing: tuple[Decimal, Decimal, str] | None = None,
    defaults: RunDefaults | None = None,
) -> AgentRun:
    """创建运行及配置快照；省略超时和输出额度采用默认值，显式空值跟随供应商。"""
    if owner_id <= 0 or request_key is not None and (not request_key or len(request_key) > 128):
        raise ValueError("无效的运行所有者或提交键")
    if thread_id is not None and (not thread_id or len(thread_id) > 36):
        raise ValueError("无效的检查点线程 ID")
    if session_id is not None and (
        agent_id is None
        or thread_id is None
        or agent_config_version is None
        or agent_system_prompt is None
        or agent_temperature is None
        or agent_max_output_tokens is ...
    ):
        raise ValueError("会话运行缺少智能体配置快照")
    if input_text is not None and (not input_text.strip() or len(input_text) > 32768):
        raise ValueError("用户输入为空或超过长度限制")
    agent_thinking_mode = ModelThinkingMode(agent_thinking_mode)
    agent_knowledge_mode = KnowledgeAnswerMode(agent_knowledge_mode)
    defaults = defaults if defaults is not None else RunDefaults.capture()
    requested_runtime_limits = {
        "max_model_calls": max_model_calls,
        "max_tool_calls": max_tool_calls,
    }
    if model_timeout_seconds is not ...:
        requested_runtime_limits["model_timeout_seconds"] = model_timeout_seconds
    if model_timeout_seconds is ...:
        model_timeout_seconds = defaults.model_timeout_seconds
    tool_timeout_seconds = defaults.tool_timeout_seconds if tool_timeout_seconds is None else tool_timeout_seconds
    if model_timeout_seconds is not None and not 1 <= model_timeout_seconds <= defaults.max_model_timeout_seconds:
        raise ValueError(f"模型生成超时秒数必须在 1 到 {defaults.max_model_timeout_seconds} 之间")
    if not 1 <= tool_timeout_seconds <= defaults.max_tool_timeout_seconds:
        raise ValueError(f"单次工具执行超时秒数必须在 1 到 {defaults.max_tool_timeout_seconds} 之间")
    if agent_max_output_tokens is ...:
        agent_max_output_tokens = defaults.max_output_tokens
    if max_queue_wait_seconds is not None and not 1 <= max_queue_wait_seconds <= 86400:
        raise ValueError("排队等待秒数必须在 1 到 86400 之间")
    if type(enable_text_artifact_tool) is not bool:
        raise ValueError("文本文件工具开关必须是布尔值")
    if type(publish_answer_artifact) is not bool:
        raise ValueError("回答产物开关必须是布尔值")
    if max_model_calls is not None and not 1 <= max_model_calls <= 100:
        raise ValueError("模型调用次数上限必须在 1 到 100 之间")
    if max_total_tokens is not None and not 1 <= max_total_tokens <= 10_000_000:
        raise ValueError("总 Token 上限必须在 1 到 10000000 之间")
    if max_estimated_cost is not None and (
        not isinstance(max_estimated_cost, Decimal)
        or not max_estimated_cost.is_finite()
        or not Decimal("0.000001") <= max_estimated_cost <= Decimal("999999999999.999999")
        or max_estimated_cost.as_tuple().exponent < -6
    ):
        raise ValueError("估算成本上限必须是正数且最多保留 6 位小数")
    if max_tool_calls is not None and not 1 <= max_tool_calls <= 100:
        raise ValueError("工具调用次数上限必须在 1 到 100 之间")
    if request_key is not None:
        existing = await db.scalar(select(AgentRun).where(AgentRun.owner_id == owner_id, AgentRun.request_key == request_key))
        if existing is not None:
            if existing.requested_runtime_limits is not None:
                same_limits = existing.requested_runtime_limits == requested_runtime_limits
            else:
                same_limits = (
                    existing.max_model_calls == max_model_calls
                    and existing.max_tool_calls == max_tool_calls
                    and ("model_timeout_seconds" not in requested_runtime_limits or existing.model_timeout_seconds == model_timeout_seconds)
                )
            if (
                existing.agent_id != agent_id
                or existing.model_id != model_id
                or existing.session_id != session_id
                or existing.agent_config_version != agent_config_version
                or existing.agent_system_prompt != agent_system_prompt
                or existing.agent_temperature != agent_temperature
                or existing.agent_max_output_tokens != agent_max_output_tokens
                or existing.agent_thinking_mode != agent_thinking_mode
                or existing.agent_knowledge_mode != agent_knowledge_mode
                or not same_limits
                or existing.tool_timeout_seconds != tool_timeout_seconds
                or existing.max_queue_wait_seconds != max_queue_wait_seconds
                or existing.enable_text_artifact_tool != enable_text_artifact_tool
                or existing.publish_answer_artifact != publish_answer_artifact
                or existing.max_total_tokens != max_total_tokens
                or existing.max_estimated_cost != max_estimated_cost
                or existing.require_mcp_approval != require_mcp_approval
                or thread_id is not None
                and existing.thread_id != thread_id
            ):
                raise RunConflictError("同一提交键的运行配置不一致")
            if input_text is not None:
                saved_input = await db.scalar(
                    select(AgentRunMessage.content).where(AgentRunMessage.run_id == existing.id, AgentRunMessage.role == MessageRole.USER),
                )
                if saved_input != input_text:
                    raise RunConflictError("同一提交键的用户输入不一致")
            return existing
    if max_estimated_cost is not None and (
        cost_pricing is None
        or len(cost_pricing) != 3
        or any(not isinstance(price, Decimal) or not price.is_finite() or price < 0 for price in cost_pricing[:2])
        or not isinstance(cost_pricing[2], str)
        or len(cost_pricing[2]) != 3
    ):
        raise ValueError("启用成本预算前必须配置模型输入、输出价格和币种")
    if thread_id is not None:
        session = await db.scalar(select(AgentSession).where(AgentSession.thread_id == thread_id))
        historical_session = await db.scalar(select(AgentRun.session_id).where(AgentRun.thread_id == thread_id, AgentRun.session_id.is_not(None)).limit(1))
        if session_id is None and (session is not None or historical_session is not None):
            raise RunConflictError("会话线程只能通过会话接口提交")
        if session_id is not None and (
            session is None
            or session.id != session_id
            or session.owner_id != owner_id
            or session.agent_id != agent_id
            or session.is_deleted != 0
            or session.archived
        ):
            raise RunConflictError("会话不可用")
        thread_owner = await db.scalar(select(AgentRun.owner_id).where(AgentRun.thread_id == thread_id).limit(1))
        if (thread_owner is not None and thread_owner != owner_id) or (thread_owner is None and session_id is None):
            raise RunConflictError("检查点线程不属于当前用户")
        if session_id is not None:
            other_run = await db.scalar(
                select(AgentRun.id).where(AgentRun.thread_id == thread_id, or_(AgentRun.session_id.is_(None), AgentRun.session_id != session_id)).limit(1),
            )
            if other_run is not None:
                raise RunConflictError("检查点线程不属于当前会话")
        active_run = await db.scalar(select(AgentRun.id).where(AgentRun.thread_id == thread_id, AgentRun.state.not_in(TERMINAL_STATES)).limit(1))
        if active_run is not None:
            raise RunConflictError("同一检查点线程已有未结束的运行")
    now = shanghai_now(naive=True)
    run = AgentRun(
        id=str(uuid4()),
        owner_id=owner_id,
        agent_id=agent_id,
        model_id=model_id,
        thread_id=thread_id or str(uuid4()),
        session_id=session_id,
        agent_config_version=agent_config_version,
        agent_system_prompt=agent_system_prompt,
        prompt_version=prompt_version,
        agent_temperature=agent_temperature,
        agent_max_output_tokens=agent_max_output_tokens,
        agent_thinking_mode=agent_thinking_mode,
        agent_knowledge_mode=agent_knowledge_mode,
        request_key=request_key,
        request_id=current_request_id.get(),
        model_timeout_seconds=model_timeout_seconds,
        tool_timeout_seconds=tool_timeout_seconds,
        max_queue_wait_seconds=max_queue_wait_seconds,
        queue_expires_at=now + timedelta(seconds=max_queue_wait_seconds) if max_queue_wait_seconds is not None else None,
        execution_timeout_seconds=defaults.execution_timeout_seconds,
        requested_runtime_limits=requested_runtime_limits if request_key is not None else None,
        enable_text_artifact_tool=enable_text_artifact_tool,
        publish_answer_artifact=publish_answer_artifact,
        create_time=now,
        state=RunState.QUEUED,
        version=0,
        max_model_calls=defaults.max_model_calls if max_model_calls is None else max_model_calls,
        model_call_count=0,
        max_total_tokens=max_total_tokens,
        reported_total_tokens=0,
        max_estimated_cost=max_estimated_cost,
        estimated_cost=Decimal("0"),
        cost_input_price=cost_pricing[0] if max_estimated_cost is not None else None,
        cost_output_price=cost_pricing[1] if max_estimated_cost is not None else None,
        cost_currency=cost_pricing[2] if max_estimated_cost is not None else None,
        max_tool_calls=defaults.max_tool_calls if max_tool_calls is None else max_tool_calls,
        require_mcp_approval=require_mcp_approval,
        tool_call_count=0,
    )
    run.active_thread_id = run.thread_id
    db.add(run)
    db.add(RunEventCursor(run_id=run.id, sequence=1))
    db.add(AgentRunEvent(run_id=run.id, sequence=1, protocol_version=1, event_type=RunEventType.STATE, state=RunState.QUEUED))
    if input_text is not None:
        db.add(AgentRunMessage(run_id=run.id, owner_id=owner_id, role=MessageRole.USER, content=input_text))
    await db.flush()
    await db.refresh(run, ["event_seq"])
    return run


async def reserve_model_call(
    db: AsyncSession,
    run_id: str,
    lease_token: str,
    *,
    estimated_input: int | None = None,
    policies: RunPolicies = DEFAULT_RUN_POLICIES,
) -> list[ModelCallSettlement]:
    """在请求模型前按有效租约原子计数，并阻止超过运行上限的调用。"""
    now = shanghai_now(naive=True)
    statement = (
        update(AgentRun)
        .where(
            AgentRun.id == run_id,
            AgentRun.state == RunState.RUNNING,
            AgentRun.lease_token == lease_token,
            AgentRun.lease_expires_at > now,
            or_(AgentRun.max_model_calls.is_(None), AgentRun.model_call_count < AgentRun.max_model_calls),
            or_(AgentRun.max_total_tokens.is_(None), AgentRun.reported_total_tokens < AgentRun.max_total_tokens),
            or_(AgentRun.max_estimated_cost.is_(None), AgentRun.estimated_cost < AgentRun.max_estimated_cost),
        )
        .values(model_call_count=AgentRun.model_call_count + 1)
    )
    result = await db.execute(statement.execution_options(synchronize_session=False))
    if result.rowcount == 1:
        run = await db.get(AgentRun, run_id, populate_existing=True)
        settlements = []
        for guard in policies.model_call_guards:
            decision = await guard(db, run, estimated_input)
            if isinstance(decision, str):
                raise ModelCallBudgetExceeded(decision)
            if decision is not None:
                settlements.append(decision)
        return settlements
    run = await db.get(AgentRun, run_id)
    if (
        run is not None
        and run.state == RunState.RUNNING
        and run.lease_token == lease_token
        and run.lease_expires_at is not None
        and run.lease_expires_at > now
        and run.max_total_tokens is not None
        and run.reported_total_tokens >= run.max_total_tokens
    ):
        raise TokenBudgetExceeded("总 Token 用量已达上限")
    if (
        run is not None
        and run.state == RunState.RUNNING
        and run.lease_token == lease_token
        and run.lease_expires_at is not None
        and run.lease_expires_at > now
        and run.max_estimated_cost is not None
        and run.estimated_cost >= run.max_estimated_cost
    ):
        raise CostBudgetExceeded("估算成本已达上限")
    if (
        run is not None
        and run.state == RunState.RUNNING
        and run.lease_token == lease_token
        and run.lease_expires_at is not None
        and run.lease_expires_at > now
        and run.max_model_calls is not None
        and run.model_call_count >= run.max_model_calls
    ):
        raise ModelCallBudgetExceeded("模型调用次数已达上限")
    raise RunConflictError("执行器租约已失效")


async def record_model_tokens(db: AsyncSession, run_id: str, lease_token: str, tokens: int) -> bool:
    """按有效租约原子累计上游 Token，并返回本次响应是否超过预算。"""
    if type(tokens) is not int or tokens < 0:
        raise ValueError("无效的上游 Token 用量")
    now = shanghai_now(naive=True)
    statement = (
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.state == RunState.RUNNING, AgentRun.lease_token == lease_token, AgentRun.lease_expires_at > now)
        .values(reported_total_tokens=AgentRun.reported_total_tokens + tokens)
    )
    result = await db.execute(statement.execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise RunConflictError("执行器租约已失效")
    run = await db.get(AgentRun, run_id)
    await db.refresh(run)
    return run.max_total_tokens is not None and run.reported_total_tokens > run.max_total_tokens


async def record_model_cost(db: AsyncSession, run_id: str, lease_token: str, cost: Decimal) -> bool:
    """按有效租约累计单次模型估算成本，并返回响应是否超过上限。"""
    if not isinstance(cost, Decimal) or not cost.is_finite() or cost < 0:
        raise ValueError("无效的模型估算成本")
    now = shanghai_now(naive=True)
    statement = (
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.state == RunState.RUNNING, AgentRun.lease_token == lease_token, AgentRun.lease_expires_at > now)
        .values(estimated_cost=AgentRun.estimated_cost + cost)
    )
    result = await db.execute(statement.execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise RunConflictError("执行器租约已失效")
    run = await db.get(AgentRun, run_id)
    await db.refresh(run)
    return run.max_estimated_cost is not None and run.estimated_cost > run.max_estimated_cost


async def reserve_tool_call(db: AsyncSession, run_id: str, lease_token: str) -> None:
    """在执行已授权工具前按有效租约原子计数，并阻止超过运行上限的调用。"""
    now = shanghai_now(naive=True)
    statement = (
        update(AgentRun)
        .where(
            AgentRun.id == run_id,
            AgentRun.state == RunState.RUNNING,
            AgentRun.lease_token == lease_token,
            AgentRun.lease_expires_at > now,
            or_(AgentRun.max_tool_calls.is_(None), AgentRun.tool_call_count < AgentRun.max_tool_calls),
        )
        .values(tool_call_count=AgentRun.tool_call_count + 1)
    )
    result = await db.execute(statement.execution_options(synchronize_session=False))
    if result.rowcount == 1:
        return
    run = await db.get(AgentRun, run_id)
    if (
        run is not None
        and run.state == RunState.RUNNING
        and run.lease_token == lease_token
        and run.lease_expires_at is not None
        and run.lease_expires_at > now
        and run.max_tool_calls is not None
        and run.tool_call_count >= run.max_tool_calls
    ):
        raise ToolCallBudgetExceeded("工具调用次数已达上限")
    raise RunConflictError("执行器租约已失效")


async def get_owned_run(db: AsyncSession, run_id: str, owner_id: int) -> AgentRun:
    """只读取指定用户拥有的运行，避免跨用户访问。"""
    run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id, AgentRun.owner_id == owner_id))
    if run is None:
        raise RunNotFoundError("运行不存在")
    return run


async def replay_events(db: AsyncSession, run_id: str, owner_id: int, *, after: int = 0, limit: int = 100, through: int | None = None) -> list[AgentRunEvent]:
    """按单调序号读取当前用户的运行事件，供断线重连补发。"""
    if after < 0 or not 1 <= limit <= 200 or through is not None and through < 0:
        raise ValueError("无效的事件游标或数量")
    await get_owned_run(db, run_id, owner_id)
    statement = select(AgentRunEvent).where(AgentRunEvent.run_id == run_id, AgentRunEvent.sequence > after)
    if through is not None:
        statement = statement.where(AgentRunEvent.sequence <= through)
    return list((await db.scalars(statement.order_by(AgentRunEvent.sequence).limit(limit))).all())


async def get_owned_messages(db: AsyncSession, run_id: str, owner_id: int) -> list[AgentRunMessage]:
    """只向运行所有者返回用户输入和最终可见回答。"""
    await get_owned_run(db, run_id, owner_id)
    statement = select(AgentRunMessage).where(AgentRunMessage.run_id == run_id).order_by(AgentRunMessage.id)
    return list((await db.scalars(statement)).all())


async def change_run_state(
    db: AsyncSession,
    run: AgentRun,
    state: str,
    *,
    now: datetime,
    lease_token: str | None = None,
    lease_seconds: int | None = None,
    checkpoint_id: str | None = None,
    failure_code: str | None = None,
    require_lease: bool = False,
    require_expired_lease: bool = False,
    require_expired_mcp_owner: bool = False,
) -> AgentRun:
    """通过版本条件原子改变状态，并在同一事务追加一个脱敏事件。"""
    if state not in ALLOWED_TRANSITIONS.get(run.state, ()):
        raise RunConflictError("不允许的运行状态转换")
    if require_lease and (not lease_token or run.lease_token != lease_token or run.lease_expires_at is None or run.lease_expires_at <= now):
        raise RunConflictError("执行器租约已失效")
    if require_expired_lease and (run.state != RunState.RUNNING or run.lease_expires_at is None or run.lease_expires_at > now):
        raise RunConflictError("运行租约尚未过期")
    if lease_seconds is not None and lease_seconds <= 0:
        raise ValueError("租约时长必须大于零")
    values = {
        "state": state,
        "version": run.version + 1,
        "lease_token": lease_token if state == RunState.RUNNING else run.lease_token if state == RunState.CANCEL_REQUESTED else None,
        "lease_expires_at": (
            now + timedelta(seconds=lease_seconds)
            if state == RunState.RUNNING and lease_seconds
            else run.lease_expires_at
            if state == RunState.CANCEL_REQUESTED
            else None
        ),
        "heartbeat_at": now if state == RunState.RUNNING else run.heartbeat_at,
        "checkpoint_id": checkpoint_id if checkpoint_id is not None else run.checkpoint_id,
        "failure_code": failure_code,
        "active_thread_id": None if state in TERMINAL_STATES else run.active_thread_id,
    }
    if run.execution_timeout_seconds is not None:
        if state == RunState.RUNNING:
            remaining_ms = run.execution_remaining_ms if run.execution_remaining_ms is not None else run.execution_timeout_seconds * 1000
            values["execution_deadline_at"] = now + timedelta(milliseconds=remaining_ms)
            values["execution_remaining_ms"] = None
        elif state == RunState.WAITING_FOR_APPROVAL and run.execution_deadline_at is not None:
            values["execution_remaining_ms"] = max(0, int((run.execution_deadline_at - now).total_seconds() * 1000))
            values["execution_deadline_at"] = None
    statement = update(AgentRun).where(AgentRun.id == run.id, AgentRun.version == run.version, AgentRun.state == run.state)
    if require_lease:
        statement = statement.where(AgentRun.lease_token == lease_token, AgentRun.lease_expires_at > now)
    if require_expired_mcp_owner:
        statement = statement.where(AgentRun.mcp_owner_expires_at <= now)
    if require_expired_lease:
        statement = statement.where(AgentRun.lease_expires_at <= now)
    if run.state == RunState.QUEUED and state == RunState.RUNNING:
        statement = statement.where(or_(AgentRun.queue_expires_at.is_(None), AgentRun.queue_expires_at > now))
    if run.state == RunState.QUEUED and state == RunState.TIMED_OUT:
        statement = statement.where(AgentRun.queue_expires_at <= now)
    result = await db.execute(statement.values(**values).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise RunConflictError("运行状态已被其他执行器更新")
    if run.state == RunState.RUNNING or state == RunState.RUNNING:
        await set_stream_lease(
            db,
            run.id,
            lease_token if state == RunState.RUNNING else None,
            now + timedelta(seconds=lease_seconds) if state == RunState.RUNNING and lease_seconds else None,
        )
    sequence = await reserve_event_sequences(db, run.id)
    if state in TERMINAL_STATES:
        await db.execute(
            update(ToolInvocation)
            .where(ToolInvocation.run_id == run.id, ToolInvocation.state == ToolInvocationState.RUNNING)
            .values(state=ToolInvocationState.UNKNOWN, failure_code="run_terminated"),
        )
    db.add(
        AgentRunEvent(
            run_id=run.id,
            sequence=sequence,
            protocol_version=1,
            event_type=RunEventType.STATE,
            state=state,
            failure_code=failure_code,
        ),
    )
    await db.flush()
    await db.refresh(run)
    if state in TERMINAL_STATES:
        async def cancel(dependent: AgentRun, reason: str) -> None:
            """在当前事务内发布由终态监听器要求的依赖取消。"""
            await change_run_state(db, dependent, RunState.CANCELLED, now=now, failure_code=reason)

        for listener in DEFAULT_RUN_POLICIES.terminal_listeners:
            await listener(db, run, cancel)
    return run


async def claim_run(db: AsyncSession, run_id: str, *, lease_seconds: int = 30, policies: RunPolicies = DEFAULT_RUN_POLICIES) -> AgentRun:
    """原子领取排队任务；领取者持有返回的租约令牌。"""
    run = await db.get(AgentRun, run_id)
    if run is None:
        raise RunNotFoundError("运行不存在")
    if run.workspace_predecessor_id and not await db.scalar(
        select(AgentRun.id).where(AgentRun.id == run.id, run_dependencies_completed()),
    ):
        raise RunConflictError("前置任务尚未完成")
    await _reserve_run_slot(db, run, policies)
    return await change_run_state(db, run, RunState.RUNNING, now=shanghai_now(naive=True), lease_token=str(uuid4()), lease_seconds=lease_seconds)


async def _reserve_run_slot(db: AsyncSession, run: AgentRun, policies: RunPolicies) -> None:
    """依次运行已注册的调度名额规则，并统一报告可重试冲突。"""
    for reserve in policies.slot_reservations:
        failure = await reserve(db, run)
        if failure is not None:
            raise RunConflictError(failure)


async def expire_queued_runs(db: AsyncSession, *, limit: int = 100) -> int:
    """批量结束已超过排队期限的运行；领取与到期由状态条件互斥。"""
    if not 1 <= limit <= 1000:
        raise ValueError("无效的排队回收数量")
    now = shanghai_now(naive=True)
    statement = (
        select(AgentRun)
        .where(AgentRun.state == RunState.QUEUED, AgentRun.queue_expires_at <= now)
        .order_by(AgentRun.queue_expires_at, AgentRun.id)
        .limit(limit)
    )
    count = 0
    for run in (await db.scalars(statement)).all():
        try:
            await change_run_state(db, run, RunState.TIMED_OUT, now=now, failure_code="queue_timeout")
        except RunConflictError:
            continue
        count += 1
    return count


async def heartbeat_run(db: AsyncSession, run_id: str, lease_token: str, *, lease_seconds: int = 30) -> AgentRun:
    """仅允许当前执行器延长尚未过期的运行租约。"""
    if lease_seconds <= 0:
        raise ValueError("租约时长必须大于零")
    now = shanghai_now(naive=True)
    expires_at = now + timedelta(seconds=lease_seconds)
    statement = (
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.state == RunState.RUNNING, AgentRun.lease_token == lease_token, AgentRun.lease_expires_at > now)
        .values(version=AgentRun.version + 1, heartbeat_at=now, lease_expires_at=expires_at)
    )
    result = await db.execute(statement.execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise RunConflictError("执行器租约已失效")
    await set_stream_lease(db, run_id, lease_token, expires_at)
    run = await db.get(AgentRun, run_id)
    await db.refresh(run)
    return run


async def append_text_delta(db: AsyncSession, run_id: str, lease_token: str, content: str) -> AgentRunEvent:
    """仅由有效执行器持久化可公开文本片段和单调游标。"""
    if not content or len(content) > 2048:
        raise ValueError("文本片段为空或超过长度限制")
    return await append_running_event(db, run_id, lease_token, RunEventType.TEXT_DELTA, content=content)


async def append_reasoning_delta(db: AsyncSession, run_id: str, lease_token: str, content: str) -> AgentRunEvent:
    """使用相同租约和游标保存上游公开思考文本，供授权浏览器重连回放。"""
    if not content or len(content) > 2048:
        raise ValueError("思考片段为空或超过长度限制")
    return await append_running_event(db, run_id, lease_token, RunEventType.REASONING_DELTA, content=content)


async def append_model_deltas(db: AsyncSession, run_id: str, lease_token: str, fragments: list[tuple[RunEventType, str]]) -> None:
    """一次核对租约并推进一批正文和思考事件的连续游标。"""
    if not fragments:
        return
    size = len(fragments)
    last_sequence = await reserve_stream_sequences(db, run_id, lease_token, size)
    if last_sequence is None:
        raise RunConflictError("执行器租约已失效")
    db.add_all(
        AgentRunEvent(
            run_id=run_id,
            sequence=last_sequence - size + offset,
            protocol_version=1,
            event_type=kind,
            state=RunState.RUNNING,
            content=content,
        )
        for offset, (kind, content) in enumerate(fragments, start=1)
    )
    await db.flush()


async def append_tool_event(
    db: AsyncSession,
    run_id: str,
    lease_token: str,
    event_type: str,
    tool_call_id: str,
    tool_name: str,
    *,
    failure_code: RunCallFailure | None = None,
    skill_phase: SkillActivityPhase | None = None,
    call_kind: RunCallKind | None = None,
    display_name: str | None = None,
    attachment_range: dict | None = None,
) -> AgentRunEvent:
    """持久化授权工具名称、关联 ID 和受控失败原因码，不保存参数、结果或异常原文。"""
    if event_type not in {RunEventType.TOOL_STARTED, RunEventType.TOOL_COMPLETED, RunEventType.TOOL_FAILED}:
        raise ValueError("不允许的工具事件类型")
    if len(tool_call_id) != 36 or not tool_name or len(tool_name) > 128:
        raise ValueError("无效的工具调用关联 ID 或工具名称")
    if failure_code is not None and (event_type != RunEventType.TOOL_FAILED or failure_code not in set(RunCallFailure)):
        raise ValueError("不允许的工具失败原因")
    if skill_phase is not None and skill_phase not in set(SkillActivityPhase):
        raise ValueError("无效的技能公开阶段")
    if call_kind is not None and call_kind not in set(RunCallKind) or display_name is not None and not 1 <= len(display_name) <= 512:
        raise ValueError("无效的工具公开类型或名称")
    return await append_running_event(
        db,
        run_id,
        lease_token,
        event_type,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        failure_code=failure_code,
        details={
            "version": 1,
            "skill_phase": skill_phase,
            "call_kind": call_kind,
            "display_name": display_name,
            **({"attachment_range": attachment_range} if attachment_range is not None else {}),
        }
        if skill_phase or call_kind or display_name
        else None,
    )


async def append_model_boundary(db: AsyncSession, run_id: str, lease_token: str, segment_id: str, *, finished: bool = False) -> AgentRunEvent:
    """持久化模型消息边界，使公开思考与正文按真实模型调用分段。"""
    return await append_running_event(
        db,
        run_id,
        lease_token,
        RunEventType.MODEL_FINISHED if finished else RunEventType.MODEL_STARTED,
        details={
            "version": 1,
            "segment_id": segment_id,
        },
    )


async def append_model_attempt(
    db: AsyncSession,
    run_id: str,
    lease_token: str,
    event_type: RunEventType,
    attempt_sequence: int | None = None,
    *,
    trace: dict[str, int | str | None] | None = None,
) -> int:
    """记录模型尝试进度，响应和结束引用同一尝试的起始序号。"""
    details = {
        "attempt_sequence": attempt_sequence,
    }
    if trace is not None:
        details["trace"] = trace
    event = await append_running_event(
        db,
        run_id,
        lease_token,
        event_type,
        details=details,
        allow_cancel_requested=event_type == RunEventType.MODEL_ATTEMPT_FINISHED,
    )
    return event.sequence


async def append_running_event(
    db: AsyncSession,
    run_id: str,
    lease_token: str,
    event_type: str,
    *,
    content: str | None = None,
    tool_call_id: str | None = None,
    tool_name: str | None = None,
    failure_code: str | None = None,
    details: dict | None = None,
    allow_cancel_requested: bool = False,
) -> AgentRunEvent:
    """原子推进有效运行的事件序号并在同一事务写入公开事件。"""
    now = shanghai_now(naive=True)
    states = (RunState.RUNNING, RunState.CANCEL_REQUESTED) if allow_cancel_requested else (RunState.RUNNING,)
    statement = (
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.state.in_(states), AgentRun.lease_token == lease_token, AgentRun.lease_expires_at > now)
        .values(version=AgentRun.version + 1)
    )
    result = await db.execute(statement.execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise RunConflictError("执行器租约已失效")
    sequence = await reserve_event_sequences(db, run_id)
    run = await db.get(AgentRun, run_id)
    await db.refresh(run)
    if event_type in {RunEventType.MODEL_FINISHED, RunEventType.TOOL_STARTED, RunEventType.TOOL_COMPLETED, RunEventType.TOOL_FAILED}:
        details = {
            **(details or {}),
            "metrics": {
                "reportedTotalTokens": run.reported_total_tokens,
                "modelCalls": run.model_call_count,
                "toolCalls": run.tool_call_count,
            },
        }
    event = AgentRunEvent(
        run_id=run_id,
        sequence=sequence,
        protocol_version=1,
        event_type=event_type,
        state=RunState.RUNNING,
        content=content,
        details=details,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        failure_code=failure_code,
    )
    db.add(event)
    await db.flush()
    return event


async def _append_delivery(db: AsyncSession, run: AgentRun, final_text: str | None) -> None:
    """在最终消息与模型产物就绪后写入交付屏障，协议仅在此处成功结束。"""
    projection, _ = await load_projection(db, run)
    final_message = await db.scalar(select(AgentRunMessage).where(AgentRunMessage.run_id == run.id, AgentRunMessage.role == MessageRole.ASSISTANT))
    if final_message is not None:
        final_message.ag_ui_message_id = projection.last_text_id if final_text == projection.last_text else projection.identity("final-answer")
    run.version += 1
    sequence = await reserve_event_sequences(db, run.id)
    db.add(
        AgentRunEvent(
            run_id=run.id,
            sequence=sequence,
            protocol_version=1,
            event_type=RunEventType.DELIVERY_COMPLETED,
            state=RunState.COMPLETED,
            details={
                "version": 1,
                "final_text": final_text,
            },
        ),
    )
    await db.flush()
    await db.refresh(run, ["event_seq"])


async def complete_run(
    db: AsyncSession,
    run_id: str,
    lease_token: str,
    *,
    checkpoint_id: str | None = None,
    final_text: str | None = None,
    artifact_retention_days: int | None = None,
) -> AgentRun:
    """由持有租约的执行器在同一事务保存最终回答和完成状态。"""
    if final_text is not None and (not final_text.strip() or len(final_text) > 262144):
        raise ValueError("最终回答为空或超过长度限制")
    run = await db.get(AgentRun, run_id)
    if run is None:
        raise RunNotFoundError("运行不存在")
    if final_text is not None:
        resolved = (await db.scalars(select(RunApproval).where(RunApproval.run_id == run_id, RunApproval.state == ApprovalState.RESOLVED))).all()
        rejected = [
            action["name"] for approval in resolved for action, decision in zip(approval.actions, approval.decisions or [], strict=True) if decision == "reject"
        ]
        if rejected:
            events = (await db.scalars(select(AgentRunEvent).where(AgentRunEvent.run_id == run_id))).all()
            done = sum(event.event_type == RunEventType.TOOL_COMPLETED for event in events)
            unknown = sum(event.failure_code == RunCallFailure.RESULT_UNKNOWN for event in events)
            note = f"\n\n本轮执行记录：{done} 次工具调用已完成；{len(rejected)} 项操作已拒绝且未执行；{unknown} 项外部操作结果未知。"
            note += "拒绝不会回滚此前已发生的操作；若需执行已拒绝操作，请明确发起新任务。"
            final_text = final_text[: 262144 - len(note)] + note
    completed = await change_run_state(
        db,
        run,
        RunState.COMPLETED,
        now=shanghai_now(naive=True),
        lease_token=lease_token,
        checkpoint_id=checkpoint_id,
        require_lease=True,
    )
    if final_text is not None:
        db.add(AgentRunMessage(run_id=run_id, owner_id=run.owner_id, role=MessageRole.ASSISTANT, content=final_text))
        await db.flush()
    pending = (
        await db.scalars(
            select(Artifact)
            .where(Artifact.run_id == run_id, Artifact.source == ArtifactOrigin.GENERATED, Artifact.state == ArtifactState.PENDING)
            .order_by(Artifact.create_time, Artifact.id),
        )
    ).all()
    if pending:
        retention_days = artifact_retention_days if artifact_retention_days is not None else get_config().ARTIFACT_RETENTION_DAYS
        if retention_days < 1:
            raise ValueError("文件保留天数必须大于零")
        expires_at = shanghai_now(naive=True) + timedelta(days=retention_days)
        last_sequence = await reserve_event_sequences(db, run_id, len(pending))
        for sequence, artifact in enumerate(pending, start=last_sequence - len(pending) + 1):
            artifact.state = ArtifactState.READY
            artifact.expires_at = expires_at
            db.add(
                AgentRunEvent(
                    run_id=run_id,
                    sequence=sequence,
                    protocol_version=1,
                    event_type=RunEventType.ARTIFACT_PUBLISHED,
                    state=RunState.COMPLETED,
                    artifact_id=artifact.id,
                ),
            )
        await db.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id)
            .values(version=completed.version + len(pending))
            .execution_options(synchronize_session=False),
        )
        await db.flush()
        await db.refresh(completed)
    await _append_delivery(db, completed, final_text)
    return completed


async def complete_expired_run(db: AsyncSession, run_id: str, *, checkpoint_id: str, final_text: str) -> AgentRun:
    """仅凭已结束且归属明确的检查点，原子补写过期运行的最终回答。"""
    if not checkpoint_id or not final_text.strip() or len(final_text) > 262144:
        raise ValueError("无效的补偿检查点或最终回答")
    run = await db.get(AgentRun, run_id)
    if run is None:
        raise RunNotFoundError("运行不存在")
    completed = await change_run_state(db, run, RunState.COMPLETED, now=shanghai_now(naive=True), checkpoint_id=checkpoint_id, require_expired_lease=True)
    db.add(AgentRunMessage(run_id=run_id, owner_id=run.owner_id, role=MessageRole.ASSISTANT, content=final_text))
    await db.flush()
    await _append_delivery(db, completed, final_text)
    return completed


async def fail_lost_mcp_session(db: AsyncSession, run_id: str, *, expired_only: bool = False) -> None:
    """会话丢失不把 Run 重新排队；已执行写操作仍保留未知结果审计。"""
    run = await db.get(AgentRun, run_id)
    if run is not None and run.state in {RunState.RUNNING, RunState.WAITING_FOR_APPROVAL}:
        await change_run_state(
            db,
            run,
            RunState.FAILED,
            now=shanghai_now(naive=True),
            failure_code=RunRuntimeFailureReason.MCP_SESSION_LOST,
            require_expired_mcp_owner=expired_only,
        )
        await db.execute(
            update(RunApproval).where(RunApproval.run_id == run_id, RunApproval.state == ApprovalState.PENDING).values(state=ApprovalState.CANCELLED)
        )


async def fail_run(db: AsyncSession, run_id: str, lease_token: str, failure_code: str, *, checkpoint_id: str | None = None) -> AgentRun:
    """由持有租约的执行器记录分类故障，不保存原始异常信息。"""
    if failure_code not in {
        *RunModelFailureReason,
        "checkpoint_error",
        "checkpoint_mismatch",
        "runtime_error",
        "attachment_unavailable",
        "context_window_exceeded",
        "artifact_required",
        *RunRuntimeFailureReason,
        "lease_monitor_error",
        "agent_access_revoked",
        "model_call_budget_exceeded",
        "tool_call_budget_exceeded",
        "token_budget_exceeded",
        "token_usage_unavailable",
        "cost_budget_exceeded",
        "cost_usage_unavailable",
    }:
        raise ValueError("不允许的运行故障类别")
    run = await db.get(AgentRun, run_id)
    if run is None:
        raise RunNotFoundError("运行不存在")
    return await change_run_state(
        db,
        run,
        RunState.FAILED,
        now=shanghai_now(naive=True),
        lease_token=lease_token,
        failure_code=failure_code,
        checkpoint_id=checkpoint_id,
        require_lease=True,
    )


async def timeout_run(db: AsyncSession, run_id: str, lease_token: str, failure_code: str = RunTimeoutReason.EXECUTION) -> AgentRun:
    """由持有租约的执行器在超时取消完成后标记终态。"""
    if failure_code not in set(RunTimeoutReason):
        raise ValueError("不允许的超时故障类别")
    run = await db.get(AgentRun, run_id)
    if run is None:
        raise RunNotFoundError("运行不存在")
    return await change_run_state(
        db,
        run,
        RunState.TIMED_OUT,
        now=shanghai_now(naive=True),
        lease_token=lease_token,
        failure_code=failure_code,
        require_lease=True,
    )


async def pause_for_approval(db: AsyncSession, run_id: str, lease_token: str, checkpoint_id: str) -> AgentRun:
    """保存检查点引用并释放执行器租约，等待审批。"""
    if not checkpoint_id:
        raise ValueError("审批前必须保存检查点")
    run = await db.get(AgentRun, run_id)
    if run is None:
        raise RunNotFoundError("运行不存在")
    return await change_run_state(
        db,
        run,
        RunState.WAITING_FOR_APPROVAL,
        now=shanghai_now(naive=True),
        lease_token=lease_token,
        checkpoint_id=checkpoint_id,
        require_lease=True,
    )


async def create_approval_request(
    db: AsyncSession,
    run_id: str,
    lease_token: str,
    checkpoint_id: str,
    actions: list[dict],
    *,
    ttl_seconds: int | None | EllipsisType = ...,
) -> RunApproval:
    """同事务保存人工审批，省略期限时使用平台默认有效期。"""
    if ttl_seconds is ...:
        ttl_seconds = get_config().AGENT_APPROVAL_TTL_SECONDS
    if not actions or len(actions) > 20 or ttl_seconds is not None and ttl_seconds <= 0:
        raise ValueError("无效的审批动作或到期时长")
    allowed = {
        "name",
        "arguments_hash",
        "resource_id",
        "preview",
        "destructive_hint",
        "call_id",
        "action_id",
        "tool_id",
        "tool_version",
        "content_hash",
        "connection_id",
        "remote_name",
        "remote_scope",
    }
    if any(
        not isinstance(action, dict)
        or set(action) - allowed
        or ("destructive_hint" in action and action["destructive_hint"] is not True)
        or not isinstance(action.get("name"), str)
        or not 1 <= len(action["name"]) <= 128
        or not isinstance(action.get("arguments_hash"), str)
        or re.fullmatch(r"[0-9a-f]{64}", action["arguments_hash"]) is None
        for action in actions
    ):
        raise ValueError("无效的审批动作摘要")
    run = await db.get(AgentRun, run_id)
    if run is None or run.state != RunState.RUNNING or run.lease_token != lease_token:
        raise RunConflictError("执行器未持有运行租约")
    await pause_for_approval(db, run_id, lease_token, checkpoint_id)
    approval = RunApproval(
        id=str(uuid4()),
        run_id=run_id,
        owner_id=run.owner_id,
        checkpoint_id=checkpoint_id,
        actions=actions,
        state=ApprovalState.PENDING,
        expires_at=shanghai_now(naive=True) + timedelta(seconds=ttl_seconds) if ttl_seconds is not None else None,
    )
    db.add(approval)
    await db.flush()
    state_event = await db.scalar(select(AgentRunEvent).where(AgentRunEvent.run_id == run_id, AgentRunEvent.sequence == run.event_seq))
    state_event.details = {
        "version": 1,
        "interrupt_id": approval.id,
        "expires_at": approval.expires_at.isoformat() if approval.expires_at is not None else None,
        "actions": actions,
    }
    await db.flush()
    return approval


async def get_owned_approval(db: AsyncSession, run_id: str, owner_id: int) -> RunApproval:
    """读取当前用户所属运行的最新审批请求。"""
    await get_owned_run(db, run_id, owner_id)
    statement = select(RunApproval).where(RunApproval.run_id == run_id, RunApproval.owner_id == owner_id)
    approval = await db.scalar(statement.order_by(RunApproval.create_time.desc(), RunApproval.id.desc()).limit(1))
    if approval is None:
        raise RunNotFoundError("审批请求不存在")
    return approval


async def decide_approval(
    db: AsyncSession,
    run_id: str,
    owner_id: int,
    decision: str,
    *,
    expected_approval_id: str | None = None,
    decisions: list[dict] | None = None,
    scope: SessionApprovalScope = SessionApprovalScope.ONCE,
) -> RunApproval:
    """持久化逐项决定；旧版 reject 与显式 stop 都保留停止整轮的语义。"""
    if decision not in set(ApprovalDecision):
        raise ValueError("无效的审批决定")
    scope = SessionApprovalScope(scope)
    if scope != SessionApprovalScope.ONCE and decision != ApprovalDecision.APPROVE:
        raise ValueError("会话放行只能附带在明确批准本次全部动作的决定中")
    run = await get_owned_run(db, run_id, owner_id)
    approval = await get_owned_approval(db, run_id, owner_id)
    if expected_approval_id is not None and approval.id != expected_approval_id:
        raise RunConflictError("审批请求已变化，请刷新后确认最新请求")
    if decision == ApprovalDecision.RESOLVE:
        if (
            not isinstance(decisions, list)
            or len(decisions) != len(approval.actions)
            or any(
                not isinstance(item, dict)
                or set(item) != {"action_id", "decision"}
                or item["action_id"] != action.get("action_id")
                or not item["action_id"]
                or item["decision"] not in {"approve", "reject", "stop"}
                for item, action in zip(decisions, approval.actions, strict=True)
            )
        ):
            raise ValueError("逐项决定必须完整且按动作 ID 与顺序绑定")
        resolved = [item["decision"] for item in decisions]
    else:
        if decisions is not None:
            raise ValueError("只有 resolve 可以携带逐项决定")
        resolved = ["approve" if decision == ApprovalDecision.APPROVE else "reject"] * len(approval.actions)
    stop = decision in {ApprovalDecision.REJECT, ApprovalDecision.STOP} or "stop" in resolved
    next_state = ApprovalState.REJECTED if stop else ApprovalState.APPROVED if all(item == "approve" for item in resolved) else ApprovalState.RESOLVED
    # 断线重试只有精确相同决定幂等；相反决定不能覆盖原审计。
    if approval.state != ApprovalState.PENDING:
        if approval.decision == decision and approval.decisions == resolved and approval.scope == scope:
            return approval
        if (
            scope == SessionApprovalScope.ONCE
            and approval.decision is None
            and approval.decisions is None
            and (
                decision == ApprovalDecision.APPROVE
                and approval.state == ApprovalState.APPROVED
                or decision == ApprovalDecision.REJECT
                and approval.state == ApprovalState.REJECTED
            )
        ):
            return approval
        raise RunConflictError("运行或审批状态已变化")
    now = shanghai_now(naive=True)
    if run.state != RunState.WAITING_FOR_APPROVAL or run.checkpoint_id != approval.checkpoint_id:
        raise RunConflictError("运行或审批状态已变化")
    if approval.expires_at is not None and approval.expires_at <= now:
        raise RunConflictError("审批请求已过期")
    grant = await prepare_session_grant(db, run, approval, scope)
    statement = (
        update(RunApproval)
        .where(
            RunApproval.id == approval.id,
            RunApproval.state == ApprovalState.PENDING,
            or_(RunApproval.expires_at.is_(None), RunApproval.expires_at > now),
        )
        .values(state=next_state, decision=decision, decisions=resolved, scope=scope, decided_by=owner_id, decided_at=now)
    )
    result = await db.execute(statement.execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise RunConflictError("审批请求已被处理")
    if grant:
        await save_session_grant(db, run, grant)
    if stop:
        await change_run_state(db, run, RunState.CANCELLED, now=now, failure_code="approval_rejected")
    await db.refresh(approval)
    return approval


async def expire_approvals(db: AsyncSession, *, limit: int = 100) -> int:
    """将到期审批和仍在等待的关联运行一起转为终态。"""
    if not 1 <= limit <= 1000:
        raise ValueError("无效的审批回收数量")
    now = shanghai_now(naive=True)
    statement = (
        select(RunApproval)
        .where(RunApproval.state == ApprovalState.PENDING, RunApproval.expires_at <= now)
        .order_by(RunApproval.expires_at, RunApproval.id)
        .limit(limit)
    )
    count = 0
    for approval in (await db.scalars(statement)).all():
        result = await db.execute(
            update(RunApproval)
            .where(RunApproval.id == approval.id, RunApproval.state == ApprovalState.PENDING)
            .values(state=ApprovalState.EXPIRED, decided_at=now)
            .execution_options(synchronize_session=False),
        )
        if result.rowcount != 1:
            continue
        run = await db.get(AgentRun, approval.run_id)
        if run is not None and run.state == RunState.WAITING_FOR_APPROVAL and run.checkpoint_id == approval.checkpoint_id:
            await change_run_state(db, run, RunState.TIMED_OUT, now=now, failure_code=RunTimeoutReason.APPROVAL)
        audit(db, "approval.expired", target_id=approval.owner_id, subject=approval.id, resource_type=AuditResourceType.APPROVAL, resource_id=approval.id)
        count += 1
    return count


async def resume_approved_run(db: AsyncSession, run_id: str, *, lease_seconds: int = 30, policies: RunPolicies = DEFAULT_RUN_POLICIES) -> AgentRun:
    """仅在匹配当前检查点的审批已同意时分配新租约。"""
    run = await db.get(AgentRun, run_id)
    if run is None:
        raise RunNotFoundError("运行不存在")
    pause = run.human_pause or {}
    human_ready = pause.get("status") == HumanPauseStatus.READY and pause["expires_at"] > shanghai_now(naive=True).isoformat()
    approval = await db.scalar(select(RunApproval).where(RunApproval.run_id == run_id, RunApproval.checkpoint_id == run.checkpoint_id))
    if not human_ready and (approval is None or approval.state not in {ApprovalState.APPROVED, ApprovalState.RESOLVED}):
        raise RunConflictError("审批或人工暂停尚未确认")
    await _reserve_run_slot(db, run, policies)
    resumed = await change_run_state(db, run, RunState.RUNNING, now=shanghai_now(naive=True), lease_token=str(uuid4()), lease_seconds=lease_seconds)
    protocol_id = pause["protocol_run_id"] if human_ready else approval.ag_ui_run_id
    if protocol_id:
        state_event = await db.scalar(select(AgentRunEvent).where(AgentRunEvent.run_id == run_id, AgentRunEvent.sequence == resumed.event_seq))
        state_event.details = {
            "protocol_run_id": protocol_id,
        }
        await db.flush()
    return resumed


async def request_cancel(db: AsyncSession, run_id: str, owner_id: int) -> AgentRun:
    """由所有者请求取消；排队或待审批任务直接结束，运行中任务等待执行器确认。"""
    run = await get_owned_run(db, run_id, owner_id)
    for _ in range(5):
        if run.state in TERMINAL_STATES or run.state == RunState.CANCEL_REQUESTED:
            return run
        if run.state == RunState.WAITING_FOR_APPROVAL:
            await db.execute(
                update(RunApproval)
                .where(RunApproval.run_id == run_id, RunApproval.state == ApprovalState.PENDING)
                .values(state=ApprovalState.CANCELLED)
                .execution_options(synchronize_session=False),
            )
        state = RunState.CANCEL_REQUESTED if run.state == RunState.RUNNING else RunState.CANCELLED
        try:
            return await change_run_state(db, run, state, now=shanghai_now(naive=True))
        except RunConflictError:
            await db.refresh(run)
    raise RunConflictError("取消运行时状态持续变化")


async def acknowledge_cancel(db: AsyncSession, run_id: str, lease_token: str) -> AgentRun:
    """执行器确认已经停止后将取消请求改为终态。"""
    run = await db.get(AgentRun, run_id)
    if run is None:
        raise RunNotFoundError("运行不存在")
    return await change_run_state(db, run, RunState.CANCELLED, now=shanghai_now(naive=True), lease_token=lease_token, require_lease=True)


async def cancel_worker_run(db: AsyncSession, run_id: str, lease_token: str) -> AgentRun | None:
    """执行停止后，只结束仍由当前执行器租约标识持有的 Run。"""
    run = await db.get(AgentRun, run_id)
    if run is None:
        return None
    for _ in range(3):
        if run.lease_token != lease_token or run.state not in {RunState.RUNNING, RunState.CANCEL_REQUESTED}:
            return run
        try:
            return await change_run_state(
                db,
                run,
                RunState.CANCELLED,
                now=shanghai_now(naive=True),
                failure_code=RunCancellationReason.WORKER_SHUTDOWN,
            )
        except RunConflictError:
            await db.refresh(run)
    raise RunConflictError("停止执行器时运行状态持续变化")


async def recover_expired_runs(db: AsyncSession, *, limit: int = 100) -> int:
    """回收过期租约；因副作用不可自动重放，将遗留运行标记失败或取消。"""
    if not 1 <= limit <= 1000:
        raise ValueError("无效的回收数量")
    now = shanghai_now(naive=True)
    statement = (
        select(AgentRun)
        .where(AgentRun.state.in_((RunState.RUNNING, RunState.CANCEL_REQUESTED)), AgentRun.lease_expires_at <= now)
        .order_by(AgentRun.lease_expires_at, AgentRun.id)
        .limit(limit)
    )
    count = 0
    for run in (await db.scalars(statement)).all():
        try:
            state = RunState.CANCELLED if run.state == RunState.CANCEL_REQUESTED else RunState.FAILED
            await change_run_state(db, run, state, now=now, failure_code="lease_expired")
            count += 1
        except RunConflictError:
            continue
    return count
