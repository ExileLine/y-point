# @Time    : 2026-12-10 15:56:00
# @Author  : yangyuexiong
# @File    : knowledge_base.py

from sqlalchemy import BigInteger, Boolean, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import KnowledgeBaseState, KnowledgeRetrievalMode
from app.models.base import CustomBaseModel


class KnowledgeBase(CustomBaseModel):
    """知识库最小注册表模型（Phase 2B 扩展点）。"""

    __table_name__ = "knowledge_base"
    __table_args__ = (
        Index("uq_yp_kb_uid", "kb_uid", unique=True),
        Index("uq_yp_kb_code", "code", unique=True),
        Index("idx_yp_kb_state", "state", "is_enabled"),
        {
            "comment": "知识库最小注册表",
        },
    )

    kb_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="知识库业务唯一标识")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="知识库唯一编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="知识库名称")
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="", comment="内容领域描述")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=KnowledgeBaseState.EMPTY, comment="索引就绪状态")
    allow_auto_match: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("1"),
        comment="是否允许对话按用户消息自动匹配挂载",
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    embedding_model_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="关联 Embedding 模型 UID")
    default_retrieval_mode: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=KnowledgeRetrievalMode.HYBRID,
        comment="默认检索模式",
    )
    document_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="已入库文档数量")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建者 ID")
