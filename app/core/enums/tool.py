# @Time    : 2026-12-10 15:50:00
# @Author  : yangyuexiong
# @File    : tool.py

from enum import StrEnum


class ToolSourceType(StrEnum):
    """工具来源分类枚举。"""

    BUILTIN_HARNESS = "builtin_harness"
    CUSTOM_TOOL = "custom_tool"
    MCP_SERVER = "mcp_server"
    KNOWLEDGE_BASE = "knowledge_base"
    SKILL = "skill"
    SUBAGENT = "subagent"


class ToolInvocationState(StrEnum):
    """工具调用执行状态枚举。"""

    PENDING = "pending"
    WAITING_APPROVAL = "waiting_approval"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    REJECTED = "rejected"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class ToolExecutionType(StrEnum):
    """工具底层执行机制枚举。"""

    PYTHON_BUILTIN = "python_builtin"
    HTTP_WEBHOOK = "http_webhook"
    PYTHON_SCRIPT = "python_script"
    SHELL_SCRIPT = "shell_script"
    MCP_DISCOVERED = "mcp_discovered"
    SUBAGENT_DELEGATE = "subagent_delegate"
    KB_RETRIEVAL = "kb_retrieval"
    SKILL_LOADER = "skill_loader"


class ToolRiskLevel(StrEnum):
    """工具操作风险等级枚举。"""

    READ_ONLY = "read_only"
    WRITE_SAFE = "write_safe"
    WRITE_DESTRUCTIVE = "write_destructive"
    EXTERNAL_SIDE_EFFECT = "external_side_effect"


class ToolCallability(StrEnum):
    """工具可调用性状态枚举。"""

    CALLABLE = "callable"
    REQUIRES_APPROVAL = "requires_approval"
    DISABLED = "disabled"
    MISCONFIGURED = "misconfigured"


class McpTransportType(StrEnum):
    """MCP Server 传输协议类型枚举。"""

    STREAMABLE_HTTP = "streamable_http"
    SSE = "sse"
    STDIO = "stdio"


class McpAuthType(StrEnum):
    """MCP Server 鉴权方式枚举。"""

    NONE = "none"
    BEARER_TOKEN = "bearer_token"
    API_KEY_HEADER = "api_key_header"
    CUSTOM_HEADERS = "custom_headers"


class McpHealthState(StrEnum):
    """MCP Server 连通性健康状态枚举。"""

    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNREACHABLE = "unreachable"
