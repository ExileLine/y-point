# -*- coding: utf-8 -*-
# @Time    : 2026-11-11 13:01:08
# @Author  : yangyuexiong
# @File    : test_model_connection_retry.py

"""使用真实本地 TCP 连接验证模型响应前恢复与流式中断边界。"""

import asyncio
import json
import os
import socket
import struct
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from threading import Thread

import pytest
import httpx
import httpx2
from anthropic import APIStatusError as AnthropicStatusError
from botocore.exceptions import ClientError
from google.genai.errors import APIError as GeminiAPIError
from openai import APIConnectionError, APIStatusError, APITimeoutError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from pydantic import HttpUrl
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_config
from app.core.enums import RunEventType, UpstreamRetryOperation
from app.models.identity.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.base import Base, shanghai_now
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.models.models.provider_retry_cooldown import ProviderRetryCooldown
from app.services.models.model_adapter import build_chat_model
from app.services.models.model_connection_retry import ModelFallback, invoke_model_with_connection_retry, model_retry_hint
from app.services.models.provider_retry_cooldown import UpstreamCoolingDown
from app.services.runs.run_manager import claim_run, create_run, replay_events


@pytest.mark.parametrize("provider", ["openai", "anthropic", "httpx", "httpx2", "bedrock", "gemini", "google-api-core"])
def test_model_retry_classifies_supplier_status(provider: str) -> None:
    """各 SDK 用真实异常对象验证暂时性错误与永久失败的界限。"""

    def status_error(status: int) -> Exception:
        """构造供应商已解析的 HTTP 错误，无需调用外部服务。"""
        if provider == "bedrock":
            return ClientError(
                {
                    "ResponseMetadata": {
                        "HTTPStatusCode": status,
                        "HTTPHeaders": {
                            "retry-after": "2",
                        },
                    },
                    "Error": {
                        "Code": "ThrottlingException" if status == 429 else "AccessDeniedException",
                    },
                },
                "ConverseStream",
            )
        if provider == "google-api-core":
            exceptions = pytest.importorskip("google.api_core.exceptions")
            return (exceptions.TooManyRequests if status == 429 else exceptions.Forbidden)("验证")
        client = httpx2 if provider in ("openai", "httpx2") else httpx
        request = client.Request("POST", "https://fixture.invalid")
        headers = {
            "retry-after": "2",
        }
        response = client.Response(status, request=request, headers=headers)
        if provider == "openai":
            return APIStatusError("验证", response=response, body=None)
        if provider == "anthropic":
            return AnthropicStatusError("验证", response=response, body=None)
        if provider == "gemini":
            return GeminiAPIError(status, {}, response)
        return client.HTTPStatusError("验证", request=request, response=response)

    assert model_retry_hint(status_error(429)) == (0 if provider == "google-api-core" else 2, 429)
    assert model_retry_hint(status_error(403)) is None


