# @Time    : 2026-12-11 17:25:00
# @Author  : yangyuexiong
# @File    : kb_chunk.py

from typing import Any

from sqlalchemy import Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class KbChunk(CustomBaseModel):
    """知识库文档切片与向量存储模型。"""

    __table_name__ = "kb_chunk"
    __table_args__ = (
        Index("uq_yp_kb_chunk_uid", "chunk_uid", unique=True),
        Index("idx_yp_kb_chunk_kb", "kb_uid", "is_deleted"),
        Index("idx_yp_kb_chunk_doc", "doc_uid", "chunk_index"),
        {
            "comment": "知识库文档切片与向量表",
        },
    )

    chunk_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="切片业务唯一标识")
    kb_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属知识库 UID")
    doc_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属文档 UID")
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="文档内切片序号")
    content_text: Mapped[str] = mapped_column(Text, nullable=False, comment="切片正文内容")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="切片字符数")
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="估算 Token 数")
    embedding_json: Mapped[list[float] | None] = mapped_column(JSON, nullable=True, comment="切片向量浮点数组")
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="向量维度")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="切片元数据")
