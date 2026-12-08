# -*- coding: utf-8 -*-
# @Time    : 2026-10-26 11:00:31
# @Author  : yangyuexiong
# @File    : agent.py

"""私有 Agent 配置接口结构。"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


from app.core.agent_runtime_settings import current_agent_runtime_settings
from app.core.enums import KnowledgeAnswerMode, ModelThinkingMode
from app.schemas.runtime_limits import ModelTimeout, ToolTimeout, OutputTokens


AgentName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
WorkspaceAlias = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
WorkspaceLedger = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class AgentMcpToolIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_id: int = Field(gt=0, description="选择的已发布工具 ID", examples=[1])
    tool_version: int = Field(ge=1, description="明确选择的工具版本，已有绑定升级须通过差异确认", examples=[1])


class AgentMcpConnectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: int = Field(gt=0, description="拥有或明确共享的 MCP 连接 ID", examples=[1])
    tools: list[AgentMcpToolIn] = Field(min_length=1, description="明确选择的工具子集，不自动包含新增工具")


ArtifactTool = Literal["create_text_artifact", "create_document_artifact", "create_spreadsheet_artifact", "create_presentation_artifact"]


class AgentCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: AgentName = Field(description="智能体名称", examples=["需求分析助手"])
    description: str | None = Field(default=None, max_length=1024, description="智能体描述", examples=["分析业务需求"])
    artifact_tools: list[ArtifactTool] | None = Field(
        default=None,
        max_length=4,
        description="内置文件生成工具，空值启用全部，空列表禁用全部",
        examples=[["create_text_artifact"]],
    )
    workspace_aliases: list[WorkspaceAlias] | None = Field(default=None, max_length=8, description="用于工作区语义匹配的别名", examples=[["产品负责人"]])
    workspace_ledger: WorkspaceLedger | None = Field(default=None, description="财务对账时负责的台账名称", examples=["销售台账"])
    icon: str | None = Field(default=None, max_length=128, description="图标标识", examples=["bot"])
    system_prompt: str = Field(default="", max_length=32768, description="系统指令", examples=["请使用简洁语言回答"])
    welcome_message: str | None = Field(default=None, max_length=2048, description="欢迎语", examples=["你好，请描述需求"])
    default_model_id: int = Field(gt=0, description="默认模型 ID", examples=[1])
    temperature: Decimal = Field(default=Decimal("1"), ge=0, le=2, decimal_places=2, description="生成温度", examples=["0.70"])
    max_output_tokens: OutputTokens | None = Field(
        default_factory=lambda: current_agent_runtime_settings().output_tokens,
        description="单次最大输出 Token 数；null 表示不向供应商指定额度，创建时省略使用平台默认值",
        examples=[4096, None],
    )
    knowledge_mode: KnowledgeAnswerMode = Field(
        default=KnowledgeAnswerMode.AUTO,
        description="知识回答模式；auto 按相关性检索并自然回答一般问题，knowledge_only 仅依据知识库证据回答",
        examples=["auto", "knowledge_only"],
    )
    thinking_mode: ModelThinkingMode = Field(
        default=ModelThinkingMode.AUTO,
        description="思考模式；auto 跟随上游，enabled/disabled 要求兼容服务支持 enable_thinking",
        examples=["auto"],
    )
    model_timeout_seconds: ModelTimeout | None = Field(
        default_factory=lambda: current_agent_runtime_settings().model_timeout_seconds,
        description="单次模型生成超时秒数；null 不设置平台倒计时，创建时省略使用平台默认值",
        examples=[60, None],
    )
    tool_timeout_seconds: ToolTimeout = Field(
        default_factory=lambda: current_agent_runtime_settings().tool_timeout_seconds,
        description="单次工具执行超时秒数",
        examples=[30],
    )
    max_model_calls: int | None = Field(default=None, ge=1, le=100, description="每轮模型调用次数上限", examples=[3])
    max_tool_calls: int | None = Field(default=None, ge=1, le=100, description="每轮工具调用次数上限", examples=[5])
    max_total_tokens: int | None = Field(default=None, ge=1, le=10000000, description="每轮上游报告的总 Token 上限", examples=[10000])
    max_estimated_cost: Decimal | None = Field(
        default=None,
        ge=Decimal("0.000001"),
        max_digits=18,
        decimal_places=6,
        description="每轮按模型价格估算的成本上限",
        examples=["0.010000"],
    )
    enabled: bool = Field(default=True, description="是否启用", examples=[True])
    skill_ids: list[int] = Field(default_factory=list, description="关联的可见 Skill ID", examples=[[1, 2]])
    tool_ids: list[int] = Field(default_factory=list, description="直接关联的可见用户 Tool ID", examples=[[1, 2]])

    mcp_connections: list[AgentMcpConnectionIn] = Field(default_factory=list, description="按连接选择的已发布工具及固定版本")

    knowledge_base_ids: list[int] = Field(default_factory=list, max_length=8, description="关联的授权知识库 ID，不随 Agent 共享权限", examples=[[1, 2]])


class AgentUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1, description="提交修改时读取到的配置版本号", examples=[1])
    name: AgentName | None = Field(default=None, description="智能体名称", examples=["需求分析助手"])
    description: str | None = Field(default=None, max_length=1024, description="智能体描述", examples=["分析业务需求"])
    artifact_tools: list[ArtifactTool] | None = Field(
        default=None,
        max_length=4,
        description="内置文件生成工具，空值启用全部，空列表禁用全部",
        examples=[["create_text_artifact"]],
    )
    workspace_aliases: list[WorkspaceAlias] | None = Field(default=None, max_length=8, description="工作区别名，空列表清除", examples=[["产品负责人"]])
    workspace_ledger: WorkspaceLedger | None = Field(default=None, description="财务对账台账名称，空值清除，省略保留", examples=["销售台账", None])
    icon: str | None = Field(default=None, max_length=128, description="图标标识", examples=["bot"])
    system_prompt: str | None = Field(default=None, max_length=32768, description="系统指令", examples=["请使用简洁语言回答"])
    welcome_message: str | None = Field(default=None, max_length=2048, description="欢迎语", examples=["你好，请描述需求"])
    default_model_id: int | None = Field(default=None, gt=0, description="默认模型 ID", examples=[1])
    temperature: Decimal | None = Field(default=None, ge=0, le=2, decimal_places=2, description="生成温度", examples=["0.70"])
    max_output_tokens: OutputTokens | None = Field(
        default=None,
        description="单次最大输出 Token 数；null 表示不向供应商指定额度，省略则保留原值",
        examples=[4096, None],
    )
    knowledge_mode: KnowledgeAnswerMode | None = Field(
        default=None,
        description="知识回答模式；省略保留原值，不允许显式为空",
        examples=["auto", "knowledge_only"],
    )
    thinking_mode: ModelThinkingMode | None = Field(
        default=None,
        description="思考模式；显式启闭仅支持实现 enable_thinking 的 OpenAI 兼容服务",
        examples=["disabled"],
    )
    model_timeout_seconds: ModelTimeout | None = Field(default=None, description="单次模型生成超时秒数；null 不设置平台倒计时", examples=[60, None])
    tool_timeout_seconds: ToolTimeout | None = Field(default=None, description="单次工具执行超时秒数", examples=[30])
    max_model_calls: int | None = Field(default=None, ge=1, le=100, description="每轮模型调用次数上限；null 清除上限", examples=[3])
    max_tool_calls: int | None = Field(default=None, ge=1, le=100, description="每轮工具调用次数上限；null 清除上限", examples=[5])
    max_total_tokens: int | None = Field(default=None, ge=1, le=10000000, description="每轮上游报告的总 Token 上限；null 清除上限", examples=[10000])
    max_estimated_cost: Decimal | None = Field(
        default=None,
        ge=Decimal("0.000001"),
        max_digits=18,
        decimal_places=6,
        description="每轮估算成本上限；null 清除上限",
        examples=["0.010000"],
    )
    enabled: bool | None = Field(default=None, description="是否启用", examples=[False])
    skill_ids: list[int] | None = Field(default=None, description="替换关联的 Skill ID 列表", examples=[[1, 2]])
    attach_skill_id: int | None = Field(default=None, gt=0, description="添加一个 Skill，保留已有绑定的固定版本", examples=[2])
    tool_ids: list[int] | None = Field(default=None, description="替换直接关联的 Tool ID 列表", examples=[[1, 2]])

    mcp_connections: list[AgentMcpConnectionIn] | None = Field(default=None, description="替换连接工具选择，空列表清除，省略保留")

    knowledge_base_ids: list[int] | None = Field(default=None, max_length=8, description="替换关联的知识库 ID 列表", examples=[[1, 2]])


class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="智能体 ID", examples=[1])
    name: str = Field(description="智能体名称", examples=["需求分析助手"])
    description: str | None = Field(description="智能体描述", examples=["分析业务需求"])
    artifact_tools: list[ArtifactTool] | None = Field(
        default=None,
        max_length=4,
        description="内置文件生成工具，空值启用全部，空列表禁用全部",
        examples=[["create_text_artifact"]],
    )
    workspace_aliases: list[str] | None = Field(default=None, description="用于工作区语义匹配的别名", examples=[["产品负责人"]])
    workspace_ledger: str | None = Field(default=None, description="财务对账时负责的台账名称", examples=["销售台账"])
    icon: str | None = Field(description="图标标识", examples=["bot"])
    system_prompt: str = Field(description="系统指令", examples=["请使用简洁语言回答"])
    prompt_version: int = Field(default=1, description="当前系统指令版本", examples=[1])
    welcome_message: str | None = Field(description="欢迎语", examples=["你好，请描述需求"])
    default_model_id: int = Field(description="默认模型 ID", examples=[1])
    temperature: Decimal = Field(description="生成温度", examples=["0.70"])
    max_output_tokens: int | None = Field(description="单次最大输出 Token 数；null 表示由供应商决定", examples=[4096, None])
    knowledge_mode: KnowledgeAnswerMode = Field(description="知识回答模式", examples=["auto", "knowledge_only"])
    thinking_mode: ModelThinkingMode = Field(description="模型思考模式", examples=["auto"])
    model_timeout_seconds: int | None = Field(description="单次模型生成超时秒数；null 不设置平台倒计时", examples=[60, None])
    tool_timeout_seconds: int = Field(description="单次工具执行超时秒数", examples=[30])
    max_model_calls: int | None = Field(description="每轮模型调用次数上限", examples=[3])
    max_tool_calls: int | None = Field(description="每轮工具调用次数上限", examples=[5])
    max_total_tokens: int | None = Field(description="每轮上游报告的总 Token 上限", examples=[10000])
    max_estimated_cost: Decimal | None = Field(description="每轮估算成本上限", examples=["0.010000"])
    enabled: bool = Field(description="是否启用", examples=[True])
    version: int = Field(description="配置版本号", examples=[1])
    skill_ids: list[int] = Field(default_factory=list, description="关联的 Skill ID", examples=[[1, 2]])
    tool_ids: list[int] = Field(default_factory=list, description="直接关联的用户 Tool ID", examples=[[1, 2]])
    knowledge_base_ids: list[int] = Field(default_factory=list, description="关联知识库 ID", examples=[[1, 2]])
    mcp_connections: list[AgentMcpConnectionIn] = Field(default_factory=list, description="按连接明确固定的工具版本")
    create_time: datetime = Field(description="创建时间", examples=["2026-10-26T11:00:00"])
    update_time: datetime = Field(description="更新时间", examples=["2026-10-26T11:00:00"])


class AgentPageOut(BaseModel):
    items: list[AgentOut] = Field(description="当前页的智能体配置", examples=[[]])
    total: int = Field(description="符合条件的总数", examples=[1])
    page: int = Field(description="页码", examples=[1])
    page_size: int = Field(description="每页数量", examples=[20])


class AgentShareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: int = Field(gt=0, description="指定共享的用户 ID", examples=[2])


class AgentShareOut(BaseModel):
    user_id: int = Field(description="获授权用户 ID", examples=[2])
    username: str = Field(description="获授权用户名", examples=["alice"])


class SharedAgentOut(BaseModel):
    id: int = Field(description="智能体 ID", examples=[1])
    owner_id: int = Field(description="智能体所有者 ID", examples=[1])
    name: str = Field(description="智能体名称", examples=["需求分析助手"])
    description: str | None = Field(description="智能体描述", examples=["分析业务需求"])
    icon: str | None = Field(description="图标标识", examples=["bot"])
    welcome_message: str | None = Field(description="欢迎语", examples=["你好，请描述需求"])
    enabled: bool = Field(description="是否启用", examples=[True])


class AgentRestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1, description="发起回滚时读取到的当前配置版本号", examples=[3])
