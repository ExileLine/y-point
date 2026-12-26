# @Time    : 2026-12-10 16:00:00
# @Author  : yangyuexiong
# @File    : llm.py

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import ModelCapability, ModelConfigState, ModelProviderType


class ModelProviderCreateIn(BaseModel):
    """新增模型供应商请求契约。"""

    code: str | None = Field(default=None, max_length=64, description="供应商唯一编码（留空时按名称自动生成）", examples=["openai_main"])
    name: str = Field(min_length=1, max_length=128, description="供应商名称", examples=["OpenAI 主账号"])
    provider_type: ModelProviderType = Field(description="协议类型", examples=[ModelProviderType.OPENAI])
    base_url: str | None = Field(default=None, max_length=512, description="自定义网关地址", examples=["https://api.openai.com/v1"])
    api_key: str | None = Field(default=None, max_length=512, description="明文 API Key（服务端加密落库）", examples=["sk-xxx"])
    extra_headers_json: dict[str, Any] = Field(default_factory=dict, description="附加非敏感请求头", examples=[{}])
    timeout_seconds: int = Field(default=120, ge=5, le=600, description="请求超时秒数", examples=[120])
    max_retries: int = Field(default=2, ge=0, le=5, description="重试次数", examples=[2])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    is_default: bool = Field(default=False, description="是否默认供应商", examples=[False])
    is_shared: bool = Field(default=False, description="是否设为团队共享（仅平台管理员可开启）", examples=[False])
    remark: str | None = Field(default=None, max_length=512, description="备注", examples=["主力生产渠道"])


class ModelProviderUpdateIn(BaseModel):
    """更新模型供应商请求契约。"""

    name: str | None = Field(default=None, min_length=1, max_length=128, description="供应商名称", examples=["OpenAI 主账号"])
    provider_type: ModelProviderType | None = Field(default=None, description="协议类型", examples=[ModelProviderType.OPENAI])
    base_url: str | None = Field(default=None, max_length=512, description="自定义网关地址", examples=["https://api.openai.com/v1"])
    api_key: str | None = Field(default=None, max_length=512, description="新 API Key（留空保持不变）", examples=[None])
    extra_headers_json: dict[str, Any] | None = Field(default=None, description="附加非敏感请求头", examples=[{}])
    timeout_seconds: int | None = Field(default=None, ge=5, le=600, description="请求超时秒数", examples=[120])
    max_retries: int | None = Field(default=None, ge=0, le=5, description="重试次数", examples=[2])
    is_enabled: bool | None = Field(default=None, description="是否启用", examples=[True])
    is_default: bool | None = Field(default=None, description="是否默认供应商", examples=[False])
    is_shared: bool | None = Field(default=None, description="是否设为团队共享（仅平台管理员可切换）", examples=[False])
    remark: str | None = Field(default=None, max_length=512, description="备注", examples=["主力生产渠道"])


class ModelProviderOut(BaseModel):
    """模型供应商响应契约（不含明文密钥）。"""

    model_config = ConfigDict(from_attributes=True)

    provider_uid: str = Field(description="供应商 UID", examples=["prv_xxx"])
    code: str = Field(description="唯一编码", examples=["openai_main"])
    name: str = Field(description="供应商名称", examples=["OpenAI 主账号"])
    provider_type: str = Field(description="协议类型", examples=["openai"])
    base_url: str | None = Field(default=None, description="自定义网关地址", examples=["https://api.openai.com/v1"])
    api_key_masked: str | None = Field(default=None, description="脱敏 API Key", examples=["sk-****1234"])
    has_api_key: bool = Field(default=False, description="是否已配置 API Key", examples=[True])
    extra_headers_json: dict[str, Any] = Field(default_factory=dict, description="附加非敏感请求头", examples=[{}])
    timeout_seconds: int = Field(description="超时秒数", examples=[120])
    max_retries: int = Field(description="重试次数", examples=[2])
    is_enabled: bool = Field(description="是否启用", examples=[True])
    is_default: bool = Field(description="是否默认供应商", examples=[False])
    is_shared: bool = Field(default=False, description="是否为团队共享供应商", examples=[False])
    can_manage: bool = Field(default=True, description="当前用户是否可编辑/删除该供应商", examples=[True])
    remark: str | None = Field(default=None, description="备注", examples=[None])


