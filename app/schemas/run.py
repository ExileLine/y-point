# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 22:21:38
# @Author  : yangyuexiong
# @File    : run.py

"""运行资源与交付元数据的公开响应结构。"""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


from app.core.enums import (
    SessionApprovalScope,
    KnowledgeAnswerMode,
    ModelThinkingMode,
    ApprovalState,
    MessageRole,
    RunCallFailure,
    RunCallKind,
    RunCallStatus,
    RunDiagnosticPhase,
    RunDiagnosticReason,
    RunState,
)
from app.schemas.artifact import ArtifactReferenceOut, GeneratedArtifactReferenceOut


class RunMetricsOut(BaseModel):
    """本轮提交到终态的耗时及上游累计已报告用量。"""

    prompt_version: int | None = Field(default=None, description="本轮系统指令版本，历史快照为空", examples=[1, None])
    context_budget: dict | None = Field(default=None, description="最后完整模型请求的脱敏预算分解", examples=[None])
    elapsed_ms: int | None = Field(default=None, ge=0, description="从提交到终态的毫秒数，包含排队和审批；运行中为空", examples=[12340])
    total_tokens: int | None = Field(default=None, ge=0, description="累计已报告 Token，可能不含失败请求或缺失用量的调用；未知时为空", examples=[1250])


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str = Field(description="运行 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    model_id: int | None = Field(description="使用的模型 ID", examples=[1])
    agent_id: int | None = Field(description="关联的智能体 ID", examples=[1])
    session_id: str | None = Field(description="关联的会话 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    agent_config_version: int | None = Field(description="提交时的智能体配置版本", examples=[1])
    prompt_version: int | None = Field(default=None, description="提交时系统指令版本，旧运行仅有历史快照", examples=[1, None])
    agent_knowledge_mode: KnowledgeAnswerMode = Field(description="提交时知识回答模式快照", examples=["auto", "knowledge_only"])
    agent_thinking_mode: ModelThinkingMode = Field(description="提交时模型思考模式快照", examples=["auto"])
    model_timeout_seconds: int | None = Field(description="单次模型生成最长秒数；null 不设置平台倒计时", examples=[60, None])
    tool_timeout_seconds: int = Field(description="单次工具执行最长秒数", examples=[30])
    max_queue_wait_seconds: int | None = Field(description="排队等待最长秒数", examples=[300])
    queue_expires_at: datetime | None = Field(description="排队等待截止时间", examples=["2026-10-22T22:05:00"])
    enable_text_artifact_tool: bool = Field(description="是否启用需审批的文本文件读取工具", examples=[False])
    publish_answer_artifact: bool = Field(description="是否将最终回答发布为 TXT 产物", examples=[False])
    max_model_calls: int | None = Field(description="本次运行的模型调用次数上限", examples=[3])
    model_call_count: int = Field(description="本次运行已开始的模型调用次数", examples=[1])
    max_total_tokens: int | None = Field(description="本次运行上游报告的总 Token 上限", examples=[10000])
    reported_total_tokens: int = Field(description="本次运行上游已报告的总 Token 数", examples=[1250])
    max_estimated_cost: Decimal | None = Field(description="本次运行估算成本上限", examples=["0.010000"])
    estimated_cost: Decimal = Field(description="启用成本预算时累计的估算成本", examples=["0.000250000000"])
    cost_currency: str | None = Field(description="成本预算的价格币种", examples=["USD"])
    require_mcp_approval: bool = Field(default=False, description="本轮使用者是否要求全部 MCP 调用审批", examples=[False])
    max_tool_calls: int | None = Field(description="本次运行的工具调用次数上限", examples=[5])
    tool_call_count: int = Field(description="本次运行已开始的工具调用次数", examples=[2])
    thread_id: str = Field(description="检查点线程 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    state: RunState = Field(description="运行状态", examples=["queued"])
    event_seq: int = Field(description="最新事件序号", examples=[1])
    context_budget: dict | None = Field(default=None, description="最后模型请求的近似 Token、字节及组件占用分解，不含正文", examples=[None])
    failure_code: str | None = Field(description="脱敏故障类别", examples=["model_error"])
    create_time: datetime = Field(description="创建时间", examples=["2026-10-22T22:00:00"])
    update_time: datetime = Field(description="更新时间", examples=["2026-10-22T22:00:00"])


class RunCallOut(BaseModel):
    """公开调用名称、类型、状态与耗时，不含参数、正文或内部执行数据。"""

    call_id: str = Field(description="本轮调用关联 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    kind: RunCallKind = Field(description="调用类型", examples=["skill"])
    name: str = Field(description="公开调用名称；知识库名称按当前权限过滤", examples=["travel-policy@v1"])
    status: RunCallStatus = Field(description="单次调用状态，不等同于整轮运行状态", examples=["succeeded"])
    sequence: int = Field(description="本次调用首次公开事件的序号", examples=[3])
    started_at: datetime | None = Field(default=None, description="收到调用开始事件的时间，未知时为空", examples=["2026-11-11T21:00:00"])
    finished_at: datetime | None = Field(default=None, description="收到调用完成或失败事件的时间，未知时为空", examples=["2026-11-11T21:00:01"])
    elapsed_ms: int | None = Field(default=None, ge=0, description="调用开始至完成或失败的毫秒数；缺少任一事件时为空", examples=[1000])
    failure_code: RunCallFailure | None = Field(default=None, description="受控失败原因码；旧记录可能为空", examples=["tool_timeout"])
    failure_reason: str | None = Field(default=None, description="可安全展示的失败原因，不包含异常原文或工具输入输出", examples=["调用超过单次执行时限。"])


class RunMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    role: MessageRole = Field(description="消息角色", examples=["assistant"])
    content: str = Field(description="用户输入或最终可见回答", examples=["你好，我可以帮助你。"])
    create_time: datetime = Field(description="消息创建时间", examples=["2026-10-22T22:00:00"])
    attachments: list[ArtifactReferenceOut] = Field(default_factory=list, description="用户消息引用的上传文件", examples=[[]])
    artifacts: list[GeneratedArtifactReferenceOut] = Field(default_factory=list, description="助手消息关联的生成产物", examples=[[]])


class ApprovalActionOut(BaseModel):
    name: str = Field(description="待审批工具名称", examples=["web_search"])
    arguments_hash: str = Field(description="工具参数的服务端 HMAC-SHA256 摘要", examples=["a" * 64])
    action_id: str | None = Field(default=None, description="绑定检查点、调用、参数及版本的动作 ID")
    preview: dict | None = Field(default=None, description="经白名单脱敏的目标与数量预览，省略敏感及自由文本参数")
    resource_id: str | None = Field(default=None, description="可安全展示的目标文件 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    resource_name: str | None = Field(default=None, description="当前仍归属审批人的目标文件名", examples=["notes.txt"])


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str = Field(description="审批请求 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    run_id: str = Field(description="所属运行 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    actions: list[ApprovalActionOut] = Field(
        description="待审批的工具及参数摘要",
        examples=[
            [
                {
                    "name": "web_search",
                    "arguments_hash": "a" * 64,
                },
            ],
        ],
    )
    state: ApprovalState = Field(description="审批状态", examples=["pending"])
    decision: str | None = Field(default=None, description="显式审批动作，旧版 reject 仍停止整个任务")
    decisions: list[str] | None = Field(default=None, description="按展示顺序持久化的逐项决定")
    scope: SessionApprovalScope = Field(default=SessionApprovalScope.ONCE, description="本次决定附带的会话放行范围", examples=["once"])
    allowed_scopes: list[SessionApprovalScope] = Field(
        default_factory=lambda: [SessionApprovalScope.ONCE],
        description="当前审批可选择的会话范围，强制约束不可覆盖",
        examples=[["once"]],
    )
    expires_at: datetime | None = Field(description="审批到期时间，空值表示等待用户决定，无审批倒计时", examples=[None])
    decided_at: datetime | None = Field(description="审批决定时间", examples=["2026-10-22T22:30:00"])


class RunDiagnosticsOut(BaseModel):
    """一次采样可确认的运行阶段和时间。"""

    phase: RunDiagnosticPhase = Field(description="当前可确认的诊断阶段", examples=["waiting_for_model", "unknown"])
    reason_code: RunDiagnosticReason | None = Field(description="可确认的诊断原因，终态原因使用运行原字段", examples=[None, "insufficient_evidence"])
    observed_at: datetime = Field(description="服务端采样时间，包含时区", examples=["2026-12-01T09:30:18+08:00"])
    phase_started_at: datetime | None = Field(description="当前阶段的已证实起点，未知时为空", examples=["2026-12-01T09:30:06+08:00", None])
    queue_wait_ms: int | None = Field(ge=0, description="已等待或已结束的排队毫秒数，证据缺失时为空", examples=[3000, None])


class RunDetailOut(RunOut):
    """本人运行详情，包含只读诊断。"""

    diagnostics: RunDiagnosticsOut = Field(
        description="仅运行详情附带的诊断快照",
        examples=[
            {
                "phase": "waiting_for_model",
                "reason_code": None,
                "observed_at": "2026-12-01T09:30:18+08:00",
                "phase_started_at": "2026-12-01T09:30:06+08:00",
                "queue_wait_ms": 3000,
            },
        ],
    )


class RunDetailResponse(BaseModel):
    """运行详情成功响应。"""

    code: int = Field(description="业务状态码", examples=[200])
    message: str = Field(description="业务状态说明", examples=["操作成功"])
    data: RunDetailOut = Field(description="当前用户有权访问的运行详情")


class WorkerStatusOut(BaseModel):
    worker_available: bool = Field(description="是否有心跳未过期的执行器", examples=[True])
    active_workers: int = Field(ge=0, description="心跳未过期的执行器数量", examples=[1])
    latest_heartbeat_at: datetime | None = Field(description="最近一次执行器心跳时间", examples=["2026-10-23T10:00:00+08:00"])
    queued_runs: int = Field(ge=0, description="等待执行的运行数量", examples=[2])
    oldest_queued_seconds: int | None = Field(description="最早排队运行已等待的秒数", examples=[35])
    expired_running_runs: int = Field(ge=0, description="租约已过期但尚未回收的运行数量", examples=[0])
    window_started_at: datetime = Field(description="统计窗口起点（包含）", examples=["2026-12-01T09:15:00+08:00"])
    window_ended_at: datetime = Field(description="统计窗口终点（不包含）", examples=["2026-12-01T09:30:00+08:00"])
    run_failure_rate: float | None = Field(ge=0, le=1, description="失败及超时占有效终态运行的比例，无样本时为空", examples=[0.25, None])
    run_sample_count: int = Field(ge=0, description="统计窗口内去重的完成、失败和超时运行数", examples=[12])
    avg_tool_duration_ms: float | None = Field(ge=0, description="有完整起止证据的工具平均耗时（毫秒），无样本时为空", examples=[123.5, None])
    tool_sample_count: int = Field(ge=0, description="统计窗口内有完整起止证据的工具调用数", examples=[8])


class WorkerStatusResponse(BaseModel):
    """管理员运行监控成功响应。"""

    code: int = Field(description="业务状态码", examples=[200])
    message: str = Field(description="业务状态说明", examples=["操作成功"])
    data: WorkerStatusOut = Field(description="队列、心跳及窗口汇总")
