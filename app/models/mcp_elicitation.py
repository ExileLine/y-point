# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 12:57:02
# @Author  : yangyuexiong
# @File    : mcp_elicitation.py

"""MCP 在途表单及一次性用户答复。"""

from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class McpElicitation(CustomBaseModel):
    """仅在当前工具调用期间保留的非敏感表单。"""

    __table_name__ = "mcp_elicitation"
    __table_args__ = (
        Index("ix_yp_mcp_elicitation_run", "run_id", "expires_at"),
        {"comment": "MCP 在途用户表单"},
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="表单 ID")
    run_id: Mapped[str] = mapped_column(String(36), nullable=False, comment="发起调用的运行 ID")
    lease_token: Mapped[str] = mapped_column(String(36), nullable=False, comment="所属运行租约")
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="发起询问的工具名称")
    message: Mapped[str] = mapped_column(String(1024), nullable=False, comment="远端提供的表单提示")
    schema: Mapped[dict] = mapped_column(JSON, nullable=False, comment="字段与限制")
    response: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True, comment="已提交的答复")
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="表单截止时间")
