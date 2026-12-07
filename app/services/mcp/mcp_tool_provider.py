# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 18:39:47
# @Author  : yangyuexiong
# @File    : mcp_tool_provider.py

"""为正式执行器提供已授权的 MCP 工具和会话生命周期。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import McpAuthType, RecoveryPolicy, RunCallKind, ScriptResultCacheOutcome, ToolEffect, ToolKind
from app.models.runs.agent_run import AgentRun
from app.models.tools.tool import UserToolVersion
from app.services.tools.fixed_tools import confirm_tool_success, fixed_tool_specs, prepare_fixed_tool
from app.services.mcp.mcp_access import can_borrow_credentials
from app.services.mcp.mcp_auth import assemble_headers
from app.services.mcp.mcp_elicitation import elicit_form
from app.services.mcp.mcp_oauth import oauth_connection, oauth_token
from app.services.mcp.mcp_results import deliver_mcp_result
from app.services.mcp.mcp_sessions import RunMcpSessions
from app.services.mcp.mcp_tools import invoke_mcp_tool
from app.services.tools.script_result_cache import ScriptResultCache, mcp_result_cache
from app.services.tools.tool_arguments import validate_tool_arguments
from app.services.tools.tool_execution import CURRENT_TOOL_CALL_ID
from app.services.tools.tool_observability import record_cache_outcome
from app.services.tools.tool_registry import ToolContext, ToolSourceContext, ToolSpec


class McpToolProvider:
    """连接固定工具声明、业务调用与每个 Run 的会话归属。"""

    def __init__(self, sessions: RunMcpSessions | None = None) -> None:
        """绑定 Worker 的会话池，独立执行时允许使用一次性会话。"""
        self.sessions = sessions

    async def specs(self, db: AsyncSession, run: AgentRun, context: ToolSourceContext) -> list[ToolSpec]:
        """为本轮已授权的 MCP 版本生成工具规格。"""
        selected = [(tool, version) for tool, version in context.user_tools if tool.kind == ToolKind.MCP]
        return await fixed_tool_specs(db, run, context.approval_policies, selected, self.call, trace_kind=RunCallKind.MCP)

    async def _prepare(
        self, context: ToolContext, tool_id: int, arguments: dict
    ) -> tuple[UserToolVersion, str | None, int, dict, ScriptResultCache | None]:
        """查找固定执行定义，校验参数及当前凭据，再确定可用的缓存键。"""
        async with prepare_fixed_tool(context, tool_id) as (db, run, selected, version):
            timeout = context.timeouts.effective(run.tool_timeout_seconds, kind=ToolKind.MCP)
            if version.effect == ToolEffect.WRITE:
                call_id = CURRENT_TOOL_CALL_ID.get()
                if call_id is None:
                    raise ValueError("外部写工具必须经过正式执行上下文")
                if version.recovery_policy == RecoveryPolicy.IDEMPOTENT:
                    if not version.idempotency_key_field or not version.write_contract_verified:
                        raise ValueError("幂等写工具缺少已验收的幂等恢复契约")
                    arguments = {
                        **arguments,
                        version.idempotency_key_field: call_id,
                    }
            if not await can_borrow_credentials(db, selected, version, context.owner_id):
                raise ValueError("MCP 凭据未授权共享")
            if not version.mcp_config:
                raise ValueError("MCP 工具缺少固定连接配置")
            config = version.mcp_config
            credentials = version.encrypted_credentials
            if config.get("auth_type") == McpAuthType.OAUTH:
                if version.mcp_connection_id is None or version.mcp_connection_version is None:
                    raise ValueError("OAuth 工具缺少固定连接")
                await oauth_connection(db, version.mcp_connection_id, context.owner_id)
                credentials = await oauth_token(db, version.mcp_connection_id, version.mcp_connection_version, context.owner_id)
            validate_tool_arguments(version.input_schema, arguments)
            cache = await mcp_result_cache(db, run, selected, version, arguments, credentials)
            if cache is not None:
                # 命中也要验证本次凭据仍可解密且能用于固定连接。
                assemble_headers(config, credentials)
            return version, credentials, timeout, arguments, cache

    async def call(self, context: ToolContext, tool_id: int, tool_name: str, arguments: dict) -> str:
        """通过固定连接调用远端工具并按审批和恢复契约交付。"""
        version, credentials, timeout, arguments, cache = await self._prepare(context, tool_id, arguments)
        fill = None
        if cache is not None:
            outcome, output = await cache.read()
            record_cache_outcome(outcome if output is None else ScriptResultCacheOutcome.INVALIDATED)
            if output is not None:
                # 重新核对读取 Redis 期间可能变化的授权和凭据。
                version, credentials, timeout, arguments, checked = await self._prepare(context, tool_id, arguments)
                if checked is not None and checked.key == cache.key:
                    record_cache_outcome(outcome)
                    await confirm_tool_success(context)
                    return output
            elif outcome == ScriptResultCacheOutcome.MISS:
                fill = cache.fill
        config = version.mcp_config
        elicited = False

        async def elicit(params):
            """让运行所有者回答远端表单，并维持当前调用。"""
            nonlocal elicited
            elicited = True
            return await elicit_form(context, tool_name, params, timeout)

        async def deliver(response):
            """在留存或预览前记录远端已确认成功。"""
            await confirm_tool_success(context)
            return await deliver_mcp_result(
                response, context, tool_name=tool_name, config=config, credentials=credentials, on_complete=None if elicited else fill,
            )

        return await invoke_mcp_tool(
            config,
            version.mcp_tool_name,
            arguments,
            credentials,
            timeout,
            version.input_schema,
            expected_read_only=version.effect == ToolEffect.READ,
            expected_annotations=version.mcp_annotations,
            result_handler=deliver,
            elicitation_handler=elicit,
            limits=context.mcp_limits,
            session_pool=self.sessions,
            session_identity={
                "run_id": context.run_id,
                "owner_id": context.owner_id,
                "lease_token": context.lease_token,
                "tool_id": tool_id,
                "connection_id": version.mcp_connection_id or f"tool:{tool_id}",
                "config_version": version.mcp_connection_version or version.version,
            },
        )

    def pause(self, run_id: str) -> None:
        """保留正在等待审批的远端业务状态。"""
        if self.sessions is not None:
            self.sessions.pause_for_approval(run_id)

    def watched_tool_ids(self, run_id: str) -> set[int]:
        """提供本轮已打开会话的固定工具 ID。"""
        return self.sessions.used_tool_ids(run_id) if self.sessions is not None else set()

    async def close(self) -> None:
        """在 Worker 退出时清理所有协议资源。"""
        if self.sessions is not None:
            await self.sessions.aclose()
