# @Time    : 2026-12-10 15:56:00
# @Author  : yangyuexiong
# @File    : agent_mcp_binding.py

from sqlalchemy import Boolean, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class AgentMcpBinding(CustomBaseModel):
    """Agent 与 MCP Server 绑定模型。"""

    __table_name__ = "agent_mcp_binding"
    __table_args__ = (
        Index("uq_yp_agent_mcp_pair", "agent_uid", "mcp_uid", unique=True),
        Index("idx_yp_agent_mcp_agent", "agent_uid", "is_enabled", "sort_order"),
        {
            "comment": "Agent 与 MCP Server 绑定表",
        },
    )

    agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="Agent UID")
    mcp_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="MCP Server UID")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="绑定是否启用")
    allowed_tool_names_json: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, comment="允许工具白名单")
    blocked_tool_names_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, comment="禁用工具黑名单")
    approval_tool_names_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, comment="强制审批工具名列表")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="排序权重")
