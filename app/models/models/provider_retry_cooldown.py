# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 10:24:55
# @Author  : yangyuexiong
# @File    : provider_retry_cooldown.py

"""跨 worker 可见的供应商操作冷却窗口。"""

from datetime import datetime

from sqlalchemy import Integer, String
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime


class ProviderRetryCooldown(CustomBaseModel):
    """同一连接的不同操作具有独立的冷却期限和上游状态。"""

    __table_name__ = "provider_retry_cooldown"
    __table_args__ = (
        {
            "comment": "供应商操作故障冷却和探测窗口",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    provider_id: Mapped[int] = mapped_column(Integer, primary_key=True, comment="供应商连接 ID")
    operation: Mapped[str] = mapped_column(String(24), primary_key=True, comment="独立的模型请求操作")
    blocked_until: Mapped[datetime] = mapped_column(
        ShanghaiDateTime().with_variant(DATETIME(fsp=6), "mysql"),
        nullable=False,
        comment="冷却或探测窗口到期时间",
    )
    upstream_status: Mapped[int] = mapped_column(Integer, nullable=False, comment="最近的脱敏瞬时失败状态")
