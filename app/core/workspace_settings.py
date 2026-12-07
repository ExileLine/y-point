# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 14:32:12
# @Author  : yangyuexiong
# @File    : workspace_settings.py

"""按请求或 Worker 生命周期固定工作区编排与模型额度配置。"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType

from app.core.config import BaseConfig, get_config


@dataclass(frozen=True)
class SharedModelLimits:
    """保存个人和组织的额度，并按用户预先索引组织。"""

    user_daily: int | None
    user_monthly: Mapping[int, int]
    organizations: Mapping[int, tuple[str, int]]

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "SharedModelLimits":
        """从部署配置复制额度映射，独立调用可读取部署默认值。"""
        source = config if config is not None else get_config()
        organizations = {
            owner_id: (key, organization.daily_max_tokens)
            for key, organization in source.MODEL_CALL_BILLING_ORGANIZATIONS.items()
            for owner_id in organization.owner_ids
        }
        return cls(
            source.MODEL_CALL_USER_DAILY_MAX_TOKENS,
            MappingProxyType(dict(source.MODEL_CALL_USER_MONTHLY_MAX_TOKENS)),
            MappingProxyType(organizations),
        )

    def applies_to(self, owner_id: int | None) -> bool:
        """确定用户是否受共享限额约束，尚无归属时检查所有配置。"""
        if owner_id is None:
            return self.user_daily is not None or bool(self.user_monthly or self.organizations)
        return self.user_daily is not None or owner_id in self.user_monthly or owner_id in self.organizations


@dataclass(frozen=True)
class WorkspaceSettings:
    """固定一次派发或汇总所用的路由配置、预算默认值和共享额度。"""

    dispatch_enabled: bool
    followup_enabled: bool
    max_calls: int
    max_routing_calls: int | None
    workflow_max_calls: int
    max_tokens: int | None
    max_cost: Decimal | None
    currency: str
    default_output_tokens: int
    routing_embedding_id: int | None
    routing_top_k: int
    embedding_timeout: int
    shared_limits: SharedModelLimits

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "WorkspaceSettings":
        """在请求入口和 Worker 组装设置，供独立调用兼容部署默认值。"""
        source = config if config is not None else get_config()
        return cls(
            dispatch_enabled=source.WORKSPACE_CHAT_DISPATCH_ENABLED,
            followup_enabled=source.WORKSPACE_CHAT_FOLLOWUP_ENABLED,
            max_calls=source.WORKSPACE_CHAT_MAX_MODEL_CALLS,
            max_routing_calls=source.WORKSPACE_CHAT_MAX_ROUTING_CALLS,
            workflow_max_calls=source.WORKFLOW_MAX_MODEL_CALLS or source.WORKSPACE_CHAT_MAX_MODEL_CALLS,
            max_tokens=source.WORKSPACE_CHAT_MAX_RESERVED_TOKENS,
            max_cost=source.WORKSPACE_CHAT_MAX_RESERVED_COST,
            currency=source.WORKSPACE_CHAT_BUDGET_CURRENCY,
            default_output_tokens=source.AGENT_DEFAULT_MAX_OUTPUT_TOKENS,
            routing_embedding_id=source.WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID,
            routing_top_k=source.WORKSPACE_CHAT_ROUTING_TOP_K,
            embedding_timeout=source.KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS,
            shared_limits=SharedModelLimits.capture(source),
        )
