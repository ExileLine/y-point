# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 11:09:55
# @Author  : yangyuexiong
# @File    : agent_runtime_settings.py

"""Agent 与供应商共用的运行默认值和校验上限。"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from app.core.config import BaseConfig, get_config


@dataclass(frozen=True, kw_only=True)
class AgentRuntimeSettings:
    """复制请求创建 Agent 或校验供应商参数所需的配置。"""

    model_timeout_seconds: int | None
    tool_timeout_seconds: int
    output_tokens: int
    max_model_timeout_seconds: int
    max_tool_timeout_seconds: int
    max_output_tokens: int

    @classmethod
    def capture(cls, config: BaseConfig) -> "AgentRuntimeSettings":
        """从入口提供的配置取一次默认值与上限。"""
        return cls(
            model_timeout_seconds=config.AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS,
            tool_timeout_seconds=config.AGENT_DEFAULT_TOOL_TIMEOUT_SECONDS,
            output_tokens=config.AGENT_DEFAULT_MAX_OUTPUT_TOKENS,
            max_model_timeout_seconds=config.AGENT_MAX_MODEL_TIMEOUT_SECONDS,
            max_tool_timeout_seconds=config.AGENT_MAX_TOOL_TIMEOUT_SECONDS,
            max_output_tokens=config.AGENT_MAX_OUTPUT_TOKENS,
        )

    @property
    def provider_timeout_seconds(self) -> int:
        """保留供应商默认 15 秒及部署上限的约束。"""
        return min(15, self.max_model_timeout_seconds)


_runtime_settings: ContextVar[AgentRuntimeSettings | None] = ContextVar("agent_runtime_settings", default=None)


@contextmanager
def bind_agent_runtime_settings(settings: AgentRuntimeSettings) -> Iterator[None]:
    """为本次校验绑定配置，退出时恢复外层值。"""
    token = _runtime_settings.set(settings)
    try:
        yield
    finally:
        _runtime_settings.reset(token)


def current_agent_runtime_settings() -> AgentRuntimeSettings:
    """优先使用入口注入的快照，兼容直接构建 Schema 与 ORM 的旧调用。"""
    settings = _runtime_settings.get()
    return settings if settings is not None else AgentRuntimeSettings.capture(get_config())
