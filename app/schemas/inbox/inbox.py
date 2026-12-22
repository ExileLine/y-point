# @Time    : 2026-12-22 21:42:00
# @Author  : yangyuexiong
# @File    : inbox.py

from typing import Any, Literal

from pydantic import BaseModel, Field


class InboxResolveInterruptIn(BaseModel):
    """在收件箱中原地提交审批/提问确认/SOP阶段确认并唤醒后台运行的请求体。"""

    payload: dict[str, Any] = Field(default_factory=dict, description="审批结论或表单回答载荷")
    status: Literal["resolved", "cancelled"] = Field(
        default="resolved",
        description="处理状态：resolved（提交批准/拒绝/答案）或 cancelled（跳过/取消）",
    )


class InboxBatchStateIn(BaseModel):
    """单条或批量更新收件箱事项已读/归档状态的请求体。"""

    item_keys: list[str] = Field(..., min_length=1, max_length=200, description="事项唯一键列表")
    is_read: bool | None = Field(default=None, description="可选：标记已读(True)或未读(False)")
    is_archived: bool | None = Field(default=None, description="可选：归档隐藏(True)或取消归档(False)")


class InboxReadAllIn(BaseModel):
    """一键将当前未读的早报或告警事项全部标为已读（可选同时归档）。"""

    category: Literal["all", "automation_delivery", "run_alert"] = Field(
        default="all",
        description="作用域：all / automation_delivery / run_alert",
    )
    archive: bool = Field(default=False, description="是否同时归档已读项")
