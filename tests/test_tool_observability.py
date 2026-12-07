# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 14:25:01
# @Author  : yangyuexiong
# @File    : test_tool_observability.py

"""核对工具授权阶段的 SQL，并检验通用执行指标的 OTLP 载荷。"""

import asyncio
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from threading import Thread
from time import perf_counter

import pytest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from sqlalchemy import event

from app.core.enums import RunCallKind, ScriptResultCacheOutcome, ToolKind
from app.services.tools import tool_observability
from app.services.tools.tool_observability import measure_tool_execution, record_cache_outcome


def profile_cache_authorization(engine, monkeypatch, module):
    """记录隔离测试中每个固定工具准备阶段的 SELECT 次数及墙钟耗时。"""
    original = module.prepare_fixed_tool
    phases = []

    @asynccontextmanager
    async def measured(*args, **kwargs):
        """仅在固定工具准备期间收集 SQL，不计业务执行和交付。"""
        count = 0

        def count_selects(conn, cursor, statement, parameters, context, executemany):
            """统计本阶段实际发给数据库的 SELECT。"""
            nonlocal count
            count += statement.lstrip().upper().startswith("SELECT")

        event.listen(engine.sync_engine, "before_cursor_execute", count_selects)
        started = perf_counter()
        try:
            async with original(*args, **kwargs) as prepared:
                yield prepared
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", count_selects)
            phases.append((count, (perf_counter() - started) * 1000))

    monkeypatch.setattr(module, "prepare_fixed_tool", measured)
    return phases


def test_tool_metrics_export_histogram_without_payload(monkeypatch):
    """以真实 OTLP/HTTP 校验指标分组、桶计数与并发调用的缓存结果隔离。"""
    batches = Queue()
    providers = []
    provider_factory = tool_observability.MeterProvider

    def capture_provider(**kwargs):
        """保留本次测试的独立 Provider，以便立即刷新并回收。"""
        provider = provider_factory(shutdown_on_exit=False, **kwargs)
        providers.append(provider)
        return provider

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            """接收由真实导出器发送的 protobuf 直方图。"""
            assert self.path == "/v1/metrics"
            assert self.headers["Content-Type"] == "application/x-protobuf"
            batches.put(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    async def call(endpoint, kind, cache_outcome=None, *, skill_script=False):
        """模拟正式工具的异步调用边界，业务正文留在调用返回值。"""
        with measure_tool_execution(kind, RunCallKind.TOOL, endpoint=endpoint, skill_script=skill_script):
            if cache_outcome is not None:
                await asyncio.create_task(cache_read(cache_outcome))
            await asyncio.sleep(0.001)
            return "PRIVATE_TOOL_RESULT"

    async def cache_read(outcome):
        """从工具子任务写入外层观测上下文。"""
        await asyncio.sleep(0)
        record_cache_outcome(outcome)

    async def exercise(endpoint):
        """并发覆盖四类工具及全部缓存状态。"""
        await asyncio.gather(
            call(endpoint, ToolKind.SCRIPT, ScriptResultCacheOutcome.HIT),
            call(endpoint, ToolKind.SCRIPT, ScriptResultCacheOutcome.HIT),
            call(endpoint, ToolKind.SCRIPT, ScriptResultCacheOutcome.MISS),
            call(endpoint, ToolKind.SCRIPT, ScriptResultCacheOutcome.UNAVAILABLE),
            call(endpoint, ToolKind.SCRIPT, ScriptResultCacheOutcome.HIT, skill_script=True),
            call(endpoint, ToolKind.MCP, ScriptResultCacheOutcome.INVALIDATED),
            call(endpoint, None),
        )
        with pytest.raises(ValueError, match="PRIVATE_TOOL_ERROR"):
            with measure_tool_execution(ToolKind.MCP, RunCallKind.MCP, endpoint=endpoint):
                record_cache_outcome(ScriptResultCacheOutcome.MISS)
                raise ValueError("PRIVATE_TOOL_ERROR")

    monkeypatch.setattr(tool_observability, "MeterProvider", capture_provider)
    monkeypatch.setenv("OTEL_METRIC_EXPORT_INTERVAL", "60000")
    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(call(None, None))
            assert not providers and batches.empty()
            asyncio.run(exercise(f"http://127.0.0.1:{server.server_port}/v1/metrics"))
            (provider,) = providers
            assert provider.force_flush(timeout_millis=5000)
            payload = batches.get(timeout=5)
            assert b"PRIVATE_" not in payload
            request = ExportMetricsServiceRequest.FromString(payload)
            (metric,) = [metric for resource in request.resource_metrics for scope in resource.scope_metrics for metric in scope.metrics]
            assert metric.name == "ypoint.tool.execution.duration" and metric.unit == "ms"
            counts = {}
            for point in metric.histogram.data_points:
                attrs = {attribute.key: attribute.value.string_value for attribute in point.attributes}
                assert set(attrs) == {"tool.kind", "tool.cache.outcome"}
                assert point.count == sum(point.bucket_counts) and len(point.explicit_bounds) > 1
                assert point.sum > 0 and not point.exemplars
                counts[(attrs["tool.kind"], attrs["tool.cache.outcome"])] = point.count
            assert counts == {
                ("script", "hit"): 2,
                ("script", "miss"): 1,
                ("script", "unavailable"): 1,
                ("skill_script", "hit"): 1,
                ("mcp", "invalidated"): 1,
                ("mcp", "miss"): 1,
                ("builtin", "not_applicable"): 1,
            }
        finally:
            for provider in providers:
                provider.shutdown()
            tool_observability.tool_duration_histogram.cache_clear()
            server.shutdown()
            thread.join()
