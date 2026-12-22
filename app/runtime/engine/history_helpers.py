# @Time    : 2026-12-22 21:05:00
# @Author  : yangyuexiong
# @File    : history_helpers.py

import asyncio
from typing import Any

from app.core.enums import MessageRole
from app.models.sessions.session_message import SessionMessage
from app.runtime.engine.text_sanitizer import sanitize_llm_output_text

_TIMEOUT_ERROR_NAMES = frozenset(
    {
        "ModelTimeoutError",
        "APITimeoutError",
        "ReadTimeout",
        "ConnectTimeout",
        "PoolTimeout",
    }
)

_TRANSIENT_CONNECTION_ERROR_NAMES = frozenset(
    {
        "ModelConnectionError",
        "ModelTimeoutError",
        "APIConnectionError",
        "APITimeoutError",
        "RemoteProtocolError",
        "ConnectError",
        "ConnectTimeout",
        "ReadError",
        "WriteError",
        "ReadTimeout",
        "PoolTimeout",
        "EndOfStream",
        "ClosedResourceError",
    }
)

_FALLBACK_HTTP_STATUS_CODES = frozenset({401, 402, 403, 408, 429, 500, 502, 503, 504, 529})

_FALLBACK_ERROR_NAME_MARKERS = (
    "RateLimit",
    "Overloaded",
    "ServiceUnavailable",
    "InternalServer",
    "BadGateway",
    "GatewayTimeout",
    "ModelHTTPError",
    "APIStatusError",
    "AuthenticationError",
    "PermissionDenied",
    "Quota",
    "InsufficientBalance",
)


