# @Time    : 2026-12-10 15:57:00
# @Author  : yangyuexiong
# @File    : session_message.py

from typing import Any

from sqlalchemy import Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import MessageState, MessageVisibility
from app.models.base import CustomBaseModel


class SessionMessage(CustomBaseModel):
    """会话消息记录模型。"""

    __table_name__ = "session_message"
    __table_args__ = (
        Index("uq_yp_session_message_uid", "message_uid", unique=True),
        Index("uq_yp_session_message_seq", "session_uid", "seq", unique=True),
        Index("idx_yp_session_message_run", "run_uid", "seq"),
        Index("idx_yp_session_message_vis", "session_uid", "visibility", "seq"),
        Index("idx_yp_session_message_vis_del", "session_uid", "visibility", "is_deleted", "seq"),
        {
            "comment": "会话消息记录表",
        },
    )

    message_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="消息业务唯一标识")
    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属会话 UID")
    root_run_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="所属顶层根 Run UID")
    run_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="产生该消息的 Run UID")
    parent_message_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="父消息 UID")
    seq: Mapped[int] = mapped_column(Integer, nullable=False, comment="会话内严格递增消息序号")
    role: Mapped[str] = mapped_column(String(32), nullable=False, comment="消息角色")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=MessageState.COMPLETED, comment="消息完整性状态")
    visibility: Mapped[str] = mapped_column(String(32), nullable=False, default=MessageVisibility.PUBLIC, comment="消息可见性")
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="正文纯文本或 Markdown")
    reasoning_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="服务端公开的思考过程文本")
    parts_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list, comment="结构化消息片段")
    repair_action: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="失败恢复修复动作标记")
    token_usage_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="模型调用 Token 用量")
    feedback_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="用户对该条回复的点赞/点踩反馈")