@pytest.mark.parametrize("failure_phase", ["before_headers", "empty_chunk", "text_chunk", "429", "503", "401", "403", "long_retry_after", "fallback"])
def test_sdk_tcp_reset_retry_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_phase: str) -> None:
    """让真实 SDK 遇到 TCP reset，确认仅响应前断连重试且逐次计数，部分流不会重发。"""
    monkeypatch.setattr(get_config(), "AGENT_MODEL_CONNECTION_MAX_RETRIES", 1)
    monkeypatch.setattr(get_config(), "AGENT_MODEL_CONNECTION_RETRY_DELAY_SECONDS", 0)

    async def exercise() -> None:
        """在本地 HTTP 服务注入实际断连，不使用外部模型或认证信息。"""
        requests = []
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sdk-reset.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            """首次请求按阶段复位连接，后续请求返回符合协议的完整 SSE 回复。"""
            try:
                headers = (await reader.readuntil(b"\r\n\r\n")).decode("latin1")
                length = next(int(line.split(":", 1)[1]) for line in headers.split("\r\n") if line.lower().startswith("content-length:"))
                body = json.loads(await reader.readexactly(length))
                assert body["stream"] is True
                requests.append(1)
                should_fail = (
                    len(requests) == 1 and failure_phase in {"429", "503", "401", "403", "long_retry_after"}
                    or len(requests) < 3 and failure_phase == "fallback"
                )
                if should_fail:
                    status = {
                        "long_retry_after": 429,
                        "fallback": 503,
                    }.get(failure_phase)
                    if status is None:
                        status = int(failure_phase)
                    payload = b'{"error":{"message":"local fault"}}'
                    retry_after = 3600 if failure_phase == "long_retry_after" else 0
                    writer.write(
                        f"HTTP/1.1 {status} Error\r\nContent-Type: application/json\r\n"
                        f"Content-Length: {len(payload)}\r\nRetry-After: {retry_after}\r\nConnection: close\r\n\r\n".encode()
                        + payload,
                    )
                    await writer.drain()
                    return
                if len(requests) == 1 and failure_phase == "before_headers":
                    writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    writer.transport.abort()
                    return
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
                chunk = {
                    "id": "chatcmpl-local-reset",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "local-model",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "role": "assistant",
                                "content": "" if failure_phase == "empty_chunk" and len(requests) == 1 else "OK",
                            },
                            "finish_reason": None,
                        },
                    ],
                }
                writer.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                await writer.drain()
                if len(requests) == 1 and failure_phase in {"empty_chunk", "text_chunk"}:
                    await asyncio.sleep(0.02)
                    writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    writer.transport.abort()
                    return
                chunk["choices"][0]["delta"] = {}
                chunk["choices"][0]["finish_reason"] = "stop"
                writer.write(b"data: " + json.dumps(chunk).encode() + b"\n\ndata: [DONE]\n\n")
                await writer.drain()
            finally:
                writer.close()
                with suppress(ConnectionError):
                    await writer.wait_closed()

        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                db.add(Admin(id=1, username="local-reset-owner", password="unused", role="user"))
                run = await create_run(db, 1)
                run = await claim_run(db, run.id)
            async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                simulation = os.environ.get("IT02_MODEL_SIMULATION_URL") if failure_phase == "429" else None
                if simulation is not None:
                    assert simulation.startswith("http://127.0.0.1:")
                provider = ProviderConnection(
                    id=1,
                    kind="openai_compatible",
                    base_url=simulation or f"http://127.0.0.1:{port}/v1",
                    timeout_seconds=2,
                    status=1,
                    is_deleted=0,
                )
                catalog = ModelCatalog(id=1, provider_id=1, external_id="local-model", status=1, is_deleted=0)
                model = build_chat_model(catalog, provider, max_output_tokens=64)

                async def invoke():
                    """由正式适配器发出真实流式 HTTP 请求。"""
                    return await model.ainvoke("只回复 OK", stream=True)

                fallback_resolutions = []

                async def resolve_fallback():
                    """只在允许降级时返回代表另一目录模型的正式 SDK 请求。"""
                    fallback_resolutions.append(True)
                    return ModelFallback(2, None, invoke)

                async def call():
                    """使用同一个运行租约发起主模型和备用模型请求。"""
                    return await invoke_model_with_connection_retry(
                        invoke,
                        sessions,
                        run.id,
                        run.lease_token,
                        model_id=1,
                        resolve_fallback=resolve_fallback if failure_phase != "long_retry_after" else None,
                    )

                try:
                    async with asyncio.timeout(5):
                        if failure_phase in {"before_headers", "429", "503", "fallback"}:
                            result = await call()
                            assert result.content == "OK"
                        elif failure_phase in {"empty_chunk", "text_chunk"}:
                            with pytest.raises((httpx2.ReadError, httpx2.RemoteProtocolError, APIConnectionError)) as error:
                                await call()
                            assert not isinstance(error.value, APITimeoutError)
                        else:
                            with pytest.raises(APIStatusError):
                                await call()
                finally:
                    await model.async_client._client.close()
            expected = 3 if failure_phase == "fallback" else 2 if failure_phase in {"before_headers", "429", "503"} else 1
            assert fallback_resolutions == ([True] if failure_phase == "fallback" else [])
            if simulation is None:
                assert len(requests) == expected
            async with sessions() as db:
                saved = await db.get(AgentRun, run.id)
                assert saved.model_call_count == expected
                events = [event for event in await replay_events(db, run.id, 1) if event.event_type.startswith("model_attempt_")]
                assert [event.event_type for event in events] == [
                    *([RunEventType.MODEL_ATTEMPT_STARTED, RunEventType.MODEL_ATTEMPT_FINISHED] * (expected - 1)),
                    RunEventType.MODEL_ATTEMPT_STARTED,
                    *([] if failure_phase in {"401", "403", "long_retry_after"} else [RunEventType.MODEL_ATTEMPT_RESPONDING]),
                    RunEventType.MODEL_ATTEMPT_FINISHED,
                ]
                started = next(event for event in reversed(events) if event.event_type == RunEventType.MODEL_ATTEMPT_STARTED)
                assert events[-1].details["attempt_sequence"] == started.sequence
                assert started.details["trace"]["model_id"] == (2 if failure_phase == "fallback" else 1)
                if events[-2].event_type == RunEventType.MODEL_ATTEMPT_RESPONDING:
                    responding = events[-2].details
                    assert responding["attempt_sequence"] == started.sequence
                    assert 0 <= responding["trace"]["first_data_ms"] <= events[-1].details["trace"]["elapsed_ms"]
                    if failure_phase == "empty_chunk":
                        assert "first_token_ms" not in events[-1].details["trace"]
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_cooldown_isolated_admission_and_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验供应商连接和操作独立、冷却期零发送、到期仅一个探测及正常恢复。"""
    import httpx

    monkeypatch.setattr(get_config(), "AGENT_MODEL_CONNECTION_MAX_RETRIES", 1)

    async def exercise() -> None:
        """从同一数据库的不同会话模拟多个 worker 竞争恢复探测。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cooldown.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        requests = []
        probe_entered = asyncio.Event()
        probe_release = asyncio.Event()

        async def reject():
            """模拟明确限流，且供应商提示超出本轮可等待的时间。"""
            requests.append("429")
            response = httpx.Response(429, headers={"Retry-After": "7"}, request=httpx.Request("POST", "http://local.invalid"))
            raise APIStatusError("rate limited", response=response, body=None)

        async def recover():
            """模拟通过实际调用入口成功获得响应。"""
            requests.append("200")
            return "OK"

        async def probe():
            """持有第一个恢复请求并等待另一请求尝试领取。"""
            probe_entered.set()
            await probe_release.wait()
            return await recover()

        async def send(invoke, provider_id=1, operation=UpstreamRetryOperation.CHAT):
            """模拟独立 Run，冷却未放行时不增加模型尝试次数。"""
            async with sessions.begin() as db:
                run = await create_run(db, 1)
                run = await claim_run(db, run.id)
            try:
                return await invoke_model_with_connection_retry(
                    invoke,
                    sessions,
                    run.id,
                    run.lease_token,
                    provider_id=provider_id,
                    operation=operation,
                    deadline=asyncio.get_running_loop().time() + 2,
                )
            except UpstreamCoolingDown:
                async with sessions() as db:
                    assert (await db.get(AgentRun, run.id)).model_call_count == 0
                raise

        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                db.add(Admin(id=1, username="cooldown-owner", password="unused", role="user"))
            with pytest.raises(APIStatusError):
                await send(reject)
            with pytest.raises(UpstreamCoolingDown):
                await send(recover)
            assert requests == ["429"]
            assert await send(recover, provider_id=2) == "OK"
            assert await send(recover, operation=UpstreamRetryOperation.SUMMARY) == "OK"
            assert await send(recover, operation=UpstreamRetryOperation.KNOWLEDGE_EMBEDDING) == "OK"
            async with sessions.begin() as db:
                row = await db.get(ProviderRetryCooldown, (1, UpstreamRetryOperation.CHAT))
                row.blocked_until = shanghai_now(naive=True) - timedelta(seconds=1)
            async with asyncio.TaskGroup() as tasks:
                recovered = tasks.create_task(send(probe))
                try:
                    await asyncio.wait_for(probe_entered.wait(), timeout=2)
                    with pytest.raises(UpstreamCoolingDown):
                        await send(recover)
                finally:
                    probe_release.set()
            assert recovered.result() == "OK"
            assert await send(recover) == "OK"
            assert requests == ["429", "200", "200", "200", "200", "200"]
        finally:
            await engine.dispose()

    asyncio.run(exercise())



