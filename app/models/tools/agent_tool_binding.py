# @Time    : 2026-12-10 15:55:00
# @Author  : yangyuexiong
# @File    : agent_tool_binding.py

from typing import Any

from sqlalchemy import Boolean, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class AgentToolBinding(CustomBaseModel):
    """Agent 与工具绑定模型。"""

    __table_name__ = "agent_tool_binding"
    __table_args__ = (
        Index("uq_yp_agent_tool_pair", "agent_uid", "tool_uid", unique=True),
        Index("idx_yp_agent_tool_agent", "agent_uid", "is_enabled", "sort_order"),
        {
            "comment": "Agent 与工具绑定表",
        },
    )

    agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="Agent UID")
    tool_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="工具 UID")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="绑定是否启用")
    requires_approval_override: Mapped[bool | None] = mapped_column(Boolean, nullable=True, comment="审批显式覆盖")
    parameter_overrides_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="默认覆盖参数")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="排序权重")
