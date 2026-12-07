# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 22:21:38
# @Author  : yangyuexiong
# @File    : run.py

"""运行资源与交付元数据的公开响应结构。"""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


from app.core.enums import (
    SessionApprovalScope,
    HumanPauseBoundary,
    HumanPauseStatus,
    KnowledgeAnswerMode,
    ModelThinkingMode,
    ApprovalState,
    MessageRole,
    RunCallFailure,
    RunCallKind,
    RunCallStatus,
    RunDiagnosticPhase,
    RunDiagnosticReason,
    RunModelAttemptStatus,
    RunState,
    UpstreamRetryOperation,
)
from app.schemas.artifacts.artifact import ArtifactReferenceOut, GeneratedArtifactReferenceOut


class RunMetricsOut(BaseModel):
    """本轮提交到终态的耗时及上游累计已报告用量。"""

    prompt_version: int | None = Field(default=None, description="本轮系统指令版本，历史快照为空", examples=[1, None])
    context_budget: dict | None = Field(default=None, description="最后完整模型请求的脱敏预算分解", examples=[None])
    elapsed_ms: int | None = Field(default=None, ge=0, description="从提交到终态的毫秒数，包含排队和审批；运行中为空", examples=[12340])
    total_tokens: int | None = Field(default=None, ge=0, description="累计已报告 Token，可能不含失败请求或缺失用量的调用；未知时为空", examples=[1250])


class HumanPauseResumeIn(BaseModel):
    """确认当前暂停版本并可补充执行指示。"""

    model_config = ConfigDict(extra="forbid")

    version: UUID = Field(description="当前暂停版本", examples=["550e8400-e29b-41d4-a716-446655440000"])
    instruction: str | None = Field(default=None, max_length=4000, description="本轮补充指示", examples=["只对已确认的数据生成摘要"])
    skip_tools: bool = Field(default=False, description="撤下暂停时尚未派发的整批工具，交给模型重新规划", examples=[False])