def test_genai_otlp_records_only_attempt_metadata(tmp_path, monkeypatch):
    """从实际模型尝试路径收取 OTLP 数据，验证错误和用量字段及正文隔离。"""
    batches = Queue()

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            """接收 OTLP protobuf，保存原始载荷供测试核对。"""
            assert self.path == "/v1/traces"
            assert self.headers["Content-Type"] == "application/x-protobuf"
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            batches.put(payload)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    async def exercise():
        """使用隔离 SQLite Run 连续记录成功和失败尝试。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'otlp.db'}")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with sessions.begin() as db:
                db.add(ProviderConnection(id=1, name="测试", name_key="otel", creator_id=1, kind="openai", base_url="https://provider.invalid"))
                db.add(ModelCatalog(id=1, provider_id=1, external_id="metadata-model", display_name="测试模型", creator_id=1))
                run = await create_run(db, owner_id=1, model_id=1, input_text="PRIVATE_REQUEST_MARKER")
                claimed = await claim_run(db, run.id)
                run_id, lease = run.id, claimed.lease_token

            async def success():
                """返回仅留在主应用的正文。"""
                return "PRIVATE_RESPONSE_MARKER"

            async def failure():
                """触发一条失败遥测，不携带上游错误正文。"""
                raise ValueError("PRIVATE_FAILURE_MARKER")

            assert await invoke_model_with_connection_retry(
                success, sessions, run_id, lease, reported_usage=lambda _: (7, 5, 2),
            ) == "PRIVATE_RESPONSE_MARKER"
            with pytest.raises(ValueError, match="PRIVATE_FAILURE_MARKER"):
                await invoke_model_with_connection_retry(failure, sessions, run_id, lease)
            return run_id
        finally:
            await engine.dispose()

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        monkeypatch.setattr(get_config(), "GENAI_OTEL_TRACES_ENDPOINT", HttpUrl(f"http://127.0.0.1:{server.server_port}/v1/traces"))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            run_id = asyncio.run(exercise())
            spans = []
            while len(spans) < 2:
                payload = batches.get(timeout=6)
                assert b"PRIVATE_" not in payload
                request = ExportTraceServiceRequest.FromString(payload)
                spans.extend(span for resource in request.resource_spans for scope in resource.scope_spans for span in scope.spans)
            assert [span.name for span in spans] == ["chat metadata-model", "chat metadata-model"]
            success, failure = ({attr.key: attr.value for attr in span.attributes} for span in spans)
            assert success["ypoint.run.id"].string_value == run_id and success["gen_ai.operation.name"].string_value == "chat"
            assert success["gen_ai.provider.name"].string_value == "openai"
            assert success["gen_ai.request.model"].string_value == "metadata-model"
            assert success["gen_ai.usage.input_tokens"].int_value == 5 and success["gen_ai.usage.output_tokens"].int_value == 2
            assert failure["error.type"].string_value
            assert not spans[0].events and not spans[1].events
        finally:
            server.shutdown()
            thread.join()
