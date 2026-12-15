# @Time    : 2026-12-10 15:55:00
# @Author  : yangyuexiong
# @File    : tool_definition.py

from typing import Any

from sqlalchemy import BigInteger, Boolean, Index, Integer, JSON, String, Text, true
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import ToolCallability, ToolExecutionType, ToolRiskLevel, ToolSourceType
from app.models.base import CustomBaseModel


class ToolDefinition(CustomBaseModel):
    """平台工具定义模型。"""

    __table_name__ = "tool_definition"
    __table_args__ = (
        Index("uq_yp_tool_def_uid", "tool_uid", unique=True),
        Index("uq_yp_tool_def_code", "code", unique=True),
        Index("idx_yp_tool_def_source", "source_type", "is_enabled"),
        {
            "comment": "平台工具定义表",
        },
    )

    tool_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="工具业务唯一标识")
    code: Mapped[str] = mapped_column(String(128), nullable=False, comment="工具唯一编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="工具显示名称")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="工具用途说明")
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default=ToolSourceType.CUSTOM_TOOL, comment="工具来源分类")
    execution_type: Mapped[str] = mapped_column(String(32), nullable=False, default=ToolExecutionType.PYTHON_BUILTIN, comment="底层执行类型")
    risk_level: Mapped[str] = mapped_column(String(32), nullable=False, default=ToolRiskLevel.READ_ONLY, comment="操作风险等级")
    callability: Mapped[str] = mapped_column(String(32), nullable=False, default=ToolCallability.CALLABLE, comment="可调用性状态")
    input_schema_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="参数 JSON Schema")
    execution_config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="执行配置")
    default_requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="默认是否需要人工审批")
    allow_auto_match: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true(), comment="是否允许对话按消息自动匹配挂载")
    tags_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, comment="工具领域标签列表")
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30, comment="单次工具调用超时秒数")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否为系统内置工具")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建者 ID")
