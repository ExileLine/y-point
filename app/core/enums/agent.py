# @Time    : 2026-12-10 17:30:00
# @Author  : yangyuexiong
# @File    : agent.py

from enum import StrEnum


class ThinkingMode(StrEnum):
    """思考模式控制策略枚举。"""

    DISABLED = "disabled"
    AUTO = "auto"
    ENABLED = "enabled"


class SubagentExecutionMode(StrEnum):
    """子 Agent 委派执行模式枚举。"""

    SYNC = "sync"
    ASYNC_PARALLEL = "async_parallel"


class AgentVisibility(StrEnum):
    """Agent 可见范围枚举。"""

    PRIVATE = "private"
    WORKSPACE = "workspace"
    PUBLIC = "public"


class PromptMergeStrategy(StrEnum):
    """用户系统指令与内置 Harness 协作指令的合并策略枚举。"""

    APPEND_HARNESS = "append_harness"
    PREPEND_HARNESS = "prepend_harness"


class ApprovalPolicy(StrEnum):
    """Agent 级工具审批策略枚举。"""

    NEVER = "never"
    ON_RISKY_TOOLS = "on_risky_tools"
    ALWAYS = "always"