class ModelConfigCreateIn(BaseModel):
    """新增模型目录配置请求契约。"""

    provider_uid: str = Field(min_length=1, max_length=64, description="所属供应商 UID", examples=["prv_xxx"])
    model_code: str = Field(min_length=1, max_length=128, description="上游 API 模型编码", examples=["gpt-4o"])
    display_name: str = Field(min_length=1, max_length=128, description="前端展示名称", examples=["GPT-4o"])
    state: ModelConfigState = Field(default=ModelConfigState.ACTIVE, description="生命周期状态", examples=[ModelConfigState.ACTIVE])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    is_default: bool = Field(default=False, description="是否默认模型", examples=[False])
    capabilities_json: list[ModelCapability] = Field(
        default_factory=lambda: [ModelCapability.CHAT, ModelCapability.TOOL_CALLING],
        description="模型能力标签",
        examples=[[ModelCapability.CHAT, ModelCapability.TOOL_CALLING]],
    )
    supports_reasoning: bool = Field(default=False, description="是否支持思考流", examples=[False])
    supports_tools: bool = Field(default=True, description="是否支持工具调用", examples=[True])
    supports_vision: bool = Field(default=False, description="是否支持图像理解", examples=[False])
    max_output_tokens: int = Field(default=8192, ge=256, le=200000, description="最大输出 Token 数", examples=[8192])
    default_params_json: dict[str, Any] = Field(default_factory=dict, description="默认推理参数", examples=[{}])
    pricing_json: dict[str, Any] = Field(default_factory=dict, description="参考单价配置", examples=[{}])
    sort_order: int = Field(default=0, ge=0, le=9999, description="排序权重", examples=[0])


class ModelConfigUpdateIn(BaseModel):
    """更新模型目录配置请求契约。"""

    display_name: str | None = Field(default=None, min_length=1, max_length=128, description="前端展示名称", examples=["GPT-4o"])
    state: ModelConfigState | None = Field(default=None, description="生命周期状态", examples=[ModelConfigState.ACTIVE])
    is_enabled: bool | None = Field(default=None, description="是否启用", examples=[True])
    is_default: bool | None = Field(default=None, description="是否默认模型", examples=[False])
    capabilities_json: list[ModelCapability] | None = Field(default=None, description="模型能力标签", examples=[None])
    supports_reasoning: bool | None = Field(default=None, description="是否支持思考流", examples=[True])
    supports_tools: bool | None = Field(default=None, description="是否支持工具调用", examples=[True])
    supports_vision: bool | None = Field(default=None, description="是否支持图像理解", examples=[False])
    max_output_tokens: int | None = Field(default=None, ge=256, le=200000, description="最大输出 Token 数", examples=[8192])
    default_params_json: dict[str, Any] | None = Field(default=None, description="默认推理参数", examples=[{}])
    pricing_json: dict[str, Any] | None = Field(default=None, description="参考单价配置", examples=[{}])
    sort_order: int | None = Field(default=None, ge=0, le=9999, description="排序权重", examples=[0])


class ModelConfigOut(BaseModel):
    """模型目录配置响应契约。"""

    model_config = ConfigDict(from_attributes=True)

    model_uid: str = Field(description="模型 UID", examples=["mdl_xxx"])
    provider_uid: str = Field(description="供应商 UID", examples=["prv_xxx"])
    model_code: str = Field(description="上游 API 模型编码", examples=["gpt-4o"])
    display_name: str = Field(description="展示名称", examples=["GPT-4o"])
    state: str = Field(description="模型状态", examples=["active"])
    is_enabled: bool = Field(description="是否启用", examples=[True])
    is_default: bool = Field(description="是否默认模型", examples=[False])
    capabilities_json: list[str] = Field(default_factory=list, description="能力标签", examples=[["chat"]])
    supports_reasoning: bool = Field(description="是否支持思考流", examples=[True])
    supports_tools: bool = Field(description="是否支持工具调用", examples=[True])
    supports_vision: bool = Field(description="是否支持图像理解", examples=[False])
    max_output_tokens: int = Field(description="最大输出 Token", examples=[8192])
    default_params_json: dict[str, Any] = Field(default_factory=dict, description="默认参数", examples=[{}])
    pricing_json: dict[str, Any] = Field(default_factory=dict, description="参考单价", examples=[{}])
    sort_order: int = Field(description="排序权重", examples=[0])
    is_shared: bool = Field(default=False, description="所属供应商是否为团队共享", examples=[False])
    can_manage: bool = Field(default=True, description="当前用户是否可编辑/删除该模型", examples=[True])


