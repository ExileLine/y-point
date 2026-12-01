# -*- coding: utf-8 -*-
# @Time    : 2026-11-23
# @Author  : Codex
# @File    : mcp_results.py

"""交付 MCP 成功响应的有界预览、私有快照和可校验的连续读取。"""

import json
import re

from app.core.config import get_config
from app.core.enums import ToolKind, ToolResultDelivery, ToolResultScope
from app.services.mcp_auth import assemble_headers
from app.services.tool_execution import CURRENT_TOOL_CALL_ID
from app.services.tool_results import deliver_large_result, dump_result


def redact_result(value, *, secrets=(), depth=0):
    """移除敏感字段和实际连接凭据，不将远端返回当作可信指令。"""
    if depth > 48:
        raise ValueError("MCP 结果结构过深")
    if isinstance(value, dict):
        return {
            redact_result(str(key), secrets=secrets, depth=depth + 1): "[已脱敏]"
            if re.search(r"authorization|cookie|password|secret|token|api.?key|headers", str(key), re.I)
            and str(key).lower().replace("_", "") not in {"nextpagetoken", "pagetoken", "paginationtoken"}
            else redact_result(item, secrets=secrets, depth=depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_result(item, secrets=secrets, depth=depth + 1) for item in value]
    if isinstance(value, str):
        for secret in sorted(set(filter(None, secrets)), key=len, reverse=True):
            value = value.replace(secret, "[已脱敏]")
        # TextContent 内可能是 JSON，仍按字段脱敏；非 JSON 错误文本不在成功结果通道保存。
        if value.lstrip().startswith(("{", "[")):
            try:
                return dump_result(redact_result(json.loads(value), secrets=secrets, depth=depth + 1))
            except (ValueError, RecursionError):
                return "[结构过深或无法安全解析的 JSON 文本已隐藏]"
        value = re.sub(r"(?im)^(authorization|proxy-authorization|cookie|set-cookie)\s*[:=].*$", r"\1=[已脱敏]", value)
        value = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [已脱敏]", value)
        value = re.sub(r"(?i)(authorization|cookie|password|api[_-]?key|access[_-]?token|secret)\s*[:=]\s*[^\s,;]+", r"\1=[已脱敏]", value)
        return value
    return value


async def deliver_mcp_result(response: dict, context, *, tool_name: str, config, credentials) -> str:
    """只接收成功响应；保存失败返回成功证据和交付限制，不重做远端写操作。"""
    limit = get_config().MCP_RESULT_PREVIEW_BYTES
    try:
        raw_bytes = len(dump_result(response).encode())
        from app.services.provider_credentials import decrypt_credentials

        key, sensitive_headers = decrypt_credentials(credentials)
        secrets = [key, *sensitive_headers.values()]
        if not isinstance(config, dict) or config.get("transport") != "stdio":
            secrets += list(assemble_headers(config if isinstance(config, dict) else {}, credentials, require_key=False).values())
        payload = redact_result(response, secrets=secrets)
        text = dump_result(payload)
    except Exception:
        return dump_result(
            {
                "operation_succeeded": True,
                "delivery": ToolResultDelivery.UNAVAILABLE,
                "notice": "远端已返回成功，但响应结构无法安全处理；请核实业务结果，不要重复写操作。",
            }
        )
    if raw_bytes <= limit and len(text.encode()) <= limit:
        return text
    metadata = {
        "tool_kind": ToolKind.MCP,
        "tool_name": tool_name,
        "call_id": CURRENT_TOOL_CALL_ID.get(),
        "received_bytes": raw_bytes,
        "scope": ToolResultScope.MCP_RESPONSE_REDACTED,
        "received_complete": True,
        "remote_dataset_complete": None,
        "redacted": payload != response,
        "top_level_content_blocks": len(payload.get("content", [])),
        "structured_collections": {key: len(value) for key, value in list((payload.get("structuredContent") or {}).items())[:16] if isinstance(value, list)}
        if isinstance(payload.get("structuredContent"), dict)
        else {},
    }
    return await deliver_large_result(
        payload,
        text.encode(),
        context,
        source=metadata,
        notice=(
            "这是单次远端成功响应的部分预览。未处理全部数据或没有远端聚合时，不能作全量结论；远端分页游标仍须按原工具契约继续查询。不要因展示受限重做写操作。"
        ),
    )
