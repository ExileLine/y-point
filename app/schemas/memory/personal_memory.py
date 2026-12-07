# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 13:05:55
# @Author  : yangyuexiong
# @File    : personal_memory.py

"""定义个人记忆输入、版本与开关的接口契约。"""

from datetime import datetime
from typing import Annotated, Literal
from unicodedata import normalize
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.core.enums import MemoryConflictDecision, MemoryRetrievalStatus, MemoryScope, MemorySource, MemoryState, MemoryUseMode


def valid_memory_text(value: str) -> str:
    """拒绝数据库无法稳定保存的空字符与独立代理码点。"""
    if "\x00" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("记忆文本包含无效字符")
    return value


Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100), AfterValidator(valid_memory_text)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000), AfterValidator(valid_memory_text)]


def normalize_memory_phrase(value: str) -> str:
    """将全角字符、大小写和连续空白统一为可比较的短语。"""
    return " ".join(normalize("NFKC", value).casefold().split())


MemoryAlias = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=40), AfterValidator(valid_memory_text)]


class MemoryFields(BaseModel):
    """创建和更正可由用户填写的字段。"""

    model_config = ConfigDict(extra="forbid")

    title: Title = Field(description="记忆标题", examples=["周报格式"])
    memory_text: Body = Field(description="记忆正文，最多 2000 字符", examples=["使用进展、风险、下一步三段式。"])
    aliases: list[MemoryAlias] = Field(default_factory=list, max_length=8, description="本人设置的检索别名", examples=[["每周汇报落款"]])
    scope: MemoryScope = Field(default=MemoryScope.ACCOUNT, description="账号或指定 Agent 范围", examples=["account"])
    agent_id: int | None = Field(default=None, ge=1, le=2147483647, description="指定 Agent 范围的 Agent ID", examples=[None])

    @field_validator("aliases")
    @classmethod
    def validate_aliases(cls, aliases: list[str]) -> list[str]:
        """拒绝规范化后过短或重复的别名。"""
        phrases = [normalize_memory_phrase(alias) for alias in aliases]
        if any(len(phrase) < 2 for phrase in phrases) or len(set(phrases)) != len(phrases):
            raise ValueError("记忆别名须至少包含两个字符且不能重复")
        return aliases

    @model_validator(mode="after")
    def validate_scope(self):
        """只在指定 Agent 范围时接收 Agent ID。"""
        if (self.scope == MemoryScope.AGENT) != (self.agent_id is not None):
            raise ValueError("指定 Agent 范围必须提供 Agent ID")
        return self


class MemoryCorrection(MemoryFields):
    """更正时声明用户看到的记忆版本。"""

    expected_version: int = Field(ge=1, description="开始编辑时读取的记忆版本", examples=[1])


class MemoryConflictReview(BaseModel):
    """绑定用户确认时看到的记忆版本与候选。"""

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1, description="查看候选时读取的记忆版本", examples=[1])
    conflict_id: UUID = Field(description="查看时返回的待确认候选 ID", examples=["58bee44d-e6ac-4e8e-bd54-97707232ef1a"])
    decision: MemoryConflictDecision = Field(description="采用新内容或保留当前记忆", examples=["accept", "dismiss"])


class MemoryConflictOut(BaseModel):
    """所有者可以查看的待确认提炼建议。"""

    model_config = ConfigDict(from_attributes=True)

    id: str = Field(description="待确认候选 ID", examples=["58bee44d-e6ac-4e8e-bd54-97707232ef1a"])
    memory_text: str = Field(description="从用户原话提炼的建议正文", examples=["今后周报先列风险。"])
    expires_at: datetime = Field(description="候选到期时间（上海时间）", examples=["2027-01-01T09:00:00"])


class MemoryVersionOut(BaseModel):
    """可查看的记忆内容版本。"""

    model_config = ConfigDict(from_attributes=True)

    title: str = Field(description="此版本的记忆标题", examples=["周报格式"])
    memory_text: str = Field(description="此版本的记忆正文", examples=["三段式"])
    aliases: list[str] = Field(default_factory=list, description="此版本的检索别名", examples=[[]])
    scope: MemoryScope = Field(description="此版本的使用范围", examples=["account"])
    agent_id: int | None = Field(description="此版本关联的 Agent ID", examples=[None])
    version: int = Field(description="记忆版本号", examples=[1])
    updated_at: datetime = Field(description="此版本的保存时间（上海时间）", examples=["2026-12-01T13:05:55"])


    @field_validator("aliases", mode="before")
    @classmethod
    def empty_aliases(cls, value):
        """早于别名功能的版本视为空列表。"""
        return [] if value is None else value


