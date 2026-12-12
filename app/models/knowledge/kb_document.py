# @Time    : 2026-12-11 17:25:00
# @Author  : yangyuexiong
# @File    : kb_document.py

from sqlalchemy import BigInteger, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class KbDocument(CustomBaseModel):
    """知识库入库文档模型。"""

    __table_name__ = "kb_document"
    __table_args__ = (
        Index("uq_yp_kb_doc_uid", "doc_uid", unique=True),
        Index("idx_yp_kb_doc_kb", "kb_uid", "is_deleted"),
        {
            "comment": "知识库文档记录表",
        },
    )

    doc_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="文档业务唯一标识")
    kb_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属知识库 UID")
    filename: Mapped[str] = mapped_column(String(255), nullable=False, comment="原始文件名")
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False, default="text/plain", comment="MIME 类型")
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, comment="文件字节数")
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="内容 SHA-256 哈希")
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="切片数量")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="正文字符总数")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="ready", comment="索引状态（indexing / ready / failed）")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, comment="解析或向量化失败说明")
    embedding_model_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="本次向量化使用的 Embedding 模型 UID")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="上传者 ID")
