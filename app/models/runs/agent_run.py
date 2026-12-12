# @Time    : 2026-12-10 15:57:00
# @Author  : yangyuexiong
# @File    : agent_run.py

from datetime import datetime
from typing import Any

from sqlalchemy import Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import RunKind, RunState, RunTriggerType, ThinkingMode
from app.models.base import CustomBaseModel, ShanghaiDateTime


class AgentRun(CustomBaseModel):
    """Agent 运行实例模型，支持主/子 Agent 树形执行与配置快照。"""

    __table_name__ = "agent_run"
    __table_args__ = (
        Index("uq_yp_agent_run_uid", "run_uid", unique=True),
        Index("idx_yp_agent_run_session", "session_uid", "create_time"),
        Index("idx_yp_agent_run_session_kind", "session_uid", "run_kind", "is_deleted", "id"),
        Index("idx_yp_agent_run_root", "root_run_uid", "depth", "create_time"),
        Index("idx_yp_agent_run_parent", "parent_run_uid"),
        Index("idx_yp_agent_run_idempotency", "session_uid", "idempotency_key"),
        {
            "comment": "Agent 运行实例表（支持主/子 Run 树）",
        },
    )

    run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="运行实例业务唯一标识")
    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属会话 UID")
    root_run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="顶层根 Run UID")
    parent_run_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="直接父 Run UID")
    parent_tool_call_id: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="触发本子 Run 的父级工具调用 ID")
    agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="执行本 Run 的 Agent UID")
    agent_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="执行时刻的 Agent 名称快照")
    run_kind: Mapped[str] = mapped_column(String(32), nullable=False, default=RunKind.ROOT, comment="运行层级类型")
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="子 Agent 递归深度")
    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False, default=RunTriggerType.USER_MESSAGE, comment="运行触发来源")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=RunState.QUEUED, comment="运行生命周期状态")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="客户端提交幂等键")
    thinking_mode: Mapped[str] = mapped_column(String(32), nullable=False, default=ThinkingMode.AUTO, comment="本次运行生效的思考模式")
    input_payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="运行入参快照")
    agent_config_snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="Agent 配置快照")
    output_summary: Mapped[str | None] = mapped_column(Text, nullable=True, comment="运行结果摘要")
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="失败归因错误码")
    error_message: Mapped[str | None] = mapped_column(String(1024), nullable=True, comment="面向前端的脱敏错误说明")
    error_detail_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="内部排障错误上下文")
    step_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="已执行模型推理步数")
    usage_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="累计 Token 与用量统计")
    resumed_from_run_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="失败续聊或重试来源 Run UID")
    started_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="开始执行时间")
    finished_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="进入终态时间")
