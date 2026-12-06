# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:23:08
# @Author  : yangyuexiong
# @File    : session.py

"""会话提交、角色和审批配置。"""

from enum import StrEnum


class SessionApprovalScope(StrEnum):
    """一次审批决定附带的会话放行范围。"""

    ONCE = "once"
    TOOL = "tool"
    ALL = "all"


class SessionApprovalMode(StrEnum):
    """会话内已确认工具集合的放行方式。"""

    ASK = "ask"
    ALLOW_TOOLS = "allow_tools"
    ALLOW_ALL = "allow_all"


class MessageRole(StrEnum):
    """平台持久化的会话消息角色。"""

    USER = "user"
    ASSISTANT = "assistant"


class SessionSubmissionReason(StrEnum):
    """会话提交在幂等校验和并发写入时的冲突原因。"""

    REQUEST_CONFLICT = "request_conflict"
    SUBMISSION_CONFLICT = "submission_conflict"


class AgUiConflictReason(StrEnum):
    """AG-UI 协议输入与服务器公开历史的冲突原因。"""

    PROTOCOL_INPUT = "protocol_input"
    HISTORY_MISMATCH = "history_mismatch"
    MESSAGE_ID_CONFLICT = "message_id_conflict"


class SessionModelReason(StrEnum):
    """会话模型选择失败的机器可读原因。"""

    UNAVAILABLE = "model_unavailable"
    CAPABILITY = "model_capability_mismatch"
    CONTEXT = "model_context_insufficient"
    PRICING = "model_pricing_missing"
    BUSY = "session_busy"
    ARCHIVED = "session_archived"
    VERSION = "session_version_changed"
    SELECTION = "session_model_changed"
    THINKING = "model_thinking_mode_unsupported"
    OUTPUT = "model_output_limit_required"
