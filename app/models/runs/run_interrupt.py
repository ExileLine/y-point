# @Time    : 2026-12-10 15:57:00
# @Author  : yangyuexiong
# @File    : run_interrupt.py

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import InterruptKind, InterruptState
from app.models.base import CustomBaseModel, ShanghaiDateTime


class RunInterrupt(CustomBaseModel):
    """运行中断与人工恢复记录模型。"""

    __table_name__ = "run_interrupt"
    __table_args__ = (
        Index("uq_yp_run_interrupt_uid", "interrupt_uid", unique=True),
        Index("idx_yp_run_interrupt_root_state", "root_run_uid", "state"),
        Index("idx_yp_run_interrupt_run", "run_uid", "tool_call_id"),
        {
            "comment": "运行中断与人工恢复记录表",
        },
    )

    interrupt_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="中断唯一标识")
    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属会话 UID")
    root_run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属根 Run UID")
    run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="触发中断的 Run UID")
    tool_call_id: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="关联的延迟审批 tool_call_id")
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default=InterruptKind.TOOL_APPROVAL, comment="中断类型")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=InterruptState.PENDING, comment="中断状态")
    title: Mapped[str] = mapped_column(String(255), nullable=False, comment="审批或交互标题")
    prompt_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="影响范围与操作提示")
    request_payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="中断上下文快照")
    response_schema_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="允许的恢复负载 Schema")
    resolution_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="用户提交的恢复裁决结果")
    resolved_by_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="处理该中断的用户 ID")
    expires_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="中断过期时间")
    resolved_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="解决时间")
