# @Time    : 2026-12-15 10:05:00
# @Author  : yangyuexiong
# @File    : automation.py

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

TriggerTypeLiteral = Literal["cron", "interval", "date", "webhook"]
SessionModeLiteral = Literal["new_session", "fixed_session"]
WebhookTypeLiteral = Literal["none", "feishu", "wecom", "dingtalk", "slack", "custom"]
NotifyPolicyLiteral = Literal["always", "on_error", "on_keyword"]
ThinkingModeLiteral = Literal["enabled", "auto", "disabled"]


def _normalize_string_list(items: list[str] | None, *, limit: int = 10) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        val = str(raw or "").strip()
        if val and val not in seen:
            seen.add(val)
            out.append(val)
        if len(out) >= limit:
            break
    return out


class ScheduledTaskCreateIn(BaseModel):
    """创建定时自动化 Agent 任务入参。"""

    name: str = Field(min_length=1, max_length=128, description="任务名称", examples=["每日 AI 架构晨报"])
    description: str = Field(default="", max_length=512, description="任务用途说明")
    agent_uid: str = Field(min_length=1, max_length=64, description="执行该任务的目标 Agent UID")
    team_uid: str | None = Field(default=None, max_length=64, description="可选：绑定执行该任务的智能体团队 UID")
    model_uid: str | None = Field(default=None, max_length=64, description="可选：临时覆盖使用的模型 UID")
    apply_model_to_subagents: bool = Field(default=True, description="指定模型时是否同步覆盖团队成员与子 Agent 模型")
    prompt: str = Field(min_length=1, max_length=20000, description="每次触发时下发给 Agent 的任务指令")
    thinking_mode: ThinkingModeLiteral = Field(default="auto", description="思考模式（enabled / auto / disabled）")
    enable_web_search: bool = Field(default=True, description="是否允许本次任务使用内置联网搜索与网页抓取")
    extra_subagent_uids: list[str] = Field(default_factory=list, description="可选：默认 @ 点名协同的子 Agent UID 列表")

    trigger_type: TriggerTypeLiteral = Field(default="cron", description="调度类型（cron / interval / date / webhook）")
    cron_expression: str | None = Field(default=None, max_length=128, description="5 段 Cron 表达式（如 30 8 * * *）")
    interval_minutes: int | None = Field(default=None, ge=1, le=10080, description="周期执行间隔（分钟，1-10080）")
    run_at: str | None = Field(default=None, max_length=32, description="一次性执行时间（YYYY-MM-DD HH:MM:SS）")
    timezone: str = Field(default="Asia/Shanghai", max_length=64, description="调度时区")
    inbound_secret: str | None = Field(default=None, max_length=512, description="可选：Inbound Webhook HMAC-SHA256 验签密钥")

    session_mode: SessionModeLiteral = Field(default="new_session", description="会话模式（new_session / fixed_session）")
    webhook_type: WebhookTypeLiteral = Field(default="none", description="推送通道类型")
    webhook_url: str | None = Field(default=None, max_length=2048, description="群机器人 Webhook URL")
    webhook_secret: str | None = Field(default=None, max_length=512, description="可选：加签密钥（飞书/钉钉/自定义）")
    notify_policy: NotifyPolicyLiteral = Field(default="always", description="推送策略（always / on_error / on_keyword）")
    notify_keywords: list[str] = Field(default_factory=list, description="命中关键词推送列表")
    auto_share_on_notify: bool = Field(default=False, description="群机器人推送时自动生成免登录只读报告分享链接")
    share_expires_in_days: int | None = Field(default=7, ge=1, le=365, description="自动生成分享链接有效天数（空为永久）")
    is_enabled: bool = Field(default=True, description="是否立即启用定时调度")

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("任务名称不能为空")
        return s

    @field_validator("prompt")
    @classmethod
    def _clean_prompt(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("任务指令 prompt 不能为空")
        return v.strip()

    @field_validator("extra_subagent_uids")
    @classmethod
    def _clean_subagents(cls, v: list[str]) -> list[str]:
        return _normalize_string_list(v, limit=5)

    @field_validator("notify_keywords")
    @classmethod
    def _clean_keywords(cls, v: list[str]) -> list[str]:
        return _normalize_string_list(v, limit=20)

    @model_validator(mode="after")
    def _validate_schedule_and_webhook(self) -> "ScheduledTaskCreateIn":
        if self.trigger_type == "cron":
            if not (self.cron_expression or "").strip():
                raise ValueError("Cron 模式必须提供 5 段 cron_expression（如 30 8 * * *）")
        elif self.trigger_type == "interval":
            if not self.interval_minutes:
                raise ValueError("固定间隔模式必须提供 interval_minutes")
        elif self.trigger_type == "date":
            raw_at = (self.run_at or "").strip()
            if not raw_at:
                raise ValueError("一次性定时模式必须提供 run_at（YYYY-MM-DD HH:MM:SS）")
            datetime.strptime(raw_at, "%Y-%m-%d %H:%M:%S")

        if self.webhook_type != "none" and not (self.webhook_url or "").strip():
            raise ValueError("启用群机器人推送时必须填写 webhook_url")
        return self


class ScheduledTaskUpdateIn(BaseModel):
    """更新定时自动化 Agent 任务入参（支持部分字段更新）。"""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    agent_uid: str | None = Field(default=None, min_length=1, max_length=64)
    team_uid: str | None = Field(default=None, max_length=64)
    model_uid: str | None = Field(default=None, max_length=64)
    apply_model_to_subagents: bool | None = Field(default=None)
    prompt: str | None = Field(default=None, min_length=1, max_length=20000)
    thinking_mode: ThinkingModeLiteral | None = Field(default=None)
    enable_web_search: bool | None = Field(default=None)
    extra_subagent_uids: list[str] | None = Field(default=None)

    trigger_type: TriggerTypeLiteral | None = Field(default=None)
    cron_expression: str | None = Field(default=None, max_length=128)
    interval_minutes: int | None = Field(default=None, ge=1, le=10080)
    run_at: str | None = Field(default=None, max_length=32)
    timezone: str | None = Field(default=None, max_length=64)
    inbound_secret: str | None = Field(default=None, max_length=512)
    clear_inbound_secret: bool = Field(default=False, description="是否清空已保存的 Inbound Webhook 验签密钥")

    session_mode: SessionModeLiteral | None = Field(default=None)
    webhook_type: WebhookTypeLiteral | None = Field(default=None)
    webhook_url: str | None = Field(default=None, max_length=2048)
    webhook_secret: str | None = Field(default=None, max_length=512)
    clear_webhook_secret: bool = Field(default=False, description="是否清空已保存的加签密钥")
    notify_policy: NotifyPolicyLiteral | None = Field(default=None)
    notify_keywords: list[str] | None = Field(default=None)
    auto_share_on_notify: bool | None = Field(default=None)
    share_expires_in_days: int | None = Field(default=None, ge=1, le=365)
    is_enabled: bool | None = Field(default=None)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("任务名称不能为空")
        return s

    @field_validator("prompt")
    @classmethod
    def _clean_prompt(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not v.strip():
            raise ValueError("任务指令 prompt 不能为空")
        return v.strip()

    @field_validator("extra_subagent_uids")
    @classmethod
    def _clean_subagents(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        return _normalize_string_list(v, limit=5)

    @field_validator("notify_keywords")
    @classmethod
    def _clean_keywords(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        return _normalize_string_list(v, limit=20)


class WebhookTestIn(BaseModel):
    """测试群机器人 Webhook 连通性入参（留空字段沿用任务已保存配置）。"""

    webhook_type: WebhookTypeLiteral | None = Field(default=None)
    webhook_url: str | None = Field(default=None, max_length=2048)
    webhook_secret: str | None = Field(default=None, max_length=512)
