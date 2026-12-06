# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 18:38:02
# @Author  : yangyuexiong
# @File    : mcp_sdk.py

"""隔离 MCP SDK 请求编号、取消通知及传输异常转换。"""

import asyncio

import anyio
import httpx
from mcp import ClientSession, McpError
from mcp.types import CallToolResult, ElicitResult, CancelledNotification, CancelledNotificationParams, ClientNotification


class McpHttpSessionExpired(Exception):
    """HTTP 传输确认已有会话收到 404。"""


class McpOutputValidationError(RuntimeError):
    """远端报告成功，但结构化响应无法通过目录声明的校验。"""


def is_mcp_timeout(exc: Exception) -> bool:
    """识别 SDK 或任务组包装的超时，保持上层工具超时及外部写结果不明语义。"""
    if isinstance(exc, ExceptionGroup):
        return all(isinstance(item, Exception) and is_mcp_timeout(item) for item in exc.exceptions)
    return isinstance(exc, (TimeoutError, httpx.TimeoutException)) or isinstance(exc, McpError) and exc.error.code == 408


class CancellableClientSession(ClientSession):
    """适配锁定的 SDK 1.30.0：超时或取消时尽力发送准确请求 ID 的取消通知。"""

    remote_control = None
    protocol_version: str | None = None

    elicitation_handler = None
    elicitation_task: asyncio.Task | None = None

    async def dispatch_elicitation(self, _context, params) -> ElicitResult:
        """只把服务端询问交给正在等待结果的工具调用。"""
        if self.elicitation_handler is None or self.elicitation_task is not None:
            return ElicitResult(action="decline")
        task = asyncio.create_task(self.elicitation_handler(params))
        self.elicitation_task = task
        try:
            return await task
        except asyncio.CancelledError:
            return ElicitResult(action="cancel")
        finally:
            self.elicitation_task = None

    async def clear_elicitation(self) -> None:
        """结束原工具调用时取消残留表单。"""
        self.elicitation_handler = None
        if self.elicitation_task is not None:
            self.elicitation_task.cancel()

    async def _validate_tool_result(self, name: str, result: CallToolResult) -> None:
        """使用 SDK 的 Schema 校验，并隔离可能含响应正文的异常消息。"""
        try:
            await super()._validate_tool_result(name, result)
        except RuntimeError:
            raise McpOutputValidationError("MCP 结构化输出校验失败") from None

    async def send_request(self, request, result_type, **kwargs):
        """同连接由池串行执行，SDK 请求编号在调用前绑定；通知失败不覆盖原异常。"""
        if request.root.method == "initialize":
            elicitation = request.root.params.capabilities.elicitation
            if elicitation is not None:
                elicitation.url = None
        request_id = self._request_id
        try:
            return await super().send_request(request, result_type, **kwargs)
        except BaseException as exc:
            if request.root.method == "initialize" or not (isinstance(exc, asyncio.CancelledError) or isinstance(exc, Exception) and is_mcp_timeout(exc)):
                raise

            async def notify_cancel():
                """独立限时控制任务不被内外两层业务超时的重复 cancel 截断。"""
                with anyio.CancelScope(shield=True):
                    with anyio.move_on_after(1):
                        try:
                            sender = self.remote_control
                            if sender is not None:
                                await sender(request_id, self.protocol_version)
                            else:
                                await self.send_notification(
                                    ClientNotification(
                                        CancelledNotification(
                                            method="notifications/cancelled",
                                            params=CancelledNotificationParams(requestId=request_id, reason="Client cancelled or timed out"),
                                        )
                                    )
                                )
                        except Exception:
                            pass

            control = asyncio.create_task(notify_cancel())
            while not control.done():
                try:
                    await asyncio.shield(control)
                except asyncio.CancelledError:
                    continue
            raise


def http_session_expired(error: McpError, missing_before: int | None, missing_count) -> bool:
    """结合实际 HTTP 状态与 SDK 错误识别失效，避免把普通 RPC 错误当成 404。"""
    return (
        missing_before is not None
        and missing_count() > missing_before
        and error.error.code == 32600
        and error.error.message == "Session terminated"
    )
