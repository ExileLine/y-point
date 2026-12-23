# @Time    : 2026-12-23 09:38:00
# @Author  : yangyuexiong
# @File    : workshop_section.py

from datetime import datetime

from sqlalchemy import JSON, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime


class WorkshopSection(CustomBaseModel):
    """长文工坊章节/小节断点持久化子表（逐节存储正文与承上启下滚动记忆摘要）。"""

    __table_name__ = "workshop_section"
    __table_args__ = (
        Index("uq_yp_workshop_section_uid", "section_uid", unique=True),
        Index("idx_yp_workshop_sec_proj_order", "project_uid", "section_index"),
        {
            "comment": "长文工坊章节小节持久化与滚动摘要表",
        },
    )

    section_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="小节唯一标识")
    project_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属工程 UID")
    chapter_index: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="所属章序号（从 1 开始）")
    chapter_title: Mapped[str] = mapped_column(String(255), nullable=False, comment="所属章标题")
    section_index: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="全局顺序序号（从 1 开始）")
    title: Mapped[str] = mapped_column(String(255), nullable=False, comment="小节标题")
    outline_points_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="本节提纲要点列表",
    )
    target_words: Mapped[int] = mapped_column(Integer, nullable=False, default=3000, comment="本节目标字数")
    state: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        comment="小节状态（pending / running / completed / failed / skipped）",
    )
    content_markdown: Mapped[str | None] = mapped_column(Text, nullable=True, comment="本节完整正文 Markdown")
    rolling_summary: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="本节承上启下滚动记忆摘要（供后续章节低上下文注入）",
    )
    word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="本节实际字数")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="重试次数")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, comment="失败错误信息")
    started_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="开始撰写时间")
    finished_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="完成撰写时间")
