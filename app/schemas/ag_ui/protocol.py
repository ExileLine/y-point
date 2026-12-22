# @Time    : 2026-12-10 16:00:00
# @Author  : yangyuexiong
# @File    : protocol.py

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import RunTriggerType, ThinkingMode


class AgUiMessageIn(BaseModel):
    """AG-UI 标准输入消息结构。"""

    model_config = ConfigDict(extra="allow")

    id: str | None = Field(default=None, description="客户端消息 ID", examples=["msg_client_01"])
    role: str = Field(description="消息角色", examples=["user"])
    content: Any = Field(default="", description="消息文本或内容块", examples=["请分析方案优缺点"])


class AgUiResumeEntryIn(BaseModel):
    """AG-UI 标准中断恢复项。"""

    model_config = ConfigDict(extra="allow")

    interruptId: str = Field(min_length=1, max_length=64, description="中断唯一标识", examples=["int_xxx"])
    toolCallId: str | None = Field(default=None, max_length=128, description="关联工具调用 ID", examples=["call_01"])
    status: str = Field(default="resolved", description="恢复状态（resolved / cancelled）", examples=["resolved"])
    payload: dict[str, Any] = Field(default_factory=dict, description="用户裁决或输入负载", examples=[{"approved": True}])


class AgUiForwardedPropsIn(BaseModel):
    """AG-UI 扩展透传属性（兼容业务控制字段）。"""

    model_config = ConfigDict(extra="allow")

    agent_uid: str | None = Field(default=None, max_length=64, description="目标 Agent UID", examples=["agt_default_coordinator"])
    team_uid: str | None = Field(default=None, max_length=64, description="可选：本次运行激活的智能体团队 UID", examples=["team_builtin_data_report"])
    model_uid: str | None = Field(default=None, max_length=64, description="本轮覆盖使用的模型 UID", examples=["mdl_demo_multi_agent"])
    apply_model_to_subagents: bool = Field(default=False, description="本轮是否同步将覆盖模型应用到协同子 Agent")
    thinking_mode: ThinkingMode = Field(default=ThinkingMode.AUTO, description="思考模式", examples=[ThinkingMode.AUTO])
    idempotency_key: str | None = Field(default=None, max_length=128, description="提交幂等键", examples=["req_001"])
    trigger_type: RunTriggerType = Field(default=RunTriggerType.USER_MESSAGE, description="触发来源", examples=[RunTriggerType.USER_MESSAGE])
    resumed_from_run_uid: str | None = Field(default=None, max_length=64, description="失败续聊来源 Run UID", examples=[None])
    extra_skill_uids: list[str] = Field(default_factory=list, description="本轮临时挂载的技能 UID 列表", examples=[[]])
    extra_mcp_uids: list[str] = Field(default_factory=list, description="本轮临时挂载的 MCP Server UID 列表", examples=[[]])
    extra_kb_uids: list[str] = Field(default_factory=list, description="本轮临时挂载的知识库 UID 列表", examples=[[]])
    extra_tool_uids: list[str] = Field(default_factory=list, description="本轮临时挂载的自定义工具 UID 列表", examples=[[]])
    extra_subagent_uids: list[str] = Field(default_factory=list, description="本轮通过 @ 显式点名协同的子 Agent UID 列表", examples=[[]])
    attachment_uids: list[str] = Field(default_factory=list, description="本轮附带的附件或图片 UID 列表", examples=[[]])
    enable_web_search: bool | None = Field(
        default=None,
        description="本轮是否启用内置联网搜索与网页正文抓取（留空则沿用 Agent 默认配置）",
        examples=[True],
    )
    enable_code_interpreter: bool | None = Field(
        default=None,
        description="本轮是否启用内置 Python 代码解释器（留空则沿用 Agent 默认配置）",
        examples=[True],
    )


class RunAgentInput(BaseModel):
    """AG-UI 标准运行提交与恢复入参契约。"""

    model_config = ConfigDict(extra="allow")

    threadId: str | None = Field(
        default=None,
        max_length=64,
        description="会话线程 ID（对应 session_uid；留空时服务端自动新建会话并在响应头 X-Session-Uid 返回）",
        examples=["sess_xxx"],
    )
    runId: str | None = Field(default=None, max_length=64, description="运行 ID（可选，服务端可自动生成）", examples=["run_xxx"])
    messages: list[AgUiMessageIn] = Field(default_factory=list, description="消息列表（服务端仅提取末尾新增用户输入）")
    state: dict[str, Any] = Field(default_factory=dict, description="客户端共享状态快照")
    tools: list[dict[str, Any]] = Field(default_factory=list, description="前端声明工具列表")
    context: list[dict[str, Any]] = Field(default_factory=list, description="上下文条目")
    resume: list[AgUiResumeEntryIn] = Field(default_factory=list, description="中断恢复条目列表")
    forwardedProps: AgUiForwardedPropsIn = Field(default_factory=AgUiForwardedPropsIn, description="业务透传参数")
