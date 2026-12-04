# -*- coding: utf-8 -*-
# @Time    : 2026-11-11 13:01:08
# @Author  : yangyuexiong
# @File    : model_connection_retry.py

"""仅恢复未收到模型数据的安全调用，保留预算、租约与取消边界。"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, TypeVar

from anthropic import APIConnectionError as AnthropicConnectionError
from anthropic import APIStatusError as AnthropicStatusError
from anthropic import APITimeoutError as AnthropicTimeoutError
from httpx import TimeoutException as HttpTimeoutError
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.runnables.config import ensure_config, get_async_callback_manager_for_config, patch_config, set_config_context
from loguru import logger
from openai import APIConnectionError as OpenAIConnectionError
from openai import APIStatusError as OpenAIStatusError
from openai import APITimeoutError as OpenAITimeoutError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_config
from app.core.enums import RunEventType, RunModelAttemptStatus, UpstreamRetryOperation
from app.services.model_adapter import classify_model_failure
from app.services.provider_retry_cooldown import claim_recovery_probe, finish_recovery_probe, open_cooldown
from app.services.retry_policy import RETRYABLE_HTTP_STATUSES, retry_after_seconds, retry_delay_seconds
from app.services.run_manager import RunConflictError, append_model_attempt, reserve_model_call

ResultT = TypeVar("ResultT")
MODEL_RETRY_WINDOW_SECONDS = 30


class ModelRetryWindowExpired(TimeoutError):
    """平台限定的额外模型尝试窗口到期。"""


@asynccontextmanager
async def _retry_deadline(deadline: float | None):
    """将平台重试窗口到期与模型 SDK 的超时分开。"""
    timeout = asyncio.timeout_at(deadline)
    try:
        async with timeout:
            yield
    except TimeoutError as exc:
        if timeout.expired():
            raise ModelRetryWindowExpired("模型重试窗口已到期") from exc
        raise


def model_retry_hint(exc: Exception) -> tuple[float, int | None] | None:
    """仅识别已验证 SDK 的短暂故障，尊重拒绝重试和永久额度耗尽。"""
    current = exc
    for _ in range(8):
        if isinstance(current, (OpenAITimeoutError, AnthropicTimeoutError)):
            return None
        if isinstance(current, (OpenAIConnectionError, AnthropicConnectionError)):
            return 0, None
        if isinstance(current, (OpenAIStatusError, AnthropicStatusError)):
            headers = current.response.headers
            body = current.body
            if isinstance(body, dict):
                body = body.get("error", body)
            if (
                current.status_code not in RETRYABLE_HTTP_STATUSES
                or headers.get("x-should-retry", "").lower() == "false"
                or isinstance(body, dict)
                and body.get("code") in ("insufficient_quota", "billing_hard_limit_reached")
            ):
                return None
            return retry_after_seconds(headers), current.status_code
        if current.__cause__ is None:
            break
        current = current.__cause__
    return None


class ModelDataObserver(AsyncCallbackHandler):
    """只记录是否收到模型数据，不保存 Token、正文或工具参数。"""

    run_inline = True

    def __init__(self, record_response: Callable[[], Awaitable[None]]) -> None:
        """为当前一次模型尝试创建独立的数据到达标记。"""
        self.received_data = False
        self.record_response = record_response

    async def _received(self) -> None:
        """仅持久化第一个数据块的到达证据。"""
        if self.received_data:
            return
        self.received_data = True
        await self.record_response()

    async def on_llm_new_token(self, token: str, **kwargs: Any) -> None:
        """任意数据块到达后禁止重试，包括空正文的思考或工具参数块。"""
        await self._received()

    async def on_stream_event(self, event: Any, **kwargs: Any) -> None:
        """原生流式协议事件也视为数据到达，防止只观察传统 Token 回调漏判。"""
        await self._received()

    async def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        """完整模型响应已返回时同样禁止重试。"""
        await self._received()


async def invoke_model_with_connection_retry(
    invoke: Callable[[], Awaitable[ResultT]],
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    lease_token: str,
    *,
    deadline: float | None = None,
    provider_id: int | None = None,
    operation: UpstreamRetryOperation = UpstreamRetryOperation.CHAT,
    reported_usage: Callable[[ResultT], tuple[int | None, int | None, int | None]] | None = None,
) -> ResultT:
    """在原时限与重试窗口内恢复短暂故障，每次尝试重新核对租约和预算。"""
    config = get_config()
    attempt = 1
    loop = asyncio.get_running_loop()
    retry_until = loop.time() + MODEL_RETRY_WINDOW_SECONDS

    async def record(event_type: RunEventType, attempt_sequence: int, trace: dict[str, int | str | None] | None = None) -> None:
        """用原租约追加证据，取消或租约失效时由运行状态结束活动阶段。"""
        try:
            async with sessions.begin() as db:
                await append_model_attempt(db, run_id, lease_token, event_type, attempt_sequence, trace=trace)
        except RunConflictError:
            return
        except SQLAlchemyError as exc:
            logger.warning("模型尝试诊断写入失败 run_id={} event_type={} error_type={}", run_id, event_type, type(exc).__name__)

    while True:
        async with _retry_deadline(retry_until if attempt > 1 else None):
            async with sessions.begin() as db:
                probe = await claim_recovery_probe(db, provider_id, operation) if provider_id is not None else None
                await reserve_model_call(db, run_id, lease_token)
                trace = {
                    "operation": operation,
                }
                attempt_sequence = await append_model_attempt(db, run_id, lease_token, RunEventType.MODEL_ATTEMPT_STARTED, trace=trace)

            async def record_response(sequence: int = attempt_sequence) -> None:
                """将首包关联到启动该回调的尝试。"""
                await record(RunEventType.MODEL_ATTEMPT_RESPONDING, sequence)

            observer = ModelDataObserver(record_response)
            inherited = ensure_config()
            callbacks = get_async_callback_manager_for_config(inherited).copy()
            callbacks.add_handler(observer, inherit=True)
            cooldown = None
            outcome: dict[str, int | str | None] = {
                "status": RunModelAttemptStatus.UNKNOWN,
            }
            started = loop.time()
            try:
                with set_config_context(patch_config(inherited, callbacks=callbacks)) as context:
                    result = await asyncio.create_task(invoke(), context=context)
                total, input_tokens, output_tokens = reported_usage(result) if reported_usage else (None, None, None)
                outcome = {
                    "status": RunModelAttemptStatus.SUCCEEDED,
                    "total_tokens": total,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                }
                return result
            except asyncio.CancelledError:
                now = loop.time()
                timed_out = (deadline is not None and now >= deadline) or (attempt > 1 and now >= retry_until)
                outcome = {
                    "status": RunModelAttemptStatus.TIMED_OUT if timed_out else RunModelAttemptStatus.CANCELLED,
                }
                raise
            except Exception as exc:
                failure, status_code = classify_model_failure(exc)
                if isinstance(exc, (TimeoutError, HttpTimeoutError, OpenAITimeoutError, AnthropicTimeoutError)):
                    outcome = {
                        "status": RunModelAttemptStatus.TIMED_OUT,
                        "upstream_status_code": status_code,
                    }
                else:
                    outcome = {
                        "status": RunModelAttemptStatus.FAILED,
                        "failure_code": failure,
                        "upstream_status_code": status_code,
                    }
                fault = None if observer.received_data else model_retry_hint(exc)
                if fault is None:
                    raise
                hint, status = fault
                delay = max(hint, retry_delay_seconds(attempt, config.AGENT_MODEL_CONNECTION_RETRY_DELAY_SECONDS))
                now = loop.time()
                retry_allowed = (
                    attempt <= config.AGENT_MODEL_CONNECTION_MAX_RETRIES
                    and now + delay < retry_until
                    and (deadline is None or hint == 0 or now + delay < deadline)
                    and (probe is None or status is None)
                )
                if status is not None and (not retry_allowed or hint > 0):
                    cooldown = status, (max(4.0, delay) if not retry_allowed else hint)
                if not retry_allowed:
                    raise
                last_failure = exc
                logger.warning(
                    "模型响应前发生短暂故障 run_id={} retry={} delay_seconds={:.3f} error_type={}",
                    run_id,
                    attempt,
                    delay,
                    type(exc).__name__,
                )
            finally:
                outcome["elapsed_ms"] = round((loop.time() - started) * 1000)
                await record(RunEventType.MODEL_ATTEMPT_FINISHED, attempt_sequence, outcome)
                if provider_id is not None and (probe is not None or cooldown is not None):
                    async with sessions.begin() as db:
                        if probe is not None:
                            await finish_recovery_probe(db, provider_id, operation, probe)
                        if cooldown is not None:
                            await open_cooldown(db, provider_id, operation, *cooldown)
        if loop.time() + delay >= retry_until:
            raise last_failure
        await asyncio.sleep(delay)
        if loop.time() >= retry_until:
            raise last_failure
        attempt += 1
