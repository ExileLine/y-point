# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 17:22:00
# @Author  : yangyuexiong
# @File    : run_event_cursor.py

"""存储 Run 事件游标及流式提交所需的租约条件。"""

from datetime import datetime

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime


class RunEventCursor(CustomBaseModel):
    __table_name__ = "run_event_cursor"
    __table_args__ = (
        {
            "comment": "运行事件游标表",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="运行 ID")
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, comment="已分配的最新事件序号")
    stream_lease_token: Mapped[str | None] = mapped_column(String(36), comment="允许运行中追加模型增量的租约令牌")
    stream_lease_expires_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), comment="模型增量写入租约到期时间")
