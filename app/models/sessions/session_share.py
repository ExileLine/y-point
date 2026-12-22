# @Time    : 2026-12-18 15:45:00
# @Author  : yangyuexiong
# @File    : session_share.py

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Index, Integer, String, Text, false, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime


class SessionShare(CustomBaseModel):
    """会话只读分享链接模型（支持快照锁定、脱敏开关、有效期与随时撤销）。"""

    __table_name__ = "session_share"
    __table_args__ = (
        Index("uq_yp_session_share_uid", "share_uid", unique=True),
        Index("uq_yp_session_share_token_hash", "share_token_hash", unique=True),
        Index("idx_yp_session_share_session", "session_uid", "is_revoked", "is_deleted"),
        Index("idx_yp_session_share_owner", "owner_id", "is_deleted"),
        {
            "comment": "会话只读分享链接表",
        },
    )

    share_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="分享记录业务唯一标识")
    share_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, comment="分享访问令牌 SHA-256 哈希")
    share_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False, comment="Fernet 加密存储的分享访问令牌")
    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="关联会话 UID")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="创建与归属用户 ID")
    title: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="",
        server_default=text("''"),
        comment="对外展示的分享标题",
    )
    max_message_seq: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="可选：锁定截至的消息序号上限（为空表示随会话动态可见）",
    )
    include_reasoning: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否公开展示助手思考过程",
    )
    include_tools: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否公开展示脱敏后的工具调用摘要",
    )
    include_attachments: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否公开展示用户上传附件（默认关闭防隐私泄露）",
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        ShanghaiDateTime(),
        nullable=True,
        comment="分享过期时间（为空表示永久有效）",
    )
    is_revoked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否已被用户主动撤销",
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        ShanghaiDateTime(),
        nullable=True,
        comment="撤销时间",
    )
    view_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
        comment="累计公开访问次数",
    )
    last_viewed_at: Mapped[datetime | None] = mapped_column(
        ShanghaiDateTime(),
        nullable=True,
        comment="最近一次公开访问时间",
    )
