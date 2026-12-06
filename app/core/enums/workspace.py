# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:23:08
# @Author  : yangyuexiong
# @File    : workspace.py

"""工作区路由、协作和交付。"""

from enum import StrEnum


class WorkspaceMode(StrEnum):
    """主对话按消息语义安排执行者的模式。"""

    AUTO = "auto"
    COLLABORATE = "collaborate"
    MANUAL = "manual"


class WorkspaceExecution(StrEnum):
    """同一轮分工的执行关系。"""

    PARALLEL = "parallel"
    SEQUENTIAL = "sequential"


class WorkspaceRoutingReason(StrEnum):
    """服务端记录的工作区派发原因。"""

    EXACT_MENTION = "exact_mention"
    MANUAL_SELECTION = "manual_selection"
    SEMANTIC_MATCH = "semantic_match"
    MODEL_FALLBACK = "model_fallback"
    CONSULT_ALL = "consult_all"
    CONTINUATION = "continuation"
    AGENT_CATALOG = "agent_catalog"


class WorkspaceDeliveryContract(StrEnum):
    """工作区和 Workflow 交付的结构化契约。"""

    GENERAL = "general"
    RECONCILIATION = "reconciliation"


class WorkspaceSummaryStatus(StrEnum):
    """工作区摘录生成的结果。"""

    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class WorkspaceSummaryFailure(StrEnum):
    """工作区摘录生成可公开的失败分类。"""

    MODEL_UNAVAILABLE = "model_unavailable"
    TIMEOUT = "timeout"
    UPSTREAM = "upstream"
    INVALID_RESPONSE = "invalid_response"


class WorkspaceCoordination(StrEnum):
    """工作区协作轮次由 Worker 推进的状态。"""

    PENDING = "pending"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class WorkspaceFollowup(StrEnum):
    """成员补证请求的派发结果。"""

    REQUESTED = "requested"
    DISPATCHED = "dispatched"
    UNRESOLVED = "unresolved"
