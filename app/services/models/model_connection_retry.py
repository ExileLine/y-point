# -*- coding: utf-8 -*-
# @Time    : 2026-11-11 13:01:08
# @Author  : yangyuexiong
# @File    : model_connection_retry.py

"""仅恢复未收到模型数据的安全调用，保留预算、租约与取消边界。"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from time import time_ns
from typing import Any, TypeVar

from anthropic import APIConnectionError as AnthropicConnectionError
from anthropic import APIStatusError as AnthropicStatusError
from anthropic import APITimeoutError as AnthropicTimeoutError
from botocore.exceptions import ClientError, EndpointConnectionError
from google.genai.errors import APIError as GeminiAPIError
from httpx import ConnectError as HttpConnectError, HTTPStatusError as HttpStatusError
from httpx import TimeoutException as HttpTimeoutError
from httpx2 import ConnectError as Http2ConnectError, HTTPStatusError as Http2StatusError
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.runnables.config import ensure_config, get_async_callback_manager_for_config, patch_config, set_config_context
from loguru import logger
from openai import APIConnectionError as OpenAIConnectionError
from openai import APIStatusError as OpenAIStatusError
from openai import APITimeoutError as OpenAITimeoutError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import BaseConfig, get_config
from app.core.enums import RunEventType, RunModelAttemptStatus, UpstreamRetryOperation
from app.models.runs.agent_run import AgentRun
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.services.models.model_adapter import classify_model_failure
from app.services.models.otel_model_calls import export_model_attempt
from app.services.models.provider_retry_cooldown import claim_recovery_probe, finish_recovery_probe, open_cooldown
from app.services.models.retry_policy import RETRYABLE_HTTP_STATUSES, retry_after_seconds, retry_delay_seconds
from app.services.runs.run_manager import RunConflictError, append_model_attempt, reserve_model_call
from app.services.runs.run_policies import DEFAULT_RUN_POLICIES, RunPolicies, configure_run_policies

ResultT = TypeVar("ResultT")
MODEL_RETRY_WINDOW_SECONDS = 30


@dataclass(frozen=True)
class ModelRetrySettings:
    """在执行准备时固定模型连接重试次数和退避起点。"""

    max_retries: int
    delay_seconds: float
    trace_endpoint: str | None = None
    run_policies: RunPolicies = DEFAULT_RUN_POLICIES

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "ModelRetrySettings":
        """读取调用方提供的部署配置，供独立请求和 Run 使用。"""
        source = config if config is not None else get_config()
        return cls(
            source.AGENT_MODEL_CONNECTION_MAX_RETRIES,
            source.AGENT_MODEL_CONNECTION_RETRY_DELAY_SECONDS,
            trace_endpoint=str(source.GENAI_OTEL_TRACES_ENDPOINT) if source.GENAI_OTEL_TRACES_ENDPOINT else None,
            run_policies=configure_run_policies(source),
        )


class ModelRetryWindowExpired(TimeoutError):
    """平台限定的额外模型尝试窗口到期。"""


@dataclass(frozen=True)
class ModelFallback[ResultT]:
    """一次明确的备用模型调用及其目录身份。"""

    model_id: int
    provider_id: int | None
    invoke: Callable[[], Awaitable[ResultT]]


def _http_failure_details(error: Exception) -> tuple[int | None, Mapping[str, str], object]:
    """读取各供应商 SDK 的结构化状态、重试头及明确的额度错误码。"""
    response = getattr(error, "response", None)
    if isinstance(error, ClientError):
        metadata = error.response.get("ResponseMetadata") or {}
        headers = metadata.get("HTTPHeaders") or {}
        service_error = error.response.get("Error") or {}
        return metadata.get("HTTPStatusCode"), headers, service_error.get("Code")
    headers = getattr(response, "headers", None) or {}
    if isinstance(error, (OpenAIStatusError, AnthropicStatusError)):
        body = error.body
        status = error.status_code
    elif isinstance(error, GeminiAPIError):
        body = error.details
        status = error.code
    elif isinstance(error, (HttpStatusError, Http2StatusError)):
        body = None
        status = response.status_code
    elif any(base.__module__ == "google.api_core.exceptions" and base.__name__ == "GoogleAPICallError" for base in type(error).__mro__):
        body = None
        status = error.code
    else:
        return None, {}, None
    if isinstance(body, dict):
        body = body.get("error", body)
    return status, headers, body.get("code") if isinstance(body, dict) else None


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
        if isinstance(current, (OpenAIConnectionError, AnthropicConnectionError, HttpConnectError, Http2ConnectError, EndpointConnectionError)):
            return 0, None
        status, headers, code = _http_failure_details(current)
        if status is not None:
            if (
                status not in RETRYABLE_HTTP_STATUSES
                or headers.get("x-should-retry", "").lower() == "false"
                or code in ("insufficient_quota", "billing_hard_limit_reached", "ServiceQuotaExceededException")
            ):
                return None
            return retry_after_seconds(headers), int(status)
        if current.__cause__ is None:
            break
        current = current.__cause__
    return None


class ModelDataObserver(AsyncCallbackHandler):
    """只记录是否收到模型数据，不保存 Token、正文或工具参数。"""

    run_inline = True

    def __init__(self, record_response: Callable[[float], Awaitable[None]]) -> None:
        """为当前一次模型尝试创建独立的数据到达标记。"""
        self.received_data = False
        self.first_token_at: float | None = None
        self.record_response = record_response

    async def _received(self) -> None:
        """仅持久化第一个数据块的到达证据。"""
        if self.received_data:
            return
        self.received_data = True
        await self.record_response(asyncio.get_running_loop().time())

    async def on_llm_new_token(self, token: str, **kwargs: Any) -> None:
        """任意数据块到达后禁止重试，包括空正文的思考或工具参数块。"""
        if token and self.first_token_at is None:
            self.first_token_at = asyncio.get_running_loop().time()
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
    model_id: int | None = None,
    operation: UpstreamRetryOperation = UpstreamRetryOperation.CHAT,
    reported_usage: Callable[[ResultT], tuple[int | None, int | None, int | None]] | None = None,
    reported_cache_read: Callable[[ResultT], int | None] | None = None,
    estimated_input: int | None = None,
    settings: ModelRetrySettings | None = None,
    resolve_fallback: Callable[[], Awaitable[ModelFallback[ResultT] | None]] | None = None,
) -> ResultT:
    """在原时限与重试窗口内恢复短暂故障，每次尝试重新核对租约和预算。"""
    settings = settings if settings is not None else ModelRetrySettings.capture()
    attempt = 1
    loop = asyncio.get_running_loop()
    retry_until = loop.time() + MODEL_RETRY_WINDOW_SECONDS
    endpoint = settings.trace_endpoint
    telemetry_model = None
    if endpoint is not None:
        try:
            async with sessions() as db:
                chosen_model = model_id if model_id is not None else select(AgentRun.model_id).where(AgentRun.id == run_id).scalar_subquery()
                telemetry_model = (
                    await db.execute(
                        select(ModelCatalog.external_id, ProviderConnection.kind)
                        .join(ProviderConnection, ProviderConnection.id == ModelCatalog.provider_id)
                        .where(ModelCatalog.id == chosen_model),
                    )
                ).one_or_none()
        except SQLAlchemyError as exc:
            logger.warning("读取模型遥测目录失败 error_type={}", type(exc).__name__)

    async def record(event_type: RunEventType, attempt_sequence: int, trace: dict[str, int | str | None] | None = None) -> None:
        """用原租约追加证据，取消或租约失效时由运行状态结束活动阶段。"""
        async def write_event() -> None:
            """让事件事务先提交或回滚，再允许取消路径确认终态。"""
            try:
                async with sessions.begin() as db:
                    await append_model_attempt(db, run_id, lease_token, event_type, attempt_sequence, trace=trace)
            except RunConflictError:
                return
            except SQLAlchemyError as exc:
                logger.warning("模型尝试诊断写入失败 run_id={} event_type={} error_type={}", run_id, event_type, type(exc).__name__)

        writer = asyncio.create_task(write_event())
        try:
            await asyncio.shield(writer)
        except asyncio.CancelledError:
            await writer
            raise

    while True:
        async with _retry_deadline(retry_until if attempt > 1 else None):
            async with sessions.begin() as db:
                probe = await claim_recovery_probe(db, provider_id, operation) if provider_id is not None else None
                settlements = await reserve_model_call(
                    db, run_id, lease_token, estimated_input=estimated_input, policies=settings.run_policies,
                )
                trace = {
                    "operation": operation,
                    "model_id": model_id,
                }
                attempt_sequence = await append_model_attempt(db, run_id, lease_token, RunEventType.MODEL_ATTEMPT_STARTED, trace=trace)

            first_data_ms = None

            async def record_response(received_at: float, sequence: int = attempt_sequence) -> None:
                """相对于本次请求起点记录首份数据耗时。"""
                nonlocal first_data_ms
                first_data_ms = round((received_at - started) * 1000)
                await record(RunEventType.MODEL_ATTEMPT_RESPONDING, sequence, dict(first_data_ms=first_data_ms))

            observer = ModelDataObserver(record_response)
            inherited = ensure_config()
            callbacks = get_async_callback_manager_for_config(inherited).copy()
            callbacks.add_handler(observer, inherit=True)
            cooldown = None
            outcome: dict[str, int | str | None] = {
                "status": RunModelAttemptStatus.UNKNOWN,
            }
            started = loop.time()
            started_ns = time_ns() if endpoint is not None else 0
            try:
                with set_config_context(patch_config(inherited, callbacks=callbacks)) as context:
                    result = await asyncio.create_task(invoke(), context=context)
                total, input_tokens, output_tokens = reported_usage(result) if reported_usage else (None, None, None)
                outcome = {
                    "status": RunModelAttemptStatus.SUCCEEDED,
                    "total_tokens": total,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "cache_read_tokens": reported_cache_read(result) if reported_cache_read is not None else None,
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
                delay = max(hint, retry_delay_seconds(attempt, settings.delay_seconds))
                now = loop.time()
                retry_allowed = (
                    attempt <= settings.max_retries
                    and now + delay < retry_until
                    and (deadline is None or hint == 0 or now + delay < deadline)
                    and (probe is None or status is None)
                )
                if status is not None and (not retry_allowed or hint > 0):
                    cooldown = status, (max(4.0, delay) if not retry_allowed else hint)
                if not retry_allowed:
                    if resolve_fallback is None or (deadline is not None and now >= deadline):
                        raise
                    last_failure = exc
                    break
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
                if observer.first_token_at is not None:
                    outcome["first_token_ms"] = round((observer.first_token_at - started) * 1000)
                if endpoint is not None:
                    name, kind = telemetry_model or (None, None)
                    export_model_attempt(str(endpoint), run_id, attempt_sequence, operation, name, kind, started_ns, time_ns(), outcome, first_data_ms)
                await record(RunEventType.MODEL_ATTEMPT_FINISHED, attempt_sequence, outcome)
                if settlements and outcome["status"] == RunModelAttemptStatus.SUCCEEDED:
                    try:
                        async with sessions.begin() as db:
                            for settle in settlements:
                                await settle(db, total, input_tokens, output_tokens)
                    except SQLAlchemyError as exc:
                        logger.warning("模型额度结算失败，保留预留 run_id={} error_type={}", run_id, type(exc).__name__)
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

    assert resolve_fallback is not None
    fallback = await resolve_fallback()
    if fallback is None:
        raise last_failure
    return await invoke_model_with_connection_retry(
        fallback.invoke,
        sessions,
        run_id,
        lease_token,
        deadline=deadline,
        provider_id=fallback.provider_id,
        model_id=fallback.model_id,
        operation=operation,
        reported_usage=reported_usage,
        reported_cache_read=reported_cache_read,
        estimated_input=estimated_input,
        settings=replace(settings, max_retries=0),
    )
