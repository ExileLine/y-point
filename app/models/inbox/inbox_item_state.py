# @Time    : 2026-12-22 21:40:00
# @Author  : yangyuexiong
# @File    : inbox_item_state.py

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Index, String, false
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime


class InboxItemState(CustomBaseModel):
    """收件箱事项用户级已读与归档状态持久化模型。"""

    __table_name__ = "inbox_item_state"
    __table_args__ = (
        Index("uq_yp_inbox_item_user_key", "user_id", "item_key", unique=True),
        Index("idx_yp_inbox_item_user_cat", "user_id", "category", "is_archived", "is_read"),
        {
            "comment": "收件箱事项用户已读与归档状态表",
        },
    )

    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="归属用户 ID")
    item_key: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="收件箱事项唯一键（如 delivery:run_xxx / alert:run_xxx）",
    )
    category: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="事项分类（automation_delivery / run_alert）",
    )
    is_read: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否已读",
    )
    is_archived: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否已归档隐藏",
    )
    read_at: Mapped[datetime | None] = mapped_column(
        ShanghaiDateTime(),
        nullable=True,
        comment="标记已读时间",
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        ShanghaiDateTime(),
        nullable=True,
        comment="归档时间",
    )
