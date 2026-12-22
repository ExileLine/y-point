# @Time    : 2026-12-10 16:00:00
# @Author  : yangyuexiong
# @File    : agent.py

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import (
    AgentVisibility,
    ApprovalPolicy,
    KnowledgeRetrievalMode,
    PromptMergeStrategy,
    SkillLoadMode,
    ThinkingMode,
)


class AgentRuntimeSettings(BaseModel):
    """Agent 运行时行为与资源护栏配置。"""

    thinking_mode: ThinkingMode = Field(
        default=ThinkingMode.AUTO,
        description="思考模式策略：disabled 关闭、auto 按模型能力自动开启、enabled 强制开启",
        examples=[ThinkingMode.AUTO],
    )
    reasoning_effort: Literal["low", "medium", "high"] = Field(
        default="medium",
        description="思考深度档位",
        examples=["medium"],
    )
    max_steps: int = Field(default=30, ge=1, le=200, description="单次 Run 最大模型推理步数", examples=[30])
    max_subagent_depth: int = Field(default=3, ge=0, le=6, description="递归委派子 Agent 最大深度", examples=[3])
    max_concurrent_subagents: int = Field(default=5, ge=1, le=20, description="单次 Run 最大并发子 Agent 数", examples=[5])
    run_timeout_seconds: int = Field(default=600, ge=10, le=3600, description="单次 Run 总超时秒数", examples=[600])
    tool_timeout_seconds: int = Field(default=30, ge=1, le=600, description="默认单次工具调用超时秒数", examples=[30])
    approval_policy: ApprovalPolicy = Field(
        default=ApprovalPolicy.ON_RISKY_TOOLS,
        description="工具审批策略",
        examples=[ApprovalPolicy.ON_RISKY_TOOLS],
    )
    artifact_offload_threshold_bytes: int = Field(
        default=8192,
        ge=1024,
        le=262144,
        description="工具输出超过该字节数时自动落盘为 Artifact",
        examples=[8192],
    )
    context_compaction_trigger_ratio: float = Field(
        default=0.75,
        ge=0.3,
        le=0.95,
        description="历史上下文占比超过阈值时触发摘要压缩",
        examples=[0.75],
    )
    keep_recent_turns: int = Field(default=6, ge=1, le=50, description="触发压缩时保留的最近完整对话轮数", examples=[6])
    enable_planning: bool = Field(default=True, description="是否挂载任务拆解与进度追踪工具", examples=[True])
    enable_subagent_delegation: bool = Field(default=True, description="是否允许挂载子 Agent 委派工具", examples=[True])
    enable_web_search: bool = Field(default=True, description="是否挂载内置联网搜索与网页正文抓取工具", examples=[True])
    enable_code_interpreter: bool = Field(
        default=True,
        description="是否挂载内置 Python 代码解释器（数据分析、表格处理与可视化图表生成）",
        examples=[True],
    )


class ToolBindingItemIn(BaseModel):
    """Agent 与工具绑定项输入契约。"""

    tool_uid: str = Field(min_length=1, max_length=64, description="工具 UID", examples=["tol_web_search"])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    requires_approval_override: bool | None = Field(default=None, description="审批显式覆盖", examples=[None])
    parameter_overrides_json: dict[str, Any] = Field(default_factory=dict, description="默认覆盖参数", examples=[{}])
    sort_order: int = Field(default=0, ge=0, le=9999, description="排序权重", examples=[0])


class McpBindingItemIn(BaseModel):
    """Agent 与 MCP Server 绑定项输入契约。"""

    mcp_uid: str = Field(min_length=1, max_length=64, description="MCP Server UID", examples=["mcp_github"])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    allowed_tool_names_json: list[str] | None = Field(default=None, description="允许工具白名单", examples=[None])
    blocked_tool_names_json: list[str] = Field(default_factory=list, description="禁用工具黑名单", examples=[[]])
    approval_tool_names_json: list[str] = Field(default_factory=list, description="强制审批工具列表", examples=[[]])
    sort_order: int = Field(default=0, ge=0, le=9999, description="排序权重", examples=[0])


class SkillBindingItemIn(BaseModel):
    """Agent 与技能绑定项输入契约。"""

    skill_uid: str = Field(min_length=1, max_length=64, description="技能 UID", examples=["skl_structured_report"])
    load_mode: SkillLoadMode = Field(default=SkillLoadMode.ON_DEMAND, description="加载模式", examples=[SkillLoadMode.ON_DEMAND])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    sort_order: int = Field(default=0, ge=0, le=9999, description="排序权重", examples=[0])


class KbBindingItemIn(BaseModel):
    """Agent 与知识库绑定项输入契约。"""

    kb_uid: str = Field(min_length=1, max_length=64, description="知识库 UID", examples=["kb_platform_docs"])
    retrieval_mode_override: KnowledgeRetrievalMode | None = Field(default=None, description="检索模式覆盖", examples=[None])
    top_k: int = Field(default=5, ge=1, le=50, description="召回切片数", examples=[5])
    score_threshold: int = Field(default=0, ge=0, le=100, description="最低相似度阈值", examples=[50])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    sort_order: int = Field(default=0, ge=0, le=9999, description="排序权重", examples=[0])


