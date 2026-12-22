# @Time    : 2026-12-15 10:00:00
# @Author  : yangyuexiong
# @File    : scheduled_task.py

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Index, Integer, JSON, String, Text, false, text, true
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime


class ScheduledTask(CustomBaseModel):
    """定时自动化 Agent 任务与群机器人 Webhook 推送配置持久化模型。"""

    __table_name__ = "scheduled_task"
    __table_args__ = (
        Index("uq_yp_scheduled_task_uid", "task_uid", unique=True),
        Index("idx_yp_scheduled_task_owner_enabled", "owner_id", "is_enabled"),
        Index("idx_yp_scheduled_task_agent", "agent_uid"),
        Index("idx_yp_scheduled_task_team", "team_uid"),
        Index("uq_yp_scheduled_task_inbound_hash", "inbound_token_hash", unique=True),
        {
            "comment": "定时自动化 Agent 任务与 Webhook 推送配置表",
        },
    )

    task_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="定时自动化任务业务唯一标识")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="创建与归属用户 ID")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="任务名称")
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="", comment="任务用途说明")
    agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="执行该任务的目标 Agent UID")
    team_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="可选：绑定执行该任务的智能体团队 UID")
    model_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="可选：临时覆盖使用的模型 UID")
    apply_model_to_subagents: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="指定模型时是否同步覆盖子 Agent 与团队成员模型",
    )
    prompt: Mapped[str] = mapped_column(Text, nullable=False, comment="每次触发时下发给 Agent 的自然语言任务指令")
    thinking_mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="auto",
        server_default=text("'auto'"),
        comment="思考模式（enabled / auto / disabled）",
    )
    enable_web_search: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="是否允许本次任务使用内置联网搜索与网页抓取",
    )
    extra_subagent_uids_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment="可选：每次触发时默认 @ 点名协同的子 Agent UID 列表",
    )
    trigger_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="cron",
        server_default=text("'cron'"),
        comment="调度类型（cron / interval / date / webhook）",
    )
    cron_expression: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="标准 5 段 Cron 表达式")
    interval_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="周期执行间隔（分钟）")
    run_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="一次性执行时间（date 模式）")
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Asia/Shanghai",
        server_default=text("'Asia/Shanghai'"),
        comment="调度时区",
    )
    session_mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="new_session",
        server_default=text("'new_session'"),
        comment="会话模式（new_session 每次新建 / fixed_session 固定复用）",
    )
    fixed_session_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="固定复用的目标会话 UID")
    webhook_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="none",
        server_default=text("'none'"),
        comment="推送通道类型（none / feishu / wecom / dingtalk / slack / custom）",
    )
    webhook_url_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True, comment="加密存储的群机器人 Webhook URL")
    webhook_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True, comment="加密存储的加签密钥")
    inbound_token_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="Inbound Webhook 触发令牌 SHA-256 哈希",
    )
    inbound_token_encrypted: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="Fernet 加密存储的 Inbound Webhook 触发令牌",
    )
    inbound_secret_encrypted: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="可选：加密存储的 Inbound Webhook HMAC 验签密钥",
    )
    notify_policy: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="always",
        server_default=text("'always'"),
        comment="推送策略（always / on_error / on_keyword）",
    )
    notify_keywords_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment="命中关键词推送列表",
    )
    auto_share_on_notify: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="触发群推送时是否自动生成免登录只读报告分享链接",
    )
    share_expires_in_days: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=7,
        server_default=text("7"),
        comment="自动生成只读分享链接的有效天数（空为永久）",
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="是否启用定时调度",
    )
    run_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
        comment="累计触发运行次数",
    )
    last_run_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="最近一次执行生成的 Run UID")
    last_session_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="最近一次执行所属会话 UID")
    last_run_state: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="最近一次执行状态")
    last_run_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="最近一次触发时间")
    last_run_summary: Mapped[str | None] = mapped_column(Text, nullable=True, comment="最近一次执行结果摘要或报错信息")
    last_notify_status: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="最近一次 Webhook 推送状态")
    last_notify_error: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="最近一次 Webhook 推送失败原因")
