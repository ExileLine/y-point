# @Time    : 2026-12-10 15:50:00
# @Author  : yangyuexiong
# @File    : session.py

from enum import StrEnum


class SessionState(StrEnum):
    """会话生命周期状态枚举。"""

    ACTIVE = "active"
    ARCHIVED = "archived"


class MessageRole(StrEnum):
    """消息角色枚举。"""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class MessageState(StrEnum):
    """消息完整性状态枚举。"""

    STREAMING = "streaming"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    REPAIRED = "repaired"


class MessageVisibility(StrEnum):
    """消息可见性边界枚举。"""

    PUBLIC = "public"
    INTERNAL = "internal"
