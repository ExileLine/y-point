# @Time    : 2026-12-10 16:00:00
# @Author  : yangyuexiong
# @File    : tool.py

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import (
    McpAuthType,
    McpTransportType,
    ToolCallability,
    ToolExecutionType,
    ToolRiskLevel,
    ToolSourceType,
)


class ToolCreateIn(BaseModel):
    """新增工具定义请求契约。"""

    code: str = Field(min_length=1, max_length=128, description="工具唯一编码", examples=["custom_search"])
    name: str = Field(min_length=1, max_length=128, description="工具名称", examples=["企业搜索"])
    description: str = Field(default="", description="工具用途说明", examples=["检索企业内部接口"])
    source_type: ToolSourceType = Field(default=ToolSourceType.CUSTOM_TOOL, description="工具来源", examples=[ToolSourceType.CUSTOM_TOOL])
    execution_type: ToolExecutionType = Field(default=ToolExecutionType.HTTP_WEBHOOK, description="执行机制", examples=[ToolExecutionType.HTTP_WEBHOOK])
    risk_level: ToolRiskLevel = Field(default=ToolRiskLevel.READ_ONLY, description="风险等级", examples=[ToolRiskLevel.READ_ONLY])
    callability: ToolCallability = Field(default=ToolCallability.CALLABLE, description="可调用性", examples=[ToolCallability.CALLABLE])
    input_schema_json: dict[str, Any] = Field(default_factory=dict, description="参数 JSON Schema", examples=[{}])
    execution_config_json: dict[str, Any] = Field(default_factory=dict, description="执行配置", examples=[{}])
    default_requires_approval: bool = Field(default=False, description="默认是否需审批", examples=[False])
    allow_auto_match: bool = Field(default=True, description="是否允许对话按消息自动匹配挂载", examples=[True])
    tags_json: list[str] = Field(default_factory=list, description="工具领域标签列表", examples=[["运维", "端口检测"]])
    timeout_seconds: int = Field(default=30, ge=1, le=300, description="超时秒数", examples=[30])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    is_shared: bool = Field(default=False, description="是否设为团队共享（仅平台管理员可开启）", examples=[False])


class ToolUpdateIn(BaseModel):
    """更新工具定义请求契约。"""

    name: str | None = Field(default=None, min_length=1, max_length=128, description="工具名称", examples=["企业搜索"])
    description: str | None = Field(default=None, description="工具用途说明", examples=["检索企业内部接口"])
    execution_type: ToolExecutionType | None = Field(default=None, description="执行机制", examples=[ToolExecutionType.PYTHON_SCRIPT])
    risk_level: ToolRiskLevel | None = Field(default=None, description="风险等级", examples=[ToolRiskLevel.READ_ONLY])
    callability: ToolCallability | None = Field(default=None, description="可调用性", examples=[ToolCallability.CALLABLE])
    input_schema_json: dict[str, Any] | None = Field(default=None, description="参数 JSON Schema", examples=[{}])
    execution_config_json: dict[str, Any] | None = Field(default=None, description="执行配置", examples=[{}])
    default_requires_approval: bool | None = Field(default=None, description="默认是否需审批", examples=[False])
    allow_auto_match: bool | None = Field(default=None, description="是否允许对话按消息自动匹配挂载", examples=[True])
    tags_json: list[str] | None = Field(default=None, description="工具领域标签列表", examples=[["运维", "端口检测"]])
    timeout_seconds: int | None = Field(default=None, ge=1, le=300, description="超时秒数", examples=[30])
    is_enabled: bool | None = Field(default=None, description="是否启用", examples=[True])
    is_shared: bool | None = Field(default=None, description="是否设为团队共享（仅平台管理员可切换）", examples=[False])


class ToolTestRunIn(BaseModel):
    """自定义工具在线试运行请求契约。"""

    arguments: dict[str, Any] = Field(default_factory=dict, description="测试入参 JSON 对象", examples=[{"host": "127.0.0.1"}])
    sandbox_mode: str | None = Field(default=None, max_length=32, description="可选覆盖沙箱模式（subprocess / opensandbox）", examples=["subprocess"])


class SandboxWarmupIn(BaseModel):
    """OpenSandbox 镜像预热请求契约。"""

    image: str | None = Field(default=None, max_length=255, description="待预热的白名单镜像（留空使用默认镜像）", examples=["python:3.12-slim"])


class ToolOut(BaseModel):
    """工具定义响应契约。"""

    model_config = ConfigDict(from_attributes=True)

    tool_uid: str = Field(description="工具 UID", examples=["tol_web_search"])
    code: str = Field(description="工具编码", examples=["web_search"])
    name: str = Field(description="工具名称", examples=["联网检索"])
    description: str = Field(description="用途说明", examples=[""])
    source_type: str = Field(description="来源分类", examples=["builtin_harness"])
    execution_type: str = Field(description="执行类型", examples=["python_builtin"])
    risk_level: str = Field(description="风险等级", examples=["read_only"])
    callability: str = Field(description="可调用性", examples=["callable"])
    input_schema_json: dict[str, Any] = Field(default_factory=dict, description="参数 Schema", examples=[{}])
    execution_config_json: dict[str, Any] = Field(default_factory=dict, description="执行配置", examples=[{}])
    default_requires_approval: bool = Field(description="默认需审批", examples=[False])
    allow_auto_match: bool = Field(default=True, description="是否允许对话自动匹配", examples=[True])
    tags_json: list[str] = Field(default_factory=list, description="领域标签列表", examples=[[]])
    timeout_seconds: int = Field(description="超时秒数", examples=[30])
    is_enabled: bool = Field(description="是否启用", examples=[True])
    is_builtin: bool = Field(description="是否内置工具", examples=[True])
    is_shared: bool = Field(default=False, description="是否为团队共享工具", examples=[False])
    can_manage: bool = Field(default=True, description="当前用户是否可编辑/删除该工具", examples=[True])