def _find_supplement_part(parts: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """提取 SessionMessage.parts_json 中的 context_supplement 元数据项。"""
    for item in parts or []:
        if isinstance(item, dict) and item.get("type") == "context_supplement":
            return item
    return None


def _is_timeout_error(exc: BaseException) -> bool:
    """判断异常或其根因链是否属于请求超时。"""
    cur: BaseException | None = exc
    seen: set[int] = set()
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        if isinstance(cur, TimeoutError) or type(cur).__name__ in _TIMEOUT_ERROR_NAMES:
            return True
        cur = cur.__cause__ or cur.__context__
        depth += 1
    return False


def _is_transient_connection_error(exc: BaseException) -> bool:
    """判断异常或其根因链是否属于瞬时网络连接/超时中断。"""
    cur: BaseException | None = exc
    seen: set[int] = set()
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        if isinstance(cur, (TimeoutError, ConnectionError)) or type(cur).__name__ in _TRANSIENT_CONNECTION_ERROR_NAMES:
            return True
        cur = cur.__cause__ or cur.__context__
        depth += 1
    return False


def _is_fallback_eligible_error(exc: BaseException) -> bool:
    """判断主模型异常是否适合自动切换至备用模型（排除用户取消与外部 MCP 连接故障）。"""
    if isinstance(exc, asyncio.CancelledError):
        return False
    if "client failed to connect" in str(exc).lower():
        return False
    if _is_transient_connection_error(exc) or _is_timeout_error(exc):
        return True
    cur: BaseException | None = exc
    seen: set[int] = set()
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        status_code = getattr(cur, "status_code", None)
        if isinstance(status_code, int) and status_code in _FALLBACK_HTTP_STATUS_CODES:
            return True
        cls_name = type(cur).__name__
        if any(marker in cls_name for marker in _FALLBACK_ERROR_NAME_MARKERS):
            return True
        cur = cur.__cause__ or cur.__context__
        depth += 1
    return False


def _summarize_fallback_reason(exc: BaseException) -> str:
    """提取面向用户与审计面板的简短模型降级原因说明。"""
    if isinstance(exc, ValueError) and "API Key" in str(exc):
        return "主模型未配置 API Key"
    if _is_timeout_error(exc):
        return "主模型请求超时"
    cur: BaseException | None = exc
    seen: set[int] = set()
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        status_code = getattr(cur, "status_code", None)
        if isinstance(status_code, int):
            if status_code == 429:
                return "HTTP 429 限流"
            if status_code in {401, 403}:
                return f"HTTP {status_code} 鉴权失败"
            if status_code == 402:
                return "HTTP 402 余额不足"
            if status_code >= 500:
                return f"HTTP {status_code} 上游服务异常"
            return f"HTTP {status_code} 请求失败"
        cur = cur.__cause__ or cur.__context__
        depth += 1
    if _is_transient_connection_error(exc):
        return "主模型上游连接中断"
    brief = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return brief[:120]


def _extract_error_details(exc: BaseException, snapshot: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """提取异常根因链并生成面向用户的可读错误消息与结构化诊断详情（不含密钥）。"""
    cur: BaseException | None = exc
    seen: set[int] = set()
    root_cause: BaseException = exc
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        root_cause = cur
        cur = cur.__cause__ or cur.__context__
        depth += 1

    model_cfg = snapshot.get("model") or {}
    cause_type = type(root_cause).__name__
    cause_msg = str(root_cause).strip()[:300]
    detail: dict[str, Any] = {
        "error_type": type(exc).__name__,
        "error_message": str(exc).strip()[:300],
        "cause_type": cause_type,
        "cause_message": cause_msg,
        "provider_code": model_cfg.get("provider_code"),
        "provider_type": model_cfg.get("provider_type"),
        "base_url": model_cfg.get("base_url"),
        "model_code": model_cfg.get("model_code"),
    }

    if "client failed to connect" in str(exc).lower():
        msg = f"外部 MCP 连接器连接失败（{cause_type}: {cause_msg}），请检查 MCP 端点网络配置后重试。"
        return msg[:500], detail

    if _is_transient_connection_error(exc):
        cause_hint = f"{cause_type}: {cause_msg}" if cause_msg and cause_msg != str(exc).strip() else cause_type
        base_url = model_cfg.get("base_url")
        endpoint_hint = f"（上游 {base_url}）" if base_url else ""
        msg = f"模型上游连接中断（{cause_hint}）{endpoint_hint}，请检查模型网关状态或点击「继续对话」重试。"
        return msg[:500], detail

    safe_msg = str(exc).strip()[:500] or "运行过程中发生异常，可重试或继续对话"
    return safe_msg, detail


def _build_pydantic_history(
    history_messages: list[SessionMessage],
    *,
    exclude_run_uid: str | None = None,
) -> list[Any]:
    """将历史会话消息规整为严格交替的 ModelRequest / ModelResponse，避免连续 user 消息或重复当前轮次输入。"""
    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

    if exclude_run_uid is not None:
        source_messages = [m for m in history_messages if not (m.role == MessageRole.USER and m.run_uid == exclude_run_uid)]
    else:
        skip_idx: int | None = None
        for idx in range(len(history_messages) - 1, -1, -1):
            role = history_messages[idx].role
            if role == MessageRole.USER:
                skip_idx = idx
                break
            if role == MessageRole.ASSISTANT:
                break
        if skip_idx is not None:
            source_messages = [m for i, m in enumerate(history_messages) if i != skip_idx]
        else:
            source_messages = list(history_messages[:-1])

    pydantic_history: list[Any] = []
    for m in source_messages:
        supp_part = _find_supplement_part(getattr(m, "parts_json", None))
        if supp_part and supp_part.get("status") == "cancelled":
            continue
        raw_content = m.content_text or ""
        content = sanitize_llm_output_text(raw_content).strip() if m.role == MessageRole.ASSISTANT else raw_content.strip()
        if not content:
            continue
        if m.role == MessageRole.USER:
            if pydantic_history and isinstance(pydantic_history[-1], ModelRequest):
                prev_part = pydantic_history[-1].parts[-1]
                if isinstance(prev_part, UserPromptPart) and isinstance(prev_part.content, str):
                    pydantic_history[-1] = ModelRequest(parts=[UserPromptPart(content=f"{prev_part.content}\n\n{content}")])
                    continue
            pydantic_history.append(ModelRequest(parts=[UserPromptPart(content=content)]))
        elif m.role == MessageRole.ASSISTANT:
            if pydantic_history and isinstance(pydantic_history[-1], ModelResponse):
                prev_part = pydantic_history[-1].parts[-1]
                if isinstance(prev_part, TextPart):
                    pydantic_history[-1] = ModelResponse(parts=[TextPart(content=f"{prev_part.content}\n\n{content}")])
                    continue
            pydantic_history.append(ModelResponse(parts=[TextPart(content=content)]))

    if pydantic_history and isinstance(pydantic_history[-1], ModelRequest):
        pydantic_history.append(ModelResponse(parts=[TextPart(content="（前次运行在生成回复时中断，请结合上下文继续处理用户的最新请求。）")]))
    return pydantic_history
