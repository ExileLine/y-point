# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 17:26:23
# @Author  : yangyuexiong
# @File    : otel_model_calls.py

"""可选导出单次模型尝试的 GenAI 遥测元数据。"""

from functools import lru_cache

from loguru import logger
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, StatusCode

from app.core.enums import ProviderKind, RunModelAttemptStatus, UpstreamRetryOperation

PROVIDER_NAMES = {
    ProviderKind.OPENAI: "openai",
    ProviderKind.AZURE_OPENAI: "azure.ai.openai",
    ProviderKind.ANTHROPIC: "anthropic",
    ProviderKind.BEDROCK: "aws.bedrock",
    ProviderKind.GEMINI: "gcp.gemini",
    ProviderKind.OLLAMA: "ollama",
    ProviderKind.OPENAI_COMPATIBLE: "openai_compatible",
}


@lru_cache(maxsize=1)
def model_tracer(endpoint: str):
    """使用应用专用的批量导出器和固定的资源属性，不修改全局 TracerProvider。"""
    provider = TracerProvider(resource=Resource({
        "service.name": "y-point",
    }))
    exporter = OTLPSpanExporter(endpoint=endpoint, timeout=3)
    provider.add_span_processor(BatchSpanProcessor(exporter, max_queue_size=1024, max_export_batch_size=128, schedule_delay_millis=1000))
    return provider.get_tracer("y-point.model_attempts")


def export_model_attempt(
    endpoint: str,
    run_id: str,
    sequence: int,
    operation: UpstreamRetryOperation,
    model_name: str | None,
    provider_kind: str | None,
    started_ns: int,
    finished_ns: int,
    outcome: dict,
    first_data_ms: int | None,
) -> None:
    """仅从固定字段生成 Span，导出异常保持在观测侧。"""
    try:
        status = outcome["status"]
        attributes = {
            "gen_ai.operation.name": "chat",
            "ypoint.run.id": run_id,
            "ypoint.attempt.sequence": sequence,
            "ypoint.attempt.operation": str(operation),
            "ypoint.attempt.status": str(status),
        }
        if model_name is not None:
            attributes["gen_ai.request.model"] = model_name
        if provider_kind in PROVIDER_NAMES:
            attributes["gen_ai.provider.name"] = PROVIDER_NAMES[provider_kind]
        for source, key in (
            ("input_tokens", "gen_ai.usage.input_tokens"),
            ("output_tokens", "gen_ai.usage.output_tokens"),
            ("cache_read_tokens", "gen_ai.usage.cache_read.input_tokens"),
        ):
            value = outcome.get(source)
            if type(value) is int and value >= 0:
                attributes[key] = value
        if first_data_ms is not None:
            attributes["ypoint.attempt.first_data_ms"] = first_data_ms
        if status in (RunModelAttemptStatus.FAILED, RunModelAttemptStatus.TIMED_OUT):
            upstream_status = outcome.get("upstream_status_code")
            attributes["error.type"] = str(upstream_status) if type(upstream_status) is int else str(outcome.get("failure_code") or status)
        name = f"chat {model_name}" if model_name else "chat"
        span = model_tracer(endpoint).start_span(name, context=Context(), kind=SpanKind.CLIENT, attributes=attributes, start_time=started_ns)
        if "error.type" in attributes:
            span.set_status(StatusCode.ERROR)
        span.end(end_time=finished_ns)
    except Exception as exc:
        logger.warning("模型遥测导出初始化或入队失败 error_type={}", type(exc).__name__)
