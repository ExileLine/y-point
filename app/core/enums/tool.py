# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:23:08
# @Author  : yangyuexiong
# @File    : tool.py

"""工具配置、风险、资源和执行结果。"""

from enum import StrEnum


class ToolKind(StrEnum):
    """工具执行来源。"""

    SCRIPT = "script"
    MCP = "mcp"


class ScriptLanguage(StrEnum):
    """沙箱支持的脚本语言。"""

    PYTHON = "python"
    BASH = "bash"


class SandboxJobKind(StrEnum):
    """需要 Worker 沙箱的操作类型。"""

    SCRIPT = "script"
    MCP_STDIO = "mcp_stdio"


class SandboxJobState(StrEnum):
    """沙箱任务的排队与执行状态。"""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ToolEffect(StrEnum):
    """工具的副作用类别。"""

    READ = "read"
    WRITE = "write"


class ToolApprovalMode(StrEnum):
    """MCP 所有者的审批默认或工具覆盖方式。"""

    INHERIT = "inherit"
    WRITES = "writes"
    ALWAYS = "always"
    NEVER = "never"


class ToolEffectSource(StrEnum):
    """MCP 读写判断的证据来源，未知不等于已证实写入。"""

    REMOTE_READ = "remote_read"
    REMOTE_WRITE = "remote_write"
    OWNER_READ = "owner_read"
    OWNER_WRITE = "owner_write"
    UNKNOWN = "unknown"
    LEGACY = "legacy"


class ToolCallability(StrEnum):
    """当前使用者基于配置和权限的可调用状态。"""

    DIRECT = "direct"
    APPROVAL_REQUIRED = "approval_required"
    BLOCKED = "blocked"


class ToolBlockReason(StrEnum):
    """工具元数据预检的稳定阻断原因。"""

    ACCESS_DENIED = "access_denied"
    DISABLED = "disabled"
    VERSION_UNAVAILABLE = "version_unavailable"
    UNVERIFIED = "unverified"
    CREDENTIALS_REVOKED = "credentials_revoked"
    OAUTH_REQUIRED = "oauth_required"
    CREDENTIALS_NOT_SHARED = "credentials_not_shared"
    CONNECTION_UNAVAILABLE = "connection_unavailable"
    CONNECTION_DISABLED = "connection_disabled"
    ENVIRONMENT_NOT_READY = "environment_not_ready"
    IDEMPOTENCY_UNVERIFIED = "idempotency_unverified"


class RecoveryPolicy(StrEnum):
    """工具执行后的恢复策略。"""

    SAFE = "safe"
    IDEMPOTENT = "idempotent"
    COMPENSATED = "compensated"
    MANUAL = "manual"


class ScriptResultCacheOutcome(StrEnum):
    """正式脚本结果缓存的诊断结果。"""

    HIT = "hit"
    MISS = "miss"
    INVALIDATED = "invalidated"
    UNAVAILABLE = "unavailable"


class ToolInvocationState(StrEnum):
    """用户工具调用的审计状态。"""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    UNKNOWN = "unknown"


class ToolFeedbackFailure(StrEnum):
    """工具可反馈给模型修正的输入问题，执行与审计状态分别判断。"""

    INVALID_ARGUMENTS = "invalid_tool_arguments"
    SCRIPT_INPUT_REJECTED = "script_input_rejected"
    GENERATED_ARTIFACT_UNAVAILABLE = "generated_artifact_unavailable"
    REMOTE_ERROR = "remote_error"


class ToolEnvironmentState(StrEnum):
    """用户脚本依赖环境的准备状态。"""

    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    BUILDING = "building"
    READY = "ready"
    FAILED = "failed"


class ToolEnvironmentFailure(StrEnum):
    """向所有者公开的脱敏环境准备失败类别。"""

    IMAGE_UNAVAILABLE = "image_unavailable"
    DEPENDENCIES_UNAVAILABLE = "dependencies_unavailable"
    DEPENDENCY_NETWORK_ERROR = "dependency_network_error"
    INSTALL_FAILED = "install_failed"
    BUILD_TIMEOUT = "build_timeout"
    SIZE_LIMIT = "size_limit"
    INVALID_ARTIFACT = "invalid_artifact"
    WORKER_INTERRUPTED = "worker_interrupted"
    CONFIGURATION_ERROR = "configuration_error"


class ToolLeaseKind(StrEnum):
    """工具执行及依赖准备的并发资源类别。"""

    CALL = "call"
    PREPARATION = "preparation"


class ToolResultDelivery(StrEnum):
    """已确认成功的工具结果交付状态。"""

    STORED = "stored"
    UNAVAILABLE = "unavailable"


class ToolResultScope(StrEnum):
    """已保存结果覆盖的输出范围。"""

    MCP_RESPONSE_REDACTED = "single_response_redacted"
    SCRIPT_OUTPUT = "single_script_output"
