# @Time    : 2026-12-10 15:50:00
# @Author  : yangyuexiong
# @File    : model.py

from enum import StrEnum


class ModelProviderType(StrEnum):
    """模型供应商协议类型枚举。"""

    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GOOGLE_GEMINI = "google_gemini"
    OPENAI_COMPATIBLE = "openai_compatible"
    DEEPSEEK = "deepseek"
    AZURE_OPENAI = "azure_openai"
    BEDROCK = "bedrock"


class ModelCapability(StrEnum):
    """模型能力标签枚举。"""

    CHAT = "chat"
    REASONING = "reasoning"
    TOOL_CALLING = "tool_calling"
    VISION = "vision"
    STRUCTURED_OUTPUT = "structured_output"
    EMBEDDING = "embedding"
    RERANK = "rerank"


class ModelConfigState(StrEnum):
    """模型配置生命周期状态枚举。"""

    ACTIVE = "active"
    DEPRECATED = "deprecated"
    DISABLED = "disabled"