class McpServerCreateIn(BaseModel):
    """注册 MCP Server 请求契约。"""

    code: str = Field(min_length=1, max_length=64, description="唯一编码", examples=["github_mcp"])
    name: str = Field(min_length=1, max_length=128, description="展示名称", examples=["GitHub MCP"])
    description: str | None = Field(default=None, max_length=512, description="服务说明", examples=["读取仓库与 Issue"])
    transport_type: McpTransportType = Field(
        default=McpTransportType.STREAMABLE_HTTP,
        description="传输类型",
        examples=[McpTransportType.STREAMABLE_HTTP],
    )
    endpoint_url: str | None = Field(default=None, max_length=512, description="HTTP/SSE 端点", examples=["https://mcp.example.com"])
    command_json: dict[str, Any] | None = Field(default=None, description="stdio 启动配置", examples=[None])
    auth_type: McpAuthType = Field(default=McpAuthType.NONE, description="鉴权方式", examples=[McpAuthType.NONE])
    auth_config_raw: str | None = Field(default=None, max_length=2048, description="明文鉴权凭据（服务端加密保存）", examples=[None])
    timeout_seconds: int = Field(default=30, ge=1, le=300, description="超时秒数", examples=[30])
    default_requires_approval: bool = Field(default=False, description="默认需审批", examples=[False])
    allow_auto_match: bool = Field(default=True, description="是否允许对话按消息自动匹配挂载", examples=[True])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    is_shared: bool = Field(default=False, description="是否设为团队共享（仅平台管理员可开启）", examples=[False])


class McpServerUpdateIn(BaseModel):
    """更新 MCP Server 请求契约。"""

    name: str | None = Field(default=None, min_length=1, max_length=128, description="展示名称", examples=["GitHub MCP"])
    description: str | None = Field(default=None, max_length=512, description="服务说明", examples=["读取仓库与 Issue"])
    transport_type: McpTransportType | None = Field(default=None, description="传输类型", examples=[McpTransportType.STREAMABLE_HTTP])
    endpoint_url: str | None = Field(default=None, max_length=512, description="HTTP/SSE 端点", examples=["https://mcp.example.com"])
    command_json: dict[str, Any] | None = Field(default=None, description="stdio 启动配置", examples=[None])
    auth_type: McpAuthType | None = Field(default=None, description="鉴权方式", examples=[McpAuthType.NONE])
    auth_config_raw: str | None = Field(default=None, max_length=2048, description="新鉴权凭据（留空保持不变）", examples=[None])
    timeout_seconds: int | None = Field(default=None, ge=1, le=300, description="超时秒数", examples=[30])
    default_requires_approval: bool | None = Field(default=None, description="默认需审批", examples=[False])
    allow_auto_match: bool | None = Field(default=None, description="是否允许对话按消息自动匹配挂载", examples=[True])
    is_enabled: bool | None = Field(default=None, description="是否启用", examples=[True])
    is_shared: bool | None = Field(default=None, description="是否设为团队共享（仅平台管理员可切换）", examples=[False])


class McpServerOut(BaseModel):
    """MCP Server 响应契约（不含明文凭据）。"""

    model_config = ConfigDict(from_attributes=True)

    mcp_uid: str = Field(description="MCP UID", examples=["mcp_xxx"])
    code: str = Field(description="唯一编码", examples=["github_mcp"])
    name: str = Field(description="展示名称", examples=["GitHub MCP"])
    description: str | None = Field(default=None, description="用途说明", examples=[None])
    transport_type: str = Field(description="传输协议", examples=["streamable_http"])
    endpoint_url: str | None = Field(default=None, description="端点 URL", examples=["https://mcp.example.com"])
    auth_type: str = Field(description="鉴权方式", examples=["none"])
    auth_config_masked: str | None = Field(default=None, description="脱敏鉴权提示", examples=[None])
    has_auth_config: bool = Field(default=False, description="是否已配置凭据", examples=[False])
    timeout_seconds: int = Field(description="超时秒数", examples=[30])
    health_state: str = Field(description="健康状态", examples=["unknown"])
    cached_tools_json: list[dict[str, Any]] = Field(default_factory=list, description="同步缓存工具目录", examples=[[]])
    default_requires_approval: bool = Field(description="默认需审批", examples=[False])
    allow_auto_match: bool = Field(default=True, description="是否允许自动匹配", examples=[True])
    is_enabled: bool = Field(description="是否启用", examples=[True])
    is_shared: bool = Field(default=False, description="是否为团队共享 MCP Server", examples=[False])
    can_manage: bool = Field(default=True, description="当前用户是否可编辑/删除该 MCP Server", examples=[True])