class MemoryOut(MemoryVersionOut):
    """当前可由本人管理的记忆。"""

    id: str = Field(description="记忆 ID", examples=["58bee44d-e6ac-4e8e-bd54-97707232ef1a"])
    source: MemorySource = Field(description="记忆创建来源", examples=["manual"])
    state: MemoryState = Field(description="使用范围当前是否有效", examples=["active"])
    agent_name: str | None = Field(description="当前有权查看的 Agent 名称", examples=[None])
    source_run_id: str | None = Field(default=None, description="历史提炼的来源运行", examples=[None])
    expires_at: datetime | None = Field(default=None, description="提炼记忆的到期时间", examples=[None])
    pending_conflict: MemoryConflictOut | None = Field(default=None, description="等待所有者确认的建议", examples=[None])


class MemoryExportItem(MemoryVersionOut):
    """导出当前记忆及其用户可读字段。"""

    id: str = Field(description="记忆 ID", examples=["58bee44d-e6ac-4e8e-bd54-97707232ef1a"])
    source: MemorySource = Field(description="记忆来源", examples=["manual"])
    expires_at: datetime | None = Field(description="提炼记忆的到期时间", examples=[None])


class MemoryExport(BaseModel):
    """当前账号的 JSON 记忆导出文件。"""

    schema_version: Literal[1] = Field(default=1, description="导出格式版本", examples=[1])
    items: list[MemoryExportItem] = Field(description="全部当前有效记忆", examples=[[]])


class MemoryPage(BaseModel):
    """分页返回当前账号的记忆。"""

    items: list[MemoryOut] = Field(description="当前页记忆", examples=[[]])
    total: int = Field(description="记忆总数", examples=[0])


class MemoryVersionPage(BaseModel):
    """分页返回当前记忆的更正历史。"""

    items: list[MemoryVersionOut] = Field(description="当前页更正历史", examples=[[]])
    total: int = Field(description="历史版本总数", examples=[0])


class MemoryPreferencesUpdate(BaseModel):
    """替换两个独立的个人记忆开关。"""

    model_config = ConfigDict(extra="forbid")

    allow_extraction: bool = Field(strict=True, description="是否允许从可见历史提炼记忆", examples=[False])
    allow_use: bool = Field(strict=True, description="是否允许检索和注入记忆", examples=[False])
    extraction_agent_ids: list[Annotated[int, Field(strict=True, ge=1, le=2147483647)]] | None = Field(
        default=None,
        description="提炼来源 Agent ID，null 表示全部，省略则保留已有范围",
        examples=[[20, 21], None],
    )
    expected_revision: int = Field(ge=0, description="客户端持有的个人记忆集合版本", examples=[0])


class MemorySettingsOut(BaseModel):
    """返回开关、集合版本和可见清除边界。"""

    model_config = ConfigDict(from_attributes=True)

    allow_extraction: bool = Field(default=False, description="是否允许提炼", examples=[False])
    allow_use: bool = Field(default=False, description="是否允许检索和注入", examples=[False])
    extraction_agent_ids: list[int] | None = Field(default=None, description="选定的提炼来源 Agent ID，null 表示全部", examples=[[20], None])
    revision: int = Field(default=0, description="集合版本", examples=[0])
    generation: int = Field(default=0, description="提炼失效代次", examples=[0])
    cleared_at: datetime | None = Field(default=None, description="最近彻底清除时间（上海时间）", examples=[None])


class MemoryRetrievalReference(BaseModel):
    """可公开给当前 Run 所有者的有效记忆来源。"""

    model_config = ConfigDict(from_attributes=True)

    id: str = Field(description="当前记忆 ID", examples=["58bee44d-e6ac-4e8e-bd54-97707232ef1a"])
    version: int = Field(description="参与模型请求的版本", examples=[1])
    title: str = Field(description="该版本的标题", examples=["周报签名"])
    source: MemorySource = Field(description="记忆来源", examples=["manual"])
    scope: MemoryScope = Field(description="使用范围", examples=["account"])


class MemoryRetrievalOut(BaseModel):
    """运行内的检索记录及当前仍有效的来源。"""

    sequence: int = Field(description="记录序号，可作为下一页游标", examples=[5])
    call_id: str = Field(description="处理过程中的工具调用 ID", examples=["58bee44d-e6ac-4e8e-bd54-97707232ef1a"])
    status: MemoryRetrievalStatus = Field(description="结合实际模型请求和当前权限计算的状态", examples=["hit"])
    references: list[MemoryRetrievalReference] = Field(description="请求模型时采用且当前仍有效的记忆引用", examples=[[]])
    mode: MemoryUseMode = Field(default=MemoryUseMode.SEARCH, description="显式检索或自动注入", examples=["automatic"])


class MemoryRetrievalResponse(BaseModel):
    """个人记忆检索记录接口的响应。"""

    code: int = Field(description="响应业务码", examples=[200])
    message: str = Field(description="响应消息", examples=["success"])
    data: list[MemoryRetrievalOut] = Field(description="当前页的检索记录", examples=[[]])
