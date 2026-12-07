# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 21:58:12
# @Author  : yangyuexiong
# @File    : agent_run.py

"""持久化运行任务及其调度状态。"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, Index, Integer, Numeric, String, Text, UniqueConstraint, func, select, text
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.core.agent_runtime_settings import current_agent_runtime_settings
from app.core.enums import KnowledgeAnswerMode, ModelThinkingMode
from app.models.base import CustomBaseModel, ShanghaiDateTime
from app.models.runs.run_event_cursor import RunEventCursor


class AgentRun(CustomBaseModel):
    __table_name__ = "agent_run"
    __table_args__ = (
        UniqueConstraint("owner_id", "request_key", name="uq_yp_agent_run_owner_request_key"),
        UniqueConstraint("active_thread_id", name="uq_yp_agent_run_active_thread_id"),
        Index("uq_yp_agent_run_workspace_predecessor", "workspace_predecessor_id", unique=True),
        Index("ix_yp_agent_run_created_id", "create_time", "id"),
        Index("ix_yp_agent_run_state_created_id", "state", "create_time", "id"),
        Index("ix_yp_agent_run_state_lease_expires", "state", "lease_expires_at"),
        Index("ix_yp_agent_run_queued_created_id", "create_time", "id", postgresql_where=text("state = 'queued'")).ddl_if(dialect="postgresql"),
        {
            "comment": "智能体运行任务表",
        },
    )

    __enable_auto_id__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="运行 ID")
    owner_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="运行所属用户 ID")
    agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="关联智能体 ID")
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True, comment="关联会话 ID")
    workspace_step: Mapped[int | None] = mapped_column(Integer, comment="工作区串行执行步骤序号")
    workspace_predecessor_id: Mapped[str | None] = mapped_column(String(36), comment="需要成功完成的前序工作区运行 ID")
    workspace_source_ids: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), comment="工作区授权交付资料的来源运行 ID")
    workspace_fallback_thread_id: Mapped[str | None] = mapped_column(String(36), comment="派发回收后保留的普通模型主对话 ID")
    workspace_fallback_turn: Mapped[int | None] = mapped_column(Integer, comment="派发回收后保留的普通模型轮次")
    workspace_legacy_reconciliation: Mapped[list[dict] | None] = mapped_column(JSON(none_as_null=True), comment="从历史六列原答迁移的对账记录")
    workspace_ledger: Mapped[str | None] = mapped_column(String(128), comment="工作区任务派发时绑定的台账")
    agent_config_version: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="提交时智能体配置版本")
    agent_system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True, comment="提交时系统指令快照")
    prompt_version: Mapped[int | None] = mapped_column(Integer, comment="提交时系统指令版本")
    agent_temperature: Mapped[Decimal | None] = mapped_column(Numeric(3, 2), nullable=True, comment="提交时生成温度快照")
    agent_max_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="提交时最大输出 Token 数快照")
    context_budget: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True, comment="最后模型请求的脱敏上下文预算分解")
    human_pause: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="人工暂停请求、检查点等待计划和补充指示")
    paged_attachment_ids: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), comment="本轮按需分段读取的附件 ID")
    model_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="运行时模型 ID")
    agent_knowledge_mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=KnowledgeAnswerMode.AUTO,
        server_default=KnowledgeAnswerMode.AUTO,
        comment="提交时知识回答模式快照",
    )
    agent_thinking_mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ModelThinkingMode.AUTO,
        server_default=ModelThinkingMode.AUTO,
        comment="提交时模型思考模式快照",
    )
    model_timeout_seconds: Mapped[int | None] = mapped_column(
        Integer().evaluates_none(),
        nullable=True,
        default=lambda: current_agent_runtime_settings().model_timeout_seconds,
        comment="单次模型生成超时秒数，空值不设置平台倒计时",
    )
    tool_timeout_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=lambda: current_agent_runtime_settings().tool_timeout_seconds,
        comment="单次工具执行超时秒数",
    )
    max_queue_wait_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="排队等待最长秒数")
    queue_expires_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, index=True, comment="排队等待截止时间")
    execution_timeout_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="提交时累计执行时限秒数，空值表示不限")
    execution_deadline_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="当前执行阶段的截止时间")
    execution_remaining_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="暂停审批时剩余的执行毫秒数")
    requested_runtime_limits: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True, comment="提交时显式设置的模型时限及调用次数上限")
    enable_text_artifact_tool: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
        comment="是否启用需审批的文本文件读取工具",
    )
    publish_answer_artifact: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否将最终回答发布为文本产物")
    answer_artifact_retry_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="回答产物下次补发时间")
    max_model_calls: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="本次运行允许的模型调用次数上限")
    model_call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已开始的模型调用次数")
    max_total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="本次运行允许的上游总 Token 上限")
    reported_total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="本次运行上游已报告的总 Token 数")
    max_estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True, comment="本次运行估算成本上限")
    estimated_cost: Mapped[Decimal] = mapped_column(
        Numeric(24, 12),
        nullable=False,
        default=Decimal("0"),
        server_default="0",
        comment="启用预算时的累计估算成本",
    )
    cost_input_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True, comment="创建运行时每百万输入 Token 价格")
    cost_output_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True, comment="创建运行时每百万输出 Token 价格")
    cost_currency: Mapped[str | None] = mapped_column(String(3), nullable=True, comment="创建运行时价格币种")
    require_mcp_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="本轮使用者要求所有 MCP 调用均审批")
    max_tool_calls: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="本次运行允许的工具调用次数上限")
    tool_call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已开始的工具调用次数")
    thread_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True, comment="检查点线程 ID")
    active_thread_id: Mapped[str | None] = mapped_column(String(36), nullable=True, comment="未结束运行占用的检查点线程 ID")
    request_key: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="用户提交幂等键")
    request_id: Mapped[str | None] = mapped_column(String(64), comment="首次提交运行的 HTTP 请求关联标识")
    capability_selection: Mapped[dict[str, list[int]] | None] = mapped_column(
        JSON(none_as_null=True), comment="本轮明确选择的 Skill 和 MCP 连接 ID，保留空数组与缺省的区别"
    )
    ag_ui_run_id: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="标准 AG-UI 请求指定的首轮协议运行 ID")
    state: Mapped[str] = mapped_column(String(32), nullable=False, comment="运行状态")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="并发更新版本号")
    event_seq: Mapped[int] = column_property(
        func.coalesce(select(RunEventCursor.sequence).where(RunEventCursor.run_id == id).correlate_except(RunEventCursor).scalar_subquery(), 0),
    )
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True, comment="执行器租约令牌")
    lease_expires_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="执行器租约到期时间")
    mcp_worker_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True, comment="持有本轮 MCP 会话的 Worker 启动身份")
    mcp_owner_expires_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="MCP 资源拥有者心跳到期；过期不转移远端状态")
    heartbeat_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="执行器最近心跳时间")
    checkpoint_id: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="最近持久化检查点 ID")
    failure_code: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="脱敏运行故障类别")
