# @Time    : 2026-12-14 22:45:00
# @Author  : yangyuexiong
# @File    : prompt_template.py

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

COMMAND_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ThinkingModeLiteral = Literal["enabled", "auto", "disabled"]


def normalize_slash_command(raw: str) -> str:
    """规范化斜杠命令词：去除首尾空白与前导斜杠并转小写。"""
    cleaned = str(raw or "").strip().lstrip("/").strip().lower()
    if not COMMAND_PATTERN.match(cleaned):
        raise ValueError("命令词须以小写字母或数字开头，仅支持 a-z、0-9、下划线或短横线，长度 1-32 位")
    return cleaned


def normalize_subagent_uids(uids: list[str] | None) -> list[str]:
    """去重并截断预设协同子 Agent UID 列表（最多 5 个）。"""
    out: list[str] = []
    seen: set[str] = set()
    for raw in uids or []:
        uid = str(raw or "").strip()
        if uid and uid not in seen:
            seen.add(uid)
            out.append(uid)
        if len(out) >= 5:
            break
    return out


class PromptTemplateCreateIn(BaseModel):
    """创建快捷斜杠 Prompt 模板入参。"""

    command: str = Field(min_length=1, max_length=64, description="斜杠触发命令词（如 review）", examples=["review"])
    name: str = Field(min_length=1, max_length=128, description="模板标题", examples=["代码质量与安全审查"])
    description: str = Field(default="", max_length=512, description="简短用途说明")
    category: str = Field(default="通用", max_length=64, description="分类标签", examples=["研发"])
    content: str = Field(min_length=1, max_length=20000, description="模板正文（支持 {{占位符}}）")
    default_subagent_uids: list[str] = Field(default_factory=list, description="可选：选用模板时默认附带的 @ 子 Agent UID 列表")
    default_thinking_mode: ThinkingModeLiteral | None = Field(default=None, description="可选：选用模板时默认思考模式")
    is_shared: bool | None = Field(default=None, description="是否设为团队共享模板（仅管理员允许设为 true）")
    is_enabled: bool = Field(default=True, description="是否启用")

    @field_validator("command")
    @classmethod
    def _validate_command(cls, v: str) -> str:
        return normalize_slash_command(v)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("模板标题不能为空")
        return cleaned

    @field_validator("description")
    @classmethod
    def _validate_desc(cls, v: str) -> str:
        return (v or "").strip()

    @field_validator("category")
    @classmethod
    def _validate_category(cls, v: str) -> str:
        return (v or "").strip() or "通用"

    @field_validator("content")
    @classmethod
    def _validate_content(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("模板正文不能为空")
        return v

    @field_validator("default_subagent_uids")
    @classmethod
    def _validate_subagents(cls, v: list[str]) -> list[str]:
        return normalize_subagent_uids(v)


class PromptTemplateUpdateIn(BaseModel):
    """更新快捷斜杠 Prompt 模板入参。"""

    command: str | None = Field(default=None, min_length=1, max_length=64, description="斜杠触发命令词")
    name: str | None = Field(default=None, min_length=1, max_length=128, description="模板标题")
    description: str | None = Field(default=None, max_length=512, description="简短用途说明")
    category: str | None = Field(default=None, max_length=64, description="分类标签")
    content: str | None = Field(default=None, min_length=1, max_length=20000, description="模板正文")
    default_subagent_uids: list[str] | None = Field(default=None, description="预设协同子 Agent UID 列表")
    default_thinking_mode: ThinkingModeLiteral | None = Field(default=None, description="预设思考模式（传 null 可清空）")
    is_shared: bool | None = Field(default=None, description="是否设为团队共享（仅管理员允许切换）")
    is_enabled: bool | None = Field(default=None, description="是否启用")

    @field_validator("command")
    @classmethod
    def _validate_command(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return normalize_slash_command(v)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("模板标题不能为空")
        return cleaned

    @field_validator("description")
    @classmethod
    def _validate_desc(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return v.strip()

    @field_validator("category")
    @classmethod
    def _validate_category(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return v.strip() or "通用"

    @field_validator("content")
    @classmethod
    def _validate_content(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not v.strip():
            raise ValueError("模板正文不能为空")
        return v

    @field_validator("default_subagent_uids")
    @classmethod
    def _validate_subagents(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        return normalize_subagent_uids(v)
