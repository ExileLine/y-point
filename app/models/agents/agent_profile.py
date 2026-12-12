# @Time    : 2026-12-10 17:30:00
# @Author  : yangyuexiong
# @File    : agent_profile.py

from typing import Any

from sqlalchemy import BigInteger, Boolean, Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import AgentVisibility, PromptMergeStrategy
from app.models.base import CustomBaseModel


class AgentProfile(CustomBaseModel):
    """智能体配置主模型，统一管理基本信息、模型绑定、系统指令与运行设置。"""

    __table_name__ = "agent_profile"
    __table_args__ = (
        Index("uq_yp_agent_profile_uid", "agent_uid", unique=True),
        Index("uq_yp_agent_profile_code", "code", unique=True),
        Index("idx_yp_agent_profile_default", "is_default", "is_enabled", "is_deleted"),
        Index("idx_yp_agent_profile_owner", "owner_id", "visibility", "is_deleted"),
        {
            "comment": "智能体配置主表",
        },
    )

    agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="Agent 业务唯一标识")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="Agent 唯一编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="Agent 显示名称")
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="头像地址")
    description: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="职责简介")
    tags_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, comment="能力标签列表")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否为全局唯一默认主 Agent")
    visibility: Mapped[str] = mapped_column(String(32), nullable=False, default=AgentVisibility.PRIVATE, comment="可见范围")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    config_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="配置乐观锁版本号")
    model_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="主模型配置 UID")
    fallback_model_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="降级备用模型 UID")
    model_params_override_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="模型参数局部覆盖")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="系统指令正文")
    prompt_variables_schema_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="指令模板变量 Schema")
    prompt_merge_strategy: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=PromptMergeStrategy.APPEND_HARNESS,
        comment="与内置 Harness 指令合并策略",
    )
    runtime_settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="运行设置结构化配置")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="归属用户 ID")
