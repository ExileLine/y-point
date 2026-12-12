# @Time    : 2026-12-10 15:56:00
# @Author  : yangyuexiong
# @File    : agent_kb_binding.py

from sqlalchemy import Boolean, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class AgentKbBinding(CustomBaseModel):
    """Agent 与知识库绑定模型。"""

    __table_name__ = "agent_kb_binding"
    __table_args__ = (
        Index("uq_yp_agent_kb_pair", "agent_uid", "kb_uid", unique=True),
        Index("idx_yp_agent_kb_agent", "agent_uid", "is_enabled", "sort_order"),
        {
            "comment": "Agent 与知识库绑定表",
        },
    )

    agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="Agent UID")
    kb_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="知识库 UID")
    retrieval_mode_override: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="覆盖默认检索模式")
    top_k: Mapped[int] = mapped_column(Integer, nullable=False, default=5, comment="默认召回切片数量")
    score_threshold: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="最低相似度阈值（0..100）")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="排序权重")
