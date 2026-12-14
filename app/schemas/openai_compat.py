# @Time    : 2026-12-14 20:52:00
# @Author  : yangyuexiong
# @File    : openai_compat.py

"""OpenAI 兼容协议（/v1/models & /v1/chat/completions）请求契约模型。"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import ThinkingMode


class OpenAiChatMessageIn(BaseModel):
    """OpenAI 标准对话消息条目。"""

    model_config = ConfigDict(extra="allow")

    role: str = Field(description="消息角色（system / developer / user / assistant / tool）", examples=["user"])
    content: Any = Field(default="", description="文本内容或 OpenAI 多段内容数组", examples=["请总结近期发布计划"])
    name: str | None = Field(default=None, description="可选消息发送方名称")


class OpenAiStreamOptionsIn(BaseModel):
    """OpenAI 流式附加选项。"""

    model_config = ConfigDict(extra="allow")

    include_usage: bool = Field(default=False, description="是否在流式结束前追加 usage 统计帧")


class OpenAiChatCompletionRequest(BaseModel):
    """OpenAI /v1/chat/completions 兼容入参（兼顾 Y-Point 可选扩展字段）。"""

    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1, max_length=160, description="目标 Agent 模型 ID（如 yp-agent/default_coordinator）")
    messages: list[OpenAiChatMessageIn] = Field(default_factory=list, description="对话消息列表")
    stream: bool = Field(default=False, description="是否以 OpenAI SSE 格式流式返回")
    stream_options: OpenAiStreamOptionsIn | None = Field(default=None, description="流式输出附加选项")
    temperature: float | None = Field(default=None, description="采样温度（透传兼容字段）")
    max_tokens: int | None = Field(default=None, description="最大输出 Token（透传兼容字段）")
    user: str | None = Field(default=None, description="外部终端用户标识（兼容字段）")

    # Y-Point 可选扩展字段（允许外部客户端复用有状态会话或临时挂载资源）
    session_uid: str | None = Field(default=None, max_length=64, description="可选：复用已有 Y-Point 会话 UID")
    thread_id: str | None = Field(default=None, max_length=64, description="可选：session_uid 别名")
    model_uid: str | None = Field(default=None, max_length=64, description="可选：临时覆盖该 Agent 底层 LLM 模型 UID")
    thinking_mode: ThinkingMode = Field(default=ThinkingMode.AUTO, description="思考模式（disabled / auto / enabled）")
    extra_skill_uids: list[str] = Field(default_factory=list, description="本轮临时挂载技能 UID 列表")
    extra_mcp_uids: list[str] = Field(default_factory=list, description="本轮临时挂载 MCP UID 列表")
    extra_kb_uids: list[str] = Field(default_factory=list, description="本轮临时挂载知识库 UID 列表")
    extra_tool_uids: list[str] = Field(default_factory=list, description="本轮临时挂载自定义工具 UID 列表")
