# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 14:22:46
# @Author  : yangyuexiong
# @File    : tool_observability.py

"""在正式工具执行入口记录耗时，并按部署配置导出 OTLP 指标。"""

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from time import perf_counter_ns

from loguru import logger
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics import AlwaysOffExemplarFilter, MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

from app.core.enums import ScriptResultCacheOutcome, ToolKind


@dataclass(slots=True)
class ToolExecutionObservation:
    """保存本次调用的最终缓存结果，供执行入口与异步工具共享。"""

    cache_outcome: ScriptResultCacheOutcome | None = None


CURRENT_TOOL_EXECUTION: ContextVar[ToolExecutionObservation | None] = ContextVar("current_tool_execution", default=None)


def record_cache_outcome(outcome: ScriptResultCacheOutcome) -> None:
    """为当前工具调用记录缓存结果，独立直调时不产生采样。"""
    observation = CURRENT_TOOL_EXECUTION.get()
    if observation is not None:
        observation.cache_outcome = outcome


@lru_cache(maxsize=1)
def tool_duration_histogram(endpoint: str):
    """按进程复用独立的指标导出器，在后台批量发送并关闭 exemplars。"""
    exporter = OTLPMetricExporter(endpoint=endpoint, timeout=3)
    reader = PeriodicExportingMetricReader(exporter)
    provider = MeterProvider(
        resource=Resource({"service.name": "y-point"}),
        metric_readers=[reader],
        exemplar_filter=AlwaysOffExemplarFilter(),
    )
    return provider.get_meter("y-point.tool_execution").create_histogram(
        "ypoint.tool.execution.duration",
        unit="ms",
        description="Tool execution duration after admission, including authorization and delivery",
        explicit_bucket_boundaries_advisory=(1, 2, 5, 10, 25, 50, 75, 100, 250, 500, 1000, 2500, 5000, 10000, 30000, 60000),
    )


@contextmanager
def measure_tool_execution(kind: ToolKind | None, call_kind: str, *, skill_script: bool = False, endpoint: str | None = None) -> Iterator[None]:
    """记录工具类别、缓存结果和耗时，且不采集调用入参或返回值。"""
    category = "builtin"
    if kind in (ToolKind.SCRIPT, ToolKind.MCP):
        category = "skill_script" if skill_script and kind == ToolKind.SCRIPT else str(kind)
    observation = ToolExecutionObservation()
    token = CURRENT_TOOL_EXECUTION.set(observation)
    started_ns = perf_counter_ns()
    outcome = "returned"
    try:
        yield
    except BaseException as exc:
        outcome = type(exc).__name__
        raise
    finally:
        duration_ms = (perf_counter_ns() - started_ns) / 1_000_000
        CURRENT_TOOL_EXECUTION.reset(token)
        cache_outcome = str(observation.cache_outcome or "not_applicable")
        with suppress(Exception):
            logger.debug(
                "tool_execution kind={} call_kind={} outcome={} cache_outcome={} duration_ms={:.3f}",
                category,
                call_kind,
                outcome,
                cache_outcome,
                duration_ms,
            )
        if endpoint is not None:
            try:
                tool_duration_histogram(endpoint).record(duration_ms, {"tool.kind": category, "tool.cache.outcome": cache_outcome})
            except Exception as exc:
                with suppress(Exception):
                    logger.warning("工具遥测导出初始化或记录失败 error_type={}", type(exc).__name__)
