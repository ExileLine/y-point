# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:23:08
# @Author  : yangyuexiong
# @File    : model.py

"""模型目录、能力和供应商请求类型。"""

from enum import StrEnum


class ProviderKind(StrEnum):
    """受支持的模型供应商接入类型。"""

    OPENAI_COMPATIBLE = "openai_compatible"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    OLLAMA = "ollama"
    AZURE_OPENAI = "azure_openai"
    GEMINI = "gemini"
    BEDROCK = "bedrock"


class ModelThinkingMode(StrEnum):
    """单次模型调用的思考偏好，默认遵循上游设置。"""

    AUTO = "auto"
    ENABLED = "enabled"
    DISABLED = "disabled"


class UpstreamRetryOperation(StrEnum):
    """彼此独立的供应商故障隔离范围。"""

    CHAT = "chat"
    SUMMARY = "summary"
    KNOWLEDGE_EMBEDDING = "knowledge_embedding"
    MEMORY_EXTRACTION = "memory_extraction"
    MEMORY_EMBEDDING = "memory_embedding"


class ModelOutputLimitReason(StrEnum):
    """统一大小写后的各供应商输出额度耗尽标记。"""

    LENGTH = "length"
    MAX_TOKENS = "max_tokens"
    BEDROCK_MAX_TOKENS = "maxtokens"
    MAX_OUTPUT_TOKENS = "max_output_tokens"


class ModelCapability(StrEnum):
    """模型声明或实际验证的能力。"""

    TEXT = "text"
    EMBEDDING = "embedding"
    VISION = "vision"
    TOOLS = "tools"
    STREAMING = "streaming"
    STRUCTURED_OUTPUT = "structured_output"
    REASONING_SUMMARY = "reasoning_summary"


class ModelProbeFailure(StrEnum):
    """模型能力探测的脱敏故障类别。"""

    AUTHENTICATION = "authentication"
    MODEL_NOT_FOUND = "model_not_found"
    INVALID_REQUEST = "invalid_request"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    NETWORK = "network"
    UPSTREAM = "upstream"
    INVALID_RESPONSE = "invalid_response"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    OUTPUT_LIMIT = "output_limit"
