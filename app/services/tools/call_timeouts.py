# -*- coding: utf-8 -*-
# @Time    : 2026-11-09 21:56:41
# @Author  : yangyuexiong
# @File    : call_timeouts.py

"""统一 Agent 单次工具预算与部署分类时限的合成规则。"""

from dataclasses import dataclass

from app.core.config import BaseConfig, get_config
from app.core.enums import ToolKind
from app.services.tools.tool_resources import ToolStorageSettings


@dataclass(frozen=True, kw_only=True)
class ToolTimeouts:
    """固定执行期间按工具类别应用的平台时限。"""

    mcp_seconds: int
    script_seconds: int
    knowledge_seconds: int

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "ToolTimeouts":
        """从执行准备阶段的配置复制各类时限。"""
        source = config if config is not None else get_config()
        return cls(
            mcp_seconds=source.MCP_CALL_TIMEOUT_SECONDS,
            script_seconds=source.SCRIPT_EXECUTION_TIMEOUT_SECONDS,
            knowledge_seconds=source.KNOWLEDGE_SEARCH_TIMEOUT_SECONDS,
        )

    def effective(self, agent_timeout: int, *, kind: ToolKind | None = None, knowledge: bool = False) -> int:
        """按 Agent 时限和工具类别上限中较小的值执行。"""
        if kind == ToolKind.MCP:
            return min(agent_timeout, self.mcp_seconds)
        if kind == ToolKind.SCRIPT:
            return min(agent_timeout, self.script_seconds)
        if knowledge:
            return min(agent_timeout, self.knowledge_seconds)
        return agent_timeout


@dataclass(frozen=True, kw_only=True)
class McpTransportLimits:
    """固定一段运行的 MCP 建连、累计接收和远端目录容量。"""

    connect_seconds: int
    response_bytes: int
    discovery_tools: int
    discovery_bytes: int
    storage: ToolStorageSettings | None = None

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "McpTransportLimits":
        """从运行准备阶段复制传输时限及容量。"""
        source = config if config is not None else get_config()
        return cls(
            connect_seconds=source.MCP_CONNECT_TIMEOUT_SECONDS,
            response_bytes=source.MCP_RESPONSE_MAX_BYTES,
            discovery_tools=source.MCP_DISCOVERY_MAX_TOOLS,
            discovery_bytes=source.MCP_DISCOVERY_MAX_BYTES,
            storage=ToolStorageSettings.capture(source),
        )
