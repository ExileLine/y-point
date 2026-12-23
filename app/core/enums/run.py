# @Time    : 2026-12-10 15:50:00
# @Author  : yangyuexiong
# @File    : run.py

from enum import StrEnum


class RunState(StrEnum):
    """运行实例生命周期状态枚举。"""

    QUEUED = "queued"
    RUNNING = "running"
    WAITING_RESUME = "waiting_resume"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class RunKind(StrEnum):
    """运行实例层级类型枚举。"""

    ROOT = "root"
    SUBAGENT = "subagent"


class RunTriggerType(StrEnum):
    """运行触发来源枚举。"""

    USER_MESSAGE = "user_message"
    RESUME = "resume"
    RETRY_CONTINUE = "retry_continue"
    SUBAGENT_DELEGATION = "subagent_delegation"
    SCHEDULED = "scheduled"
    WEBHOOK = "webhook"
    WORKSHOP = "workshop"
    PUBLISHED_APP = "published_app"


class PlanTaskState(StrEnum):
    """任务拆解项状态枚举。"""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class InterruptKind(StrEnum):
    """运行中断类型枚举。"""

    TOOL_APPROVAL = "tool_approval"
    USER_INPUT = "user_input"
    SUBAGENT_ESCALATION = "subagent_escalation"


class InterruptState(StrEnum):
    """中断处理状态枚举。"""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    RESOLVED = "resolved"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class RunFailureCode(StrEnum):
    """运行失败归因错误码枚举。"""

    LLM_ERROR = "llm_error"
    LLM_TIMEOUT = "llm_timeout"
    TOOL_ERROR = "tool_error"
    TOOL_TIMEOUT = "tool_timeout"
    SUBAGENT_FAILED = "subagent_failed"
    BUDGET_EXCEEDED = "budget_exceeded"
    MAX_DEPTH_EXCEEDED = "max_depth_exceeded"
    MAX_STEPS_EXCEEDED = "max_steps_exceeded"
    CANCELLED_BY_USER = "cancelled_by_user"
    INTERNAL_ERROR = "internal_error"


class RepairAction(StrEnum):
    """失败后历史消息修复动作枚举。"""

    SYNTHETIC_TOOL_ERROR = "synthetic_tool_error"
    ROLLBACK_INCOMPLETE_TURN = "rollback_incomplete_turn"
    MARK_PARTIAL_COMPLETED = "mark_partial_completed"