class HumanPauseOut(BaseModel):
    """公开当前暂停计划和操作版本。"""

    status: HumanPauseStatus = Field(description="人工暂停阶段", examples=["waiting"])
    version: UUID = Field(description="本次暂停版本", examples=["550e8400-e29b-41d4-a716-446655440000"])
    boundary: HumanPauseBoundary | None = Field(default=None, description="已到达的安全节点", examples=["before_model"])
    question: str | None = Field(default=None, max_length=500, description="Agent 请求用户补充的信息", examples=["请选择对账月份"])
    tool_names: list[str] = Field(default_factory=list, description="尚未派发的工具名称", examples=[[]])
    expires_at: datetime | None = Field(default=None, description="等待确认的截止时间", examples=["2026-12-06T18:30:00"])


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
    capability_selection: dict[str, list[int]] | None = Field(
        default=None,
        description="本轮显式选择的 Skill 和 MCP 连接，缺省字段沿用智能体配置",
        examples=[dict(skill_ids=[1], mcp_connection_ids=[]), None],
    )
    max_tool_calls: int | None = Field(description="本次运行的工具调用次数上限", examples=[5])
    tool_call_count: int = Field(description="本次运行已开始的工具调用次数", examples=[2])
    thread_id: str = Field(description="检查点线程 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    state: RunState = Field(description="运行状态", examples=["queued"])
    event_seq: int = Field(description="最新事件序号", examples=[1])
    human_pause: HumanPauseOut | None = Field(default=None, description="人工暂停计划和操作版本", examples=[None])
    context_budget: dict | None = Field(default=None, description="最后模型请求的近似 Token、字节及组件占用分解，不含正文", examples=[None])
    failure_code: str | None = Field(description="脱敏故障类别", examples=["model_error"])
    create_time: datetime = Field(description="创建时间", examples=["2026-10-22T22:00:00"])
    update_time: datetime = Field(description="更新时间", examples=["2026-10-22T22:00:00"])


class AttachmentRangeOut(BaseModel):
    """分段附件读取的字符覆盖范围。"""

    artifact_id: str = Field(description="附件 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    start: int = Field(ge=0, description="起始字符偏移（包含）", examples=[0])
    end: int = Field(ge=0, description="结束字符偏移（不包含）", examples=[2048])
    total_characters: int = Field(ge=0, description="提取文本总字符数", examples=[5500])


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

    attachment_range: AttachmentRangeOut | None = Field(default=None, description="分段附件读取范围", examples=[None])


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
    destructive_hint: bool = Field(default=False, description="固定 MCP 工具版本声明可能执行破坏性操作", examples=[True])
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


class RunModelCallOut(BaseModel):
    """脱敏后的单次平台模型尝试，旧记录允许缺少结果。"""

    sequence: int = Field(description="模型尝试起始事件序号", examples=[3])
    model_id: int | None = Field(description="模型目录 ID，历史记录可能为空", examples=[1, None])
    operation: UpstreamRetryOperation | None = Field(description="模型请求类型，历史尝试可能为空", examples=["chat", "summary", None])
    started_at: datetime = Field(description="平台记录的尝试开始时间", examples=["2026-12-04T15:20:30"])
    finished_at: datetime | None = Field(description="平台记录的尝试结束时间", examples=["2026-12-04T15:20:31", None])
    status: RunModelAttemptStatus = Field(description="尝试状态，缺少结果的旧尝试显示为未知", examples=["succeeded", "unknown"])
    elapsed_ms: int | None = Field(description="尝试耗时毫秒数，未记录时为空", examples=[640, None])
    first_data_ms: int | None = Field(default=None, description="从发起单次请求到收到首份响应数据的毫秒数，未记录时为空", examples=[180, None])
    first_token_ms: int | None = Field(default=None, description="收到首个非空流式 Token 的毫秒数", examples=[220, None])
    total_tokens: int | None = Field(description="该次请求已报告的 Token 总量", examples=[245, None])
    input_tokens: int | None = Field(description="该次请求已报告的输入 Token 数", examples=[200, None])
    cache_read_tokens: int | None = Field(default=None, description="该次请求命中缓存的输入 Token 数", examples=[128, None])
    output_tokens: int | None = Field(description="该次请求已报告的输出 Token 数", examples=[45, None])
    failure_code: str | None = Field(description="脱敏的失败原因码", examples=["model_error", None])
    upstream_status_code: int | None = Field(description="上游响应的 HTTP 状态码，未记录时为空", examples=[503, None])


class RunModelCallPage(BaseModel):
    items: list[RunModelCallOut] = Field(description="本页模型请求尝试", examples=[[]])
    model_call_count: int = Field(description="本轮已计入预算的模型请求次数", examples=[1])
    next_after: int | None = Field(description="下一页起始游标，无后续记录时为空", examples=[3, None])


class RunModelCallResponse(BaseModel):
    code: int = Field(description="业务状态码", examples=[200])
    message: str = Field(description="业务状态说明", examples=["操作成功"])
    data: RunModelCallPage = Field(
        description="授权范围内的模型请求尝试及分页信息",
        examples=[
            {
                "items": [],
                "model_call_count": 0,
                "next_after": None,
            },
        ],
    )


class PlatformRunOut(BaseModel):
    """平台列表中无需读取运行内容即可查看的最少字段。"""

    id: str = Field(description="运行 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    state: RunState = Field(description="运行当前状态", examples=["completed"])
    create_time: datetime = Field(description="运行提交时间", examples=["2026-12-04T15:20:30"])
    owned: bool = Field(description="该运行是否属于当前管理员", examples=[True])


class PlatformRunTotals(BaseModel):
    runs: int = Field(description="窗口内全部未删除的运行次数", examples=[1250])
    successes: int = Field(description="窗口内成功完成的运行次数", examples=[1000])
    eligible: int = Field(description="计入成功率分母的成功、失败和超时运行次数", examples=[1250])
    reported_tokens: int | None = Field(description="已报告的 Token 总量，无已报告用量时为空", examples=[125000, None])


class PlatformRunPage(BaseModel):
    window_started_at: datetime = Field(description="统计窗口开始时间", examples=["2026-12-03T15:20:30+08:00"])
    window_ended_at: datetime = Field(description="统计窗口结束时间", examples=["2026-12-04T15:20:30+08:00"])
    through: int = Field(description="固定窗口上界，Unix 毫秒时间戳", examples=[1796368830000])
    page: int = Field(description="当前页码，从 1 开始", examples=[1])
    size: int = Field(description="每页请求的记录数量", examples=[20])
    total: int = Field(description="符合当前状态筛选的运行次数", examples=[1250])
    totals: PlatformRunTotals = Field(
        description="按整个时间窗口汇总的运行和用量",
        examples=[
            {
                "runs": 1250,
                "successes": 1000,
                "eligible": 1250,
                "reported_tokens": 125000,
            },
        ],
    )
    items: list[PlatformRunOut] = Field(description="本页平台执行记录", examples=[[]])


class PlatformRunResponse(BaseModel):
    code: int = Field(description="业务状态码", examples=[200])
    message: str = Field(description="业务状态说明", examples=["操作成功"])
    data: PlatformRunPage = Field(
        description="平台执行分页结果及其窗口内的汇总指标",
        examples=[
            {
                "window_started_at": "2026-12-03T15:20:30+08:00",
                "window_ended_at": "2026-12-04T15:20:30+08:00",
                "through": 1796368830000,
                "page": 1,
                "size": 20,
                "total": 0,
                "totals": {
                    "runs": 0,
                    "successes": 0,
                    "eligible": 0,
                    "reported_tokens": None,
                },
                "items": [],
            },
        ],
    )


class McpElicitationAnswerIn(BaseModel):
    action: Literal["accept", "decline", "cancel"] = Field(description="用户提交、拒绝或取消表单", examples=["accept"])
    elicitation_values: dict[str, str | int | float | bool | list[str]] | None = Field(
        default=None, max_length=16, description="用户填写的表单值，只在提交时使用", examples=[{"city": "上海"}],
    )
