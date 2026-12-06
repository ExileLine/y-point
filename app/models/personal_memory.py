# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 13:05:55
# @Author  : yangyuexiong
# @File    : personal_memory.py

"""持久化用户独立管理的记忆、旧版本和使用设置。"""

from datetime import datetime

from sqlalchemy import JSON, Boolean, Index, Integer, String, Text, true
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import MemoryExtractionState, MemorySource
from app.models.base import CustomBaseModel, ShanghaiDateTime

MEMORY_DATETIME = ShanghaiDateTime().with_variant(DATETIME(fsp=6), "mysql")


class MemorySettings(CustomBaseModel):
    """维护账号独立开关、集合版本和清除边界。"""

    __table_name__ = "memory_settings"
    __table_args__ = (
        {
            "comment": "个人记忆设置与清除边界",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    owner_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="记忆所有者账号 ID")
    allow_extraction: Mapped[bool] = mapped_column(Boolean, default=False, comment="允许后台提炼")
    extraction_all_agents: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true(), comment="允许从全部可用 Agent 提炼")
    allow_use: Mapped[bool] = mapped_column(Boolean, default=False, comment="允许检索和注入")
    revision: Mapped[int] = mapped_column(Integer, default=0, comment="个人记忆管理集合版本")
    generation: Mapped[int] = mapped_column(Integer, default=0, comment="后台提炼的失效代次")
    cleared_at: Mapped[datetime | None] = mapped_column(MEMORY_DATETIME, comment="最近彻底清除的时间")
    extraction_since: Mapped[datetime | None] = mapped_column(MEMORY_DATETIME, comment="当前代次允许提炼的对话时间下界")


class MemoryExtractionAgent(CustomBaseModel):
    """保存账号选定的历史提炼来源。"""

    __table_name__ = "memory_extraction_agent"
    __table_args__ = (
        {
            "comment": "个人记忆提炼来源 Agent",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    owner_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="记忆所有者账号 ID")
    agent_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="已选择的提炼来源 Agent ID")


class PersonalMemory(CustomBaseModel):
    """保存用户可更正的个人记忆。"""

    __table_name__ = "personal_memory"
    __table_args__ = (
        Index("ix_yp_personal_memory_owner_updated", "owner_id", "updated_at", "id"),
        Index("ix_yp_personal_memory_origin", "source_run_id"),
        Index("ix_yp_personal_memory_expires", "expires_at"),
        {
            "comment": "个人记忆当前版本",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="记忆 ID")
    owner_id: Mapped[int] = mapped_column(Integer, comment="记忆所有者账号 ID")
    title: Mapped[str] = mapped_column(String(100), comment="记忆标题")
    memory_text: Mapped[str] = mapped_column(Text, comment="个人记忆正文")
    aliases: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), comment="本人设置的记忆检索别名")
    scope: Mapped[str] = mapped_column(String(16), comment="账号或指定 Agent 范围")
    agent_id: Mapped[int | None] = mapped_column(Integer, comment="范围绑定的 Agent ID")
    source: Mapped[str] = mapped_column(String(16), default=MemorySource.MANUAL, comment="记忆创建来源")
    version: Mapped[int] = mapped_column(Integer, default=1, comment="当前记忆版本")
    updated_at: Mapped[datetime] = mapped_column(MEMORY_DATETIME, comment="当前版本保存时间")
    source_run_id: Mapped[str | None] = mapped_column(String(36), comment="历史提炼的来源运行 ID")
    expires_at: Mapped[datetime | None] = mapped_column(MEMORY_DATETIME, comment="自动提炼内容的到期时间")
    embedding: Mapped[list[float] | None] = mapped_column(JSON(none_as_null=True), deferred=True, comment="当前记忆版本的归一化向量")
    embedding_space: Mapped[str | None] = mapped_column(String(64), comment="向量使用的嵌入模型与连接指纹")
    embedding_available_at: Mapped[datetime | None] = mapped_column(MEMORY_DATETIME, comment="嵌入任务可领取时间或租约截止")


class PersonalMemoryConflict(CustomBaseModel):
    """保存每条记忆最近一份需要所有者确认的提炼建议。"""

    __table_name__ = "personal_memory_conflict"
    __table_args__ = (
        Index("ix_yp_memory_conflict_owner", "owner_id"),
        Index("ix_yp_memory_conflict_origin", "source_run_id"),
        {
            "comment": "个人记忆待确认的冲突候选",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    memory_id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="候选对应的个人记忆 ID")
    id: Mapped[str] = mapped_column(String(36), comment="用于校验用户看过的候选 ID")
    owner_id: Mapped[int] = mapped_column(Integer, comment="记忆所有者账号 ID")
    memory_text: Mapped[str] = mapped_column(Text, comment="待确认的提炼原话")
    source_run_id: Mapped[str] = mapped_column(String(36), comment="提炼候选的来源运行 ID")
    expires_at: Mapped[datetime] = mapped_column(MEMORY_DATETIME, comment="待确认候选的到期时间")


class PersonalMemoryVersion(CustomBaseModel):
    """保存更正前的内容和范围。"""

    __table_name__ = "personal_memory_version"
    __table_args__ = (
        Index("ix_yp_personal_memory_version_owner", "owner_id"),
        {
            "comment": "个人记忆更正历史",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    memory_id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="记忆 ID")
    version: Mapped[int] = mapped_column(Integer, primary_key=True, comment="被替换的版本号")
    owner_id: Mapped[int] = mapped_column(Integer, comment="记忆所有者账号 ID")
    title: Mapped[str] = mapped_column(String(100), comment="旧版记忆标题")
    memory_text: Mapped[str] = mapped_column(Text, comment="旧版记忆正文")
    aliases: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), comment="旧版记忆检索别名")
    scope: Mapped[str] = mapped_column(String(16), comment="旧版记忆作用域")
    agent_id: Mapped[int | None] = mapped_column(Integer, comment="旧版范围绑定的 Agent ID")
    updated_at: Mapped[datetime] = mapped_column(MEMORY_DATETIME, comment="旧版本保存时间")


class MemoryExtractionJob(CustomBaseModel):
    """一轮已完成对话对应一个持久化提炼任务。"""

    __table_name__ = "memory_extraction_job"
    __table_args__ = (
        Index("ix_yp_memory_extract_ready", "state", "available_at", "run_id"),
        Index("ix_yp_memory_extract_owner", "owner_id"),
        {
            "comment": "个人记忆提炼任务和每轮提炼结果",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="来源运行 ID，同时作为幂等键")
    owner_id: Mapped[int] = mapped_column(Integer, comment="记忆所有者账号 ID")
    generation: Mapped[int] = mapped_column(Integer, comment="入队时的记忆提炼代次")
    state: Mapped[str] = mapped_column(String(16), default=MemoryExtractionState.PENDING, comment="任务状态")
    attempts: Mapped[int] = mapped_column(Integer, default=0, comment="已领取次数")
    available_at: Mapped[datetime] = mapped_column(MEMORY_DATETIME, comment="下次可领取时间，运行中为租约截止")
    lease: Mapped[str | None] = mapped_column(String(36), comment="本次任务租约标识")
    outcome: Mapped[str | None] = mapped_column(String(32), comment="脱敏任务结果或失败原因")
    candidate_count: Mapped[int] = mapped_column(Integer, default=0, comment="校验后的候选数量")
    conflict_count: Mapped[int] = mapped_column(Integer, default=0, comment="与现有记忆冲突的候选数量")
