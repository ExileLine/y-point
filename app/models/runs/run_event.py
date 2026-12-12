# @Time    : 2026-12-10 15:57:00
# @Author  : yangyuexiong
# @File    : run_event.py

import time
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime, shanghai_now


class RunEvent(CustomBaseModel):
    """只追加 AG-UI 顺序事件日志模型，支撑 SSE Last-Event-ID 断线恢复。"""

    __table_name__ = "run_event"
    __table_args__ = (
        Index("uq_yp_run_event_root_seq", "root_run_uid", "seq", unique=True),
        Index("idx_yp_run_event_session", "session_uid", "create_timestamp"),
        {
            "comment": "运行 AG-UI 顺序事件日志表",
        },
    )

    __enable_audit_columns__ = False

    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属会话 UID")
    root_run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="顶层根 Run UID")
    run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="产生事件的 Run UID")
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="根 Run 内严格递增事件序号")
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, comment="AG-UI 事件类型")
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="AG-UI 事件完整 JSON 负载")
    create_time: Mapped[datetime] = mapped_column(
        ShanghaiDateTime(),
        nullable=False,
        default=lambda: shanghai_now(naive=True),
        comment="事件写入时间",
    )
    create_timestamp: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=lambda: int(time.time()),
        comment="事件写入秒级时间戳",
    )
