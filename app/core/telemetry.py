# @Time    : 2026-12-12 18:24:00
# @Author  : yangyuexiong
# @File    : telemetry.py

"""轻量 OpenTelemetry / Langfuse 导出引导模块（默认关闭，零额外中间件与性能开销）。"""

import base64
from typing import Any

import httpx
from loguru import logger

from app.core.config import get_config

_TELEMETRY_STATE: dict[str, Any] = {
    "enabled": False,
    "active": False,
    "backend": "disabled",
    "service_name": "y-point",
    "endpoint": None,
    "note": "默认关闭（使用平台内置观测看板）；开启 OTEL_ENABLED=True 可无缝导出至 Langfuse / Arize Phoenix / 任意 OTLP 后端",
}


def resolve_otlp_export_config(conf: Any) -> dict[str, Any]:
    """根据配置推导生效的 OTLP Traces 端点与请求头（支持直接 OTLP 或 Langfuse 三件套）。"""
    service_name = str(getattr(conf, "OTEL_SERVICE_NAME", "y-point") or "y-point").strip()
    otlp_endpoint = str(getattr(conf, "OTEL_EXPORTER_OTLP_ENDPOINT", None) or "").strip()
    raw_headers = str(getattr(conf, "OTEL_EXPORTER_OTLP_HEADERS", None) or "").strip()

    headers: dict[str, str] = {}
    if raw_headers:
        for pair in raw_headers.split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                if k.strip():
                    headers[k.strip()] = v.strip()

    if otlp_endpoint:
        backend = "langfuse" if "langfuse" in otlp_endpoint.lower() else "otlp"
        return {
            "backend": backend,
            "service_name": service_name,
            "endpoint": otlp_endpoint,
            "headers": headers,
        }

    lf_host = str(getattr(conf, "LANGFUSE_HOST", None) or "").strip().rstrip("/")
    lf_pk = str(getattr(conf, "LANGFUSE_PUBLIC_KEY", None) or "").strip()
    lf_sk = str(getattr(conf, "LANGFUSE_SECRET_KEY", None) or "").strip()
    if lf_host and lf_pk and lf_sk:
        basic = base64.b64encode(f"{lf_pk}:{lf_sk}".encode("utf-8")).decode("ascii")
        headers.setdefault("Authorization", f"Basic {basic}")
        return {
            "backend": "langfuse",
            "service_name": service_name,
            "endpoint": f"{lf_host}/api/public/otel/v1/traces",
            "headers": headers,
        }

    return {
        "backend": "disabled",
        "service_name": service_name,
        "endpoint": None,
        "headers": {},
    }


def init_telemetry(conf: Any | None = None) -> dict[str, Any]:
    """按需初始化 PydanticAI 原生 OpenTelemetry 导出；默认关闭，缺失可选依赖时优雅降级。"""
    cfg = conf or get_config()
    enabled = bool(getattr(cfg, "OTEL_ENABLED", False))
    resolved = resolve_otlp_export_config(cfg)

    if not enabled:
        _TELEMETRY_STATE.update(
            {
                "enabled": False,
                "active": False,
                "backend": "disabled",
                "service_name": resolved["service_name"],
                "endpoint": None,
                "note": "默认关闭（使用平台内置观测看板）；配置 OTEL_ENABLED=True 即可导出至 OTLP / Langfuse",
            }
        )
        return dict(_TELEMETRY_STATE)

    endpoint = resolved.get("endpoint")
    if not endpoint:
        _TELEMETRY_STATE.update(
            {
                "enabled": True,
                "active": False,
                "backend": "unconfigured",
                "service_name": resolved["service_name"],
                "endpoint": None,
                "note": "已开启 OTEL_ENABLED，但未配置 OTEL_EXPORTER_OTLP_ENDPOINT 或 LANGFUSE_*",
            }
        )
        logger.warning("OTEL_ENABLED=True 但未配置 OTLP 端点或 Langfuse 凭据，已跳过导出初始化")
        return dict(_TELEMETRY_STATE)

    try:
        from opentelemetry import trace  # type: ignore[import-not-found]
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[import-not-found]
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace import TracerProvider  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace.export import BatchSpanProcessor  # type: ignore[import-not-found]
        from pydantic_ai import Agent

        resource = Resource.create({"service.name": resolved["service_name"]})
        provider = TracerProvider(resource=resource)
        exporter = OTLPSpanExporter(endpoint=endpoint, headers=resolved["headers"])
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        Agent.instrument_all()

        _TELEMETRY_STATE.update(
            {
                "enabled": True,
                "active": True,
                "backend": resolved["backend"],
                "service_name": resolved["service_name"],
                "endpoint": endpoint,
                "note": f"已激活 {resolved['backend'].upper()} OTLP 全链路 Trace 导出",
            }
        )
        logger.info(f">>> OpenTelemetry ({resolved['backend']}) 已激活: endpoint={endpoint}")
    except ImportError:
        _TELEMETRY_STATE.update(
            {
                "enabled": True,
                "active": False,
                "backend": resolved["backend"],
                "service_name": resolved["service_name"],
                "endpoint": endpoint,
                "note": "未安装可选依赖 opentelemetry-sdk / opentelemetry-exporter-otlp-proto-http，当前仅使用内置看板",
            }
        )
        logger.warning("OTEL_ENABLED=True 但未安装 opentelemetry-exporter-otlp-proto-http，已自动降级为内置观测")
    except Exception as exc:
        _TELEMETRY_STATE.update(
            {
                "enabled": True,
                "active": False,
                "backend": resolved["backend"],
                "service_name": resolved["service_name"],
                "endpoint": endpoint,
                "note": f"OTLP 初始化失败已降级：{type(exc).__name__}",
            }
        )
        logger.warning(f"OpenTelemetry 初始化异常已忽略: {type(exc).__name__}: {exc}")

    return dict(_TELEMETRY_STATE)


def get_telemetry_status() -> dict[str, Any]:
    """返回当前脱敏后的 OTLP / Langfuse 观测导出状态。"""
    return dict(_TELEMETRY_STATE)


async def export_feedback_score_if_enabled(
    *,
    run_uid: str | None,
    message_uid: str,
    rating: str,
    tags: list[str] | None = None,
    reason: str | None = None,
) -> None:
    """当开启 OTel 且配置了 Langfuse 三件套时，将用户点赞/点踩异步同步为 Langfuse Score（失败静默忽略）。"""
    conf = get_config()
    if not conf.OTEL_ENABLED or rating not in {"like", "dislike"}:
        return
    lf_host = str(conf.LANGFUSE_HOST or "").strip().rstrip("/")
    lf_pk = str(conf.LANGFUSE_PUBLIC_KEY or "").strip()
    lf_sk = str(conf.LANGFUSE_SECRET_KEY or "").strip()
    if not (lf_host and lf_pk and lf_sk and run_uid):
        return

    comment_parts = []
    if tags:
        comment_parts.append("标签：" + "、".join(tags))
    if reason:
        comment_parts.append(reason)
    payload = {
        "traceId": run_uid,
        "name": "user_feedback",
        "value": 1 if rating == "like" else 0,
        "comment": "；".join(comment_parts) or None,
        "dataType": "NUMERIC",
        "id": f"fb_{message_uid}",
    }
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            await client.post(
                f"{lf_host}/api/public/scores",
                auth=(lf_pk, lf_sk),
                json=payload,
            )
    except Exception as exc:
        logger.debug(f"同步 Langfuse Score 失败已忽略: {type(exc).__name__}: {exc}")
