# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:23:08
# @Author  : yangyuexiong
# @File    : mcp.py

"""MCP 连接、授权约束及同步。"""

from enum import StrEnum


class McpTransport(StrEnum):
    """平台支持的 MCP 标准传输。"""

    STREAMABLE_HTTP = "streamable_http"
    STDIO = "stdio"


class McpAuthType(StrEnum):
    """HTTP MCP 鉴权方式。"""

    NONE = "none"
    BEARER = "bearer"
    API_KEY = "api_key"
    OAUTH = "oauth"


class McpSyncState(StrEnum):
    """远端发现相对本地发布版本的变化。"""

    ADDED = "added"
    CHANGED = "changed"
    REMOVED = "removed"
    UNCHANGED = "unchanged"


class McpSyncAction(StrEnum):
    """用户确认后的工具同步动作。"""

    PUBLISH = "publish"
    DISABLE = "disable"


class McpOperationKind(StrEnum):
    """幂等操作回执的命名空间。"""

    CONNECTION_SYNC = "connection_sync"
    AGENT_UPGRADE = "agent_upgrade"


class McpOperationStatus(StrEnum):
    """MCP 批量操作中单项确认的结果。"""

    PUBLISHED = "published"
    DISABLED = "disabled"
    FAILED = "failed"
    UPGRADED = "upgraded"


class McpApprovalConstraint(StrEnum):
    """不可被会话放行覆盖的 MCP 审批约束。"""

    UNTRUSTED_TOOL = "untrusted_shared_tool"
    UNTRUSTED_READ = "untrusted_read_declaration"
    CALLER = "caller_requires_approval"
    DEPLOYMENT = "deployment_requires_approval"


class McpToolSchemaMode(StrEnum):
    """MCP Schema 的模型暴露方式；动态模式仍使用普通函数调用。"""

    STATIC = "static"
    DYNAMIC = "dynamic"
