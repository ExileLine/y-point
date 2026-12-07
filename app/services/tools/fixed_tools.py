# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 18:39:47
# @Author  : yangyuexiong
# @File    : fixed_tools.py

"""生成固定版本的工具规格，并在执行和结果交付前核对运行上下文。"""

import asyncio
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager

from langchain_core.tools import BaseTool, StructuredTool
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import RunCallKind, ToolInvocationState, ToolKind
from app.models.runs.agent_run import AgentRun
from app.models.tools.tool import ToolInvocation, UserTool, UserToolVersion
from app.services.mcp.mcp_policy import tool_callability
from app.services.tools.tool_arguments import ToolArgumentsError, tool_argument_error_content
from app.services.tools.tool_delivery import ToolNotSentError, mark_request_not_sent
from app.services.tools.tool_execution import CURRENT_TOOL_CALL_ID
from app.services.tools.tool_registry import ToolContext, ToolSpec
from app.services.tools.user_tools import load_run_tool, model_tool_name, tool_display_name


async def _fixed_tool(db: AsyncSession, context: ToolContext, tool_id: int) -> tuple[AgentRun, UserTool, UserToolVersion]:
    """核对租约及权限，返回本轮已授权的执行版本。"""
    current = await context.require_active(db, enabled=lambda item: item.id == context.run_id)
    tool, version = await load_run_tool(db, context.run_id, context.owner_id, tool_id)
    return current, tool, version


@asynccontextmanager
async def prepare_fixed_tool(context: ToolContext, tool_id: int):
    """在发送业务请求前取得执行定义并标记失败的交付状态。"""
    try:
        async with context.sessions() as db:
            current, selected, version = await _fixed_tool(db, context, tool_id)
            yield db, current, selected, version
    except (ToolArgumentsError, ToolNotSentError):
        raise
    except asyncio.CancelledError as exc:
        mark_request_not_sent(exc)
        raise
    except Exception as exc:
        raise ToolNotSentError("工具执行前核对失败，业务调用尚未发送") from exc


async def confirm_tool_success(context: ToolContext) -> None:
    """先记录业务成功，再交付可能需要写入私有存储的结果。"""
    call_id = CURRENT_TOOL_CALL_ID.get()
    if call_id is None:
        return
    async with context.sessions.begin() as db:
        await db.execute(
            update(ToolInvocation)
            .where(
                ToolInvocation.run_id == context.run_id,
                ToolInvocation.call_id == call_id,
                ToolInvocation.state == ToolInvocationState.RUNNING,
            )
            .values(state=ToolInvocationState.COMPLETED, failure_code=None)
        )


def _fixed_tool_factory(definition: UserTool, version: UserToolVersion, execute) -> Callable[[ToolContext], BaseTool]:
    """固定工具名称和模型可见 Schema，幂等键由正式执行阶段注入。"""
    name = model_tool_name(definition)
    tool_id = definition.id
    description = f"工具名称：{tool_display_name(definition)}。{definition.description}"
    schema = dict(version.input_schema)
    if key := version.idempotency_key_field:
        schema["properties"] = {field: value for field, value in schema.get("properties", {}).items() if field != key}
        schema["required"] = [field for field in schema.get("required", []) if field != key]

    def build(context: ToolContext) -> BaseTool:
        """将本次运行的上下文绑定到工具实现。"""
        async def invoke(**arguments):
            """接收模型参数，经正式授权和版本校验后调用。"""
            return await execute(context, tool_id, name, arguments)

        return StructuredTool.from_function(
            coroutine=invoke,
            name=name,
            description=description,
            args_schema=schema,
            handle_tool_error=tool_argument_error_content,
        )

    return build


async def fixed_tool_specs(
    db: AsyncSession,
    run: AgentRun,
    approvals: Mapping[int, bool | None],
    tools: list[tuple[UserTool, UserToolVersion]],
    execute,
    *,
    trace_kind: RunCallKind = RunCallKind.TOOL,
) -> list[ToolSpec]:
    """将固定执行定义和本轮有效审批声明注册到统一入口。"""
    specs = []
    for definition, version in tools:
        approval = approvals.get(definition.id)
        if approval is None:
            decision = await tool_callability(db, definition, version, run.owner_id, require_all=run.require_mcp_approval)
            approval = bool(decision["policy"]["requires_approval"] or version.approval_mode is None and version.requires_approval)
        specs.append(
            ToolSpec(
                name=model_tool_name(definition),
                factory=_fixed_tool_factory(definition, version, execute),
                enabled=lambda current: current.id == run.id,
                requires_approval=approval,
                effect=version.effect,
                recovery=version.recovery_policy,
                kind=definition.kind,
                fixed_tool_id=definition.id,
                cache_ttl_seconds=version.cache_ttl_seconds,
                skill_script=definition.kind == ToolKind.SCRIPT and definition.skill_id is not None,
                trace_kind=trace_kind,
                verified_write_contract=bool(version.write_contract_verified and version.idempotency_key_field),
            ),
        )
    return specs
