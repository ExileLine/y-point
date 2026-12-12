# @Time    : 2026-12-10 15:57:00
# @Author  : yangyuexiong
# @File    : run_tool_invocation.py

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import ToolInvocationState, ToolSourceType
from app.models.base import CustomBaseModel, ShanghaiDateTime


class RunToolInvocation(CustomBaseModel):
    """工具调用审计记录模型。"""

    __table_name__ = "run_tool_invocation"
    __table_args__ = (
        Index("uq_yp_run_tool_inv_uid", "invocation_uid", unique=True),
        Index("idx_yp_run_tool_inv_call", "run_uid", "tool_call_id"),
        Index("idx_yp_run_tool_inv_root", "root_run_uid", "create_time"),
        {
            "comment": "工具调用审计记录表",
        },
    )

    invocation_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="工具调用记录唯一标识")
    tool_call_id: Mapped[str] = mapped_column(String(128), nullable=False, comment="LLM 生成的 tool_call_id")
    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属会话 UID")
    root_run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属根 Run UID")
    run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属 Run UID")
    message_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="发起该工具调用的消息 UID")
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="工具名称")
    tool_source: Mapped[str] = mapped_column(String(32), nullable=False, default=ToolSourceType.BUILTIN_HARNESS, comment="工具来源分类")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=ToolInvocationState.PENDING, comment="调用执行状态")
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否需要人工审批")
    arguments_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="调用入参快照")
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="结构化返回结果")
    result_preview: Mapped[str | None] = mapped_column(String(1024), nullable=True, comment="截断预览文本")
    artifact_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="关联产物 UID")
    error_message: Mapped[str | None] = mapped_column(String(1024), nullable=True, comment="脱敏错误文案")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="执行耗时毫秒数")
    started_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="开始执行时间")
    finished_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="结束执行时间")
