# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 14:39:20
# @Author  : yangyuexiong
# @File    : session_settings.py

"""为提交预检固定工具 Schema 和上下文限制。"""

from dataclasses import dataclass

from app.core.config import BaseConfig, get_config
from app.core.enums import McpToolSchemaMode


@dataclass(frozen=True)
class SessionPreflightSettings:
    """保存首请求预检所需的部署设置。"""

    schema_mode: McpToolSchemaMode
    recursion_limit: int
    attachment_context_max_bytes: int

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "SessionPreflightSettings":
        """从 API 或 Worker 的部署配置取值。"""
        source = config if config is not None else get_config()
        return cls(source.MCP_TOOL_SCHEMA_MODE, source.RUNTIME_RECURSION_LIMIT, source.ATTACHMENT_CONTEXT_MAX_BYTES)
