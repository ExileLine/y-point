# @Time    : 2026-12-11 17:06:00
# @Author  : yangyuexiong
# @File    : attachment.py

from sqlalchemy import BigInteger, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class Attachment(CustomBaseModel):
    """用户上传的对话附件与图片记录模型。"""

    __table_name__ = "attachment"
    __table_args__ = (
        Index("uq_yp_attachment_uid", "attachment_uid", unique=True),
        Index("idx_yp_attachment_owner_sess", "owner_id", "session_uid"),
        Index("idx_yp_attachment_message", "message_uid"),
        {
            "comment": "对话附件与图片存储记录表",
        },
    )

    attachment_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="附件业务唯一标识")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="上传用户 ID")
    session_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="所属会话 UID")
    message_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="关联消息 UID")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="file", comment="附件类别（image / file）")
    filename: Mapped[str] = mapped_column(String(255), nullable=False, comment="原始文件名")
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False, default="application/octet-stream", comment="MIME 类型")
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, comment="文件字节大小")
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="文件内容 SHA-256 哈希")
    storage_rel_path: Mapped[str] = mapped_column(String(512), nullable=False, comment="本地存储相对路径")
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="文档解析出的纯文本内容")
    extracted_chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="解析正文字符数")
    parse_status: Mapped[str] = mapped_column(String(32), nullable=False, default="parsed", comment="解析状态（parsed / image_ready / unsupported / failed）")
