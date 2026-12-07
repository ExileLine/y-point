# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 13:25:17
# @Author  : yangyuexiong
# @File    : workspace_thread.py

"""工作区私有主对话。"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import JSON, BigInteger, Boolean, Date, Index, Integer, Numeric, String, Text, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime, shanghai_now


class WorkspaceThread(CustomBaseModel):
    __table_name__ = "workspace_thread"
    __table_args__ = (
        Index("ix_yp_workspace_thread_directory", "owner_id", "is_deleted", "archived", "updated_at", "id"),
        Index("ix_yp_workspace_thread_retention", "is_deleted", "updated_at", "id"),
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
    budget_from_turn: Mapped[int] = mapped_column(Integer, default=1, server_default="1", comment="开始强制工作区预算的轮次")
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


class WorkspaceDispatchProjection(CustomBaseModel):
    """保存历史页需要的派发内容，由源记录的写入事务维护。"""

    __table_name__ = "workspace_dispatch_projection"
    __table_args__ = (
        {
            "comment": "工作区历史派发内容投影",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    thread_id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="主对话 ID")
    turn: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="主轮次序号")
    mode: Mapped[str] = mapped_column(String(24), comment="协同模式")
    message: Mapped[str] = mapped_column(Text, comment="用户原始问题")
    fallback_run_id: Mapped[str | None] = mapped_column(String(36), comment="普通对话使用的独立 Run ID")
    coordination: Mapped[str | None] = mapped_column(String(24), comment="本轮协作状态")
    routing: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="历史引用、目录和工作流信息")
    followup: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="成员补证记录")
    summary: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="综合答复及其来源")


class WorkspaceMemberProjection(CustomBaseModel):
    """保存历史页需要的工作区成员运行状态。"""

    __table_name__ = "workspace_member_projection"
    __table_args__ = (
        Index("ix_yp_workspace_member_projection_session", "session_id"),
        {
            "comment": "工作区历史成员运行投影",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="成员运行 ID")
    session_id: Mapped[str] = mapped_column(String(36), comment="成员子会话 ID")
    state: Mapped[str] = mapped_column(String(32), comment="成员运行状态")
    model_id: Mapped[int | None] = mapped_column(Integer, comment="运行时模型 ID")
    workspace_step: Mapped[int | None] = mapped_column(Integer, comment="工作区串行步骤序号")
    workspace_predecessor_id: Mapped[str | None] = mapped_column(String(36), comment="需要成功完成的前序运行 ID")
    failure_code: Mapped[str | None] = mapped_column(String(32), comment="脱敏运行故障类别")


class WorkspaceSnapshotRevision(CustomBaseModel):
    """为可能改变授权快照的写入维护事务修订号。"""

    __table_name__ = "workspace_snapshot_revision"
    __table_args__ = (
        {
            "comment": "工作区快照修订号",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    scope: Mapped[str] = mapped_column(String(36), primary_key=True, comment="主对话 ID、用户授权或全局资源目录作用域")
    revision: Mapped[int] = mapped_column(BigInteger, comment="提交后可见的累计修订号")


class WorkspacePageProjection(CustomBaseModel):
    """保存通过权限复核的历史页，供多个 API 进程复用。"""

    __table_name__ = "workspace_page_projection"
    __table_args__ = (
        {
            "comment": "工作区历史页内容投影",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    thread_id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="主对话 ID")
    slot: Mapped[int] = mapped_column(Integer, primary_key=True, comment="分页缓存槽位，0 保留给默认首页")
    fingerprint: Mapped[str] = mapped_column(String(64), comment="绑定用户、对话及授权修订的快照摘要")
    payload: Mapped[dict] = mapped_column(JSON, comment="已完成授权过滤的历史页")


class WorkspaceTurnProjection(CustomBaseModel):
    """保存影响分页和显示编号的历史轮次来源。"""

    __table_name__ = "workspace_turn_projection"
    __table_args__ = (
        {
            "comment": "工作区历史轮次分页投影",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    thread_id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="主对话 ID")
    turn: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="主轮次序号")
    source_id: Mapped[str] = mapped_column(String(48), primary_key=True, comment="轮次中派发或子会话的来源键")
    owner_id: Mapped[int | None] = mapped_column(Integer, comment="子会话所有者 ID，派发由主对话所有者继承")
    page_visible: Mapped[bool] = mapped_column(Boolean, comment="本来源是否仍出现在历史页")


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
    max_routing_calls: Mapped[int | None] = mapped_column(Integer, comment="路由模型请求数量子上限")
    routing_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0", comment="已预留的路由模型请求数量")
    max_tokens: Mapped[int | None] = mapped_column(BigInteger, comment="预留 Token 上限")
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, default=0, comment="已预留 Token 上界")
    max_cost: Mapped[Decimal | None] = mapped_column(Numeric(24, 12), comment="预留估算成本上限")
    reserved_cost: Mapped[Decimal] = mapped_column(Numeric(24, 12), default=Decimal(0), comment="已预留估算成本上界")
    currency: Mapped[str] = mapped_column(String(3), comment="估算成本币种")


class WorkspaceModelReservation(CustomBaseModel):
    """保存每次供应商请求的预留和结算状态。"""

    __table_name__ = "workspace_model_reservation"
    __table_args__ = (
        Index("ix_yp_workspace_model_reservation_turn", "thread_id", "turn"),
        Index("ix_yp_workspace_model_reservation_pending", "settled", "conservative", "expires_at"),
        Index("ix_yp_workspace_model_reservation_owner", "owner_id"),
        Index("ix_yp_workspace_model_reservation_run", "run_id"),
        {
            "comment": "工作区模型请求预留明细",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="模型调用预留 ID")
    thread_id: Mapped[str | None] = mapped_column(String(36), comment="主对话 ID")
    turn: Mapped[int | None] = mapped_column(Integer, comment="主轮次序号")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, comment="费用归属用户 ID，无法追溯的历史记录为空")
    owner_budget_date: Mapped[date | None] = mapped_column(Date, comment="占用用户额度的上海日期，未占用时为空")
    owner_budget_month: Mapped[date | None] = mapped_column(Date, comment="占用用户额度的上海自然月首日")
    billing_organization_id: Mapped[str | None] = mapped_column(String(64), comment="预留时的模型计费组织标识，未占用时为空")
    organization_budget_date: Mapped[date | None] = mapped_column(Date, comment="占用组织额度的上海日期，未占用时为空")
    currency: Mapped[str | None] = mapped_column(String(3), comment="记账币种，无法追溯时为空")
    tokens: Mapped[int] = mapped_column(BigInteger, comment="当前记账的 Token 数")
    cost: Mapped[Decimal] = mapped_column(Numeric(24, 12), comment="当前记账的估算成本")
    estimated_tokens: Mapped[int | None] = mapped_column(BigInteger, comment="调用开始时预留的 Token 数")
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(24, 12), comment="调用开始时预留的估算成本")
    input_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), comment="预留时每百万输入 Token 价格")
    output_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), comment="预留时每百万输出 Token 价格")
    settled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), comment="是否已经按供应商用量结算")
    conservative: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), comment="已按预留额结束未知调用")
    run_id: Mapped[str | None] = mapped_column(String(36), comment="本次调用所属运行 ID")
    lease_token: Mapped[str | None] = mapped_column(String(36), comment="发起调用时的运行租约令牌")
    expires_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), comment="独立路由和汇总的最晚结算时间")


class ModelUserDailyBudget(CustomBaseModel):
    """保存用户当天的执行模型预留与结算总量。"""

    __table_name__ = "model_user_daily_budget"
    __table_args__ = (
        {
            "comment": "用户模型调用日额度",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, comment="费用归属用户 ID")
    budget_date: Mapped[date] = mapped_column(Date, primary_key=True, comment="上海记账日期")
    tokens: Mapped[int] = mapped_column(BigInteger, comment="已结算和仍占用的预留 Token 总数")


class ModelUserMonthlyBudget(CustomBaseModel):
    """保存同一账号的自然月执行模型用量。"""

    __table_name__ = "model_user_monthly_budget"
    __table_args__ = (
        {
            "comment": "用户模型调用月额度",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, comment="费用归属用户 ID")
    budget_date: Mapped[date] = mapped_column(Date, primary_key=True, comment="上海自然月首日")
    tokens: Mapped[int] = mapped_column(BigInteger, comment="已结算和仍占用的预留 Token 总数")


class ModelOrganizationDailyBudget(CustomBaseModel):
    """保存计费组织当天共享的执行模型预留与结算总量。"""

    __table_name__ = "model_organization_daily_budget"
    __table_args__ = (
        {
            "comment": "组织模型调用日额度",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    organization_id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="模型计费组织标识")
    budget_date: Mapped[date] = mapped_column(Date, primary_key=True, comment="上海记账日期")
    tokens: Mapped[int] = mapped_column(BigInteger, comment="已结算和仍占用的预留 Token 总数")