class AgentCreateIn(BaseModel):
    """创建业务 Agent 配置请求契约（默认主 Agent 全局唯一由系统初始化，不通过此接口创建）。"""

    code: str = Field(min_length=1, max_length=64, description="Agent 唯一编码", examples=["code_reviewer"])
    name: str = Field(min_length=1, max_length=128, description="Agent 显示名称", examples=["代码审查助手"])
    avatar_url: str | None = Field(default=None, max_length=512, description="头像地址", examples=[None])
    description: str | None = Field(default=None, max_length=512, description="职责简介（用于默认主 Agent 动态匹配）", examples=["负责代码审查与架构建议"])
    tags_json: list[str] = Field(default_factory=list, description="能力标签列表（用于默认主 Agent 动态匹配）", examples=[["代码审查", "架构"]])
    visibility: AgentVisibility = Field(default=AgentVisibility.WORKSPACE, description="可见范围", examples=[AgentVisibility.WORKSPACE])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    model_uid: str = Field(min_length=1, max_length=64, description="主模型 UID", examples=["mdl_demo_multi_agent"])
    fallback_model_uid: str | None = Field(default=None, max_length=64, description="备用模型 UID", examples=[None])
    model_params_override_json: dict[str, Any] = Field(default_factory=dict, description="模型参数覆盖", examples=[{}])
    system_prompt: str = Field(default="", description="系统指令正文", examples=["你是一名严谨的研发助手。"])
    prompt_variables_schema_json: dict[str, Any] = Field(default_factory=dict, description="模板变量 Schema", examples=[{}])
    prompt_merge_strategy: PromptMergeStrategy = Field(
        default=PromptMergeStrategy.APPEND_HARNESS,
        description="指令合并策略",
        examples=[PromptMergeStrategy.APPEND_HARNESS],
    )
    runtime_settings: AgentRuntimeSettings = Field(default_factory=AgentRuntimeSettings, description="运行设置")


class AgentUpdateIn(BaseModel):
    """更新 Agent 配置请求契约（带乐观锁版本校验，不允许篡改默认主 Agent 标识）。"""

    config_version: int = Field(ge=1, description="当前编辑基于的配置版本号（乐观锁）", examples=[1])
    name: str | None = Field(default=None, min_length=1, max_length=128, description="Agent 显示名称", examples=["代码审查助手"])
    avatar_url: str | None = Field(default=None, max_length=512, description="头像地址", examples=[None])
    description: str | None = Field(default=None, max_length=512, description="职责简介", examples=["负责代码审查"])
    tags_json: list[str] | None = Field(default=None, description="能力标签列表", examples=[["研发"]])
    visibility: AgentVisibility | None = Field(default=None, description="可见范围", examples=[AgentVisibility.WORKSPACE])
    is_enabled: bool | None = Field(default=None, description="是否启用", examples=[True])
    model_uid: str | None = Field(default=None, min_length=1, max_length=64, description="主模型 UID", examples=["mdl_demo_multi_agent"])
    fallback_model_uid: str | None = Field(default=None, max_length=64, description="备用模型 UID", examples=[None])
    model_params_override_json: dict[str, Any] | None = Field(default=None, description="模型参数覆盖", examples=[{}])
    system_prompt: str | None = Field(default=None, description="系统指令正文", examples=["你是一名严谨的研发助手。"])
    prompt_variables_schema_json: dict[str, Any] | None = Field(default=None, description="模板变量 Schema", examples=[{}])
    prompt_merge_strategy: PromptMergeStrategy | None = Field(default=None, description="指令合并策略", examples=[PromptMergeStrategy.APPEND_HARNESS])
    runtime_settings: AgentRuntimeSettings | None = Field(default=None, description="运行设置")


class AgentOut(BaseModel):
    """Agent 配置响应契约。"""

    model_config = ConfigDict(from_attributes=True)

    agent_uid: str = Field(description="Agent UID", examples=["agt_default_coordinator"])
    code: str = Field(description="唯一编码", examples=["default_coordinator"])
    name: str = Field(description="显示名称", examples=["Y-Point 协调助手"])
    avatar_url: str | None = Field(default=None, description="头像地址", examples=[None])
    description: str | None = Field(default=None, description="职责简介", examples=["默认主 Agent"])
    tags_json: list[str] = Field(default_factory=list, description="能力标签列表", examples=[["默认"]])
    is_default: bool = Field(description="是否默认主 Agent", examples=[True])
    visibility: str = Field(description="可见范围", examples=["workspace"])
    owner_id: int | None = Field(default=None, description="归属用户 ID")
    can_manage: bool = Field(default=True, description="当前用户是否可编辑/删除")
    is_enabled: bool = Field(description="是否启用", examples=[True])
    config_version: int = Field(description="配置版本号", examples=[1])
    model_uid: str = Field(description="主模型 UID", examples=["mdl_demo_multi_agent"])
    fallback_model_uid: str | None = Field(default=None, description="备用模型 UID", examples=[None])
    model_params_override_json: dict[str, Any] = Field(default_factory=dict, description="模型参数覆盖", examples=[{}])
    system_prompt: str = Field(description="系统指令", examples=[""])
    prompt_variables_schema_json: dict[str, Any] = Field(default_factory=dict, description="模板变量 Schema", examples=[{}])
    prompt_merge_strategy: str = Field(description="指令合并策略", examples=["append_harness"])
    runtime_settings_json: dict[str, Any] = Field(default_factory=dict, description="运行设置", examples=[{}])
