# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 13:25:17
# @Author  : yangyuexiong
# @File    : workspace_thread.py

"""工作区私有主对话。"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, BigInteger, Boolean, Index, Integer, Numeric, String, Text, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime, shanghai_now


class WorkspaceThread(CustomBaseModel):
    __table_name__ = "workspace_thread"
    __table_args__ = (
        {
            "comment": "工作区私有主对话",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="主对话 ID")
    owner_id: Mapped[int] = mapped_column(Integer, index=True, comment="主对话所属用户 ID")
    title: Mapped[str] = mapped_column(String(128), comment="主对话标题")
    title_pending: Mapped[bool] = mapped_column(Boolean, default=True, comment="是否等待首轮生成标题")
    archived: Mapped[bool] = mapped_column(Boolean, default=False, comment="是否归档")
    is_deleted: Mapped[int] = mapped_column(Integer, default=0, comment="逻辑删除标记")
    model_id: Mapped[int | None] = mapped_column(Integer, comment="普通对话选定的模型 ID")
    version: Mapped[int] = mapped_column(Integer, default=1, comment="主对话提交版本")
    updated_at: Mapped[datetime] = mapped_column(ShanghaiDateTime(), default=shanghai_now, onupdate=shanghai_now, comment="最近更新时间")


class WorkspaceDispatch(CustomBaseModel):
    __table_name__ = "workspace_dispatch"
    __table_args__ = (
        UniqueConstraint("thread_id", "request_id", name="uq_yp_workspace_dispatch_request"),
        Index("uq_yp_workspace_dispatch_fallback_run", "fallback_run_id", unique=True),
        Index("ix_yp_workspace_dispatch_coordination", "coordination", "lease_until"),
        {
            "comment": "主对话语义分发记录",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    thread_id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="主对话 ID")
    turn: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="主轮次序号")
    request_id: Mapped[str] = mapped_column(String(36), comment="客户端提交 UUID")
    fingerprint: Mapped[str] = mapped_column(String(64), comment="完整请求摘要")
    mode: Mapped[str] = mapped_column(String(24), comment="协同模式")
    message: Mapped[str] = mapped_column(Text, comment="用户原始问题")
    fallback_run_id: Mapped[str | None] = mapped_column(String(36), comment="普通对话使用的独立 Run ID")
    coordination: Mapped[str | None] = mapped_column(String(24), comment="待处理、已完成或已取消的协作状态")
    allow_followup: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), comment="是否允许本轮成员发起补证")
    routing: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="路由版本、选中成员与历史引用")
    followup: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="成员补证请求及追加任务记录")
    summary: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="附来源的综合答复与缺项")
    lease_token: Mapped[str | None] = mapped_column(String(36), comment="汇总 Worker 的租约令牌")
    lease_until: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), comment="汇总租约截止时间")


class WorkspaceTurnBudget(CustomBaseModel):
    """按主对话版本固定供应商请求额度。"""

    __table_name__ = "workspace_turn_budget"
    __table_args__ = (
        {
            "comment": "工作区整轮模型请求额度",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    thread_id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="主对话 ID")
    turn: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="主轮次序号")
    max_calls: Mapped[int] = mapped_column(Integer, comment="模型请求数量上限")
    calls: Mapped[int] = mapped_column(Integer, default=0, comment="已预留的模型请求数量")
    max_tokens: Mapped[int | None] = mapped_column(BigInteger, comment="预留 Token 上限")
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, default=0, comment="已预留 Token 上界")
    max_cost: Mapped[Decimal | None] = mapped_column(Numeric(24, 12), comment="预留估算成本上限")
    reserved_cost: Mapped[Decimal] = mapped_column(Numeric(24, 12), default=Decimal(0), comment="已预留估算成本上界")
    currency: Mapped[str] = mapped_column(String(3), comment="估算成本币种")
