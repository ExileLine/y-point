# @Time    : 2026-12-10 15:56:00
# @Author  : yangyuexiong
# @File    : agent_skill_binding.py

from sqlalchemy import Boolean, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import SkillLoadMode
from app.models.base import CustomBaseModel


class AgentSkillBinding(CustomBaseModel):
    """Agent 与技能绑定模型。"""

    __table_name__ = "agent_skill_binding"
    __table_args__ = (
        Index("uq_yp_agent_skill_pair", "agent_uid", "skill_uid", unique=True),
        Index("idx_yp_agent_skill_agent", "agent_uid", "is_enabled", "sort_order"),
        {
            "comment": "Agent 与技能绑定表",
        },
    )

    agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="Agent UID")
    skill_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="技能 UID")
    load_mode: Mapped[str] = mapped_column(String(32), nullable=False, default=SkillLoadMode.ON_DEMAND, comment="加载模式")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="排序权重")
