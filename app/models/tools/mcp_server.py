# @Time    : 2026-12-10 15:56:00
# @Author  : yangyuexiong
# @File    : mcp_server.py

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, Index, Integer, JSON, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import McpAuthType, McpHealthState, McpTransportType
from app.models.base import CustomBaseModel, ShanghaiDateTime


class McpServer(CustomBaseModel):
    """MCP Server 注册与健康探测配置模型。"""

    __table_name__ = "mcp_server"
    __table_args__ = (
        Index("uq_yp_mcp_server_uid", "mcp_uid", unique=True),
        Index("uq_yp_mcp_server_code", "code", unique=True),
        Index("idx_yp_mcp_server_enabled", "is_enabled", "health_state"),
        {
            "comment": "MCP Server 注册配置表",
        },
    )

    mcp_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="MCP Server 业务唯一标识")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="MCP Server 唯一编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="展示名称")
    description: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="服务用途说明")
    transport_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=McpTransportType.STREAMABLE_HTTP,
        comment="传输协议类型",
    )
    endpoint_url: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="HTTP 或 SSE 端点地址")
    command_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="stdio 启动命令配置")
    auth_type: Mapped[str] = mapped_column(String(32), nullable=False, default=McpAuthType.NONE, comment="鉴权方式")
    auth_config_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True, comment="加密后的鉴权凭据")
    auth_config_masked: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="脱敏鉴权提示")
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30, comment="连接与工具调用超时秒数")
    health_state: Mapped[str] = mapped_column(String(32), nullable=False, default=McpHealthState.UNKNOWN, comment="最近探测健康状态")
    last_health_check_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="最近一次健康探测时间")
    cached_tools_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list, comment="最近同步的工具目录快照")
    default_requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="默认是否需要人工审批")
    allow_auto_match: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("1"),
        comment="是否允许对话按用户消息自动匹配挂载",
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建者 ID")