class DiscoveredModelOut(BaseModel):
    """上游供应商自动发现的单个模型条目契约。"""

    model_code: str = Field(description="上游 API 模型编码", examples=["deepseek-reasoner"])
    display_name: str = Field(description="建议展示名称", examples=["deepseek-reasoner"])
    owned_by: str | None = Field(default=None, description="模型归属方", examples=["deepseek"])
    supports_reasoning: bool = Field(default=False, description="推测是否支持思考流", examples=[True])
    supports_tools: bool = Field(default=True, description="推测是否支持工具调用", examples=[True])
    supports_vision: bool = Field(default=False, description="推测是否支持图像理解", examples=[False])
    is_embedding: bool = Field(default=False, description="推测是否为向量 Embedding 模型", examples=[False])
    already_added: bool = Field(default=False, description="是否已添加到当前供应商的模型目录", examples=[False])


class ProviderModelDiscoveryOut(BaseModel):
    """供应商模型发现结果响应契约。"""

    ok: bool = Field(description="是否发现成功", examples=[True])
    provider_uid: str = Field(description="供应商 UID", examples=["prv_xxx"])
    message: str = Field(description="提示信息", examples=["成功发现 12 个可用模型"])
    models: list[DiscoveredModelOut] = Field(default_factory=list, description="发现的模型列表")


class ModelApplyAgentsIn(BaseModel):
    """将指定模型批量应用到 Agent 的请求契约。"""

    scope: Literal["all", "demo_only", "selected"] = Field(
        default="all",
        description="批量应用范围：all（全部可管理 Agent）/ demo_only（仅仍使用演示模型的 Agent）/ selected（手动勾选指定）",
        examples=["all"],
    )
    agent_uids: list[str] = Field(
        default_factory=list,
        max_length=200,
        description="当 scope='selected' 时生效的目标 Agent UID 列表",
    )


class ProviderBatchImportModelItemIn(BaseModel):
    """批量导入供应商模型时的单模型配置项契约。"""

    model_code: str = Field(min_length=1, max_length=128, description="上游 API 模型编码", examples=["deepseek-reasoner"])
    display_name: str | None = Field(default=None, max_length=128, description="展示名称（留空默认同 model_code）", examples=["DeepSeek R1"])
    is_embedding: bool | None = Field(default=None, description="是否为 Embedding 向量模型（留空自动推断）", examples=[False])
    supports_reasoning: bool | None = Field(default=None, description="是否支持思考流（留空自动推断）", examples=[True])
    supports_tools: bool | None = Field(default=None, description="是否支持工具调用（留空自动推断）", examples=[True])
    supports_vision: bool | None = Field(default=None, description="是否支持视觉理解（留空自动推断）", examples=[False])
    max_output_tokens: int = Field(default=8192, ge=256, le=200000, description="最大输出 Token 数", examples=[8192])


class ProviderBatchImportIn(BaseModel):
    """一次性批量导入供应商模型并按需设为默认与应用到 Agent 的请求契约。"""

    models: list[ProviderBatchImportModelItemIn] = Field(min_length=1, max_length=100, description="待批量导入的模型列表")
    set_default_chat_model: bool = Field(default=True, description="是否将目标对话模型设为默认模型", examples=[True])
    default_model_code: str | None = Field(
        default=None,
        max_length=128,
        description="可选：指定设为默认并应用到 Agent 的对话模型编码（未指定时默认取首个非 Embedding 模型）",
        examples=["deepseek-reasoner"],
    )
    apply_to_agents_scope: Literal["none", "demo_only", "all"] = Field(
        default="demo_only",
        description="导入后自动应用到 Agent 的范围：none（不应用）/ demo_only（仅替换演示模型）/ all（覆盖全部可管理 Agent）",
        examples=["demo_only"],
    )
