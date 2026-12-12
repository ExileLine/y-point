# Y-Point-x 多 Agent 协同运行时架构与模块设计

> **状态**：Phase 1 + Phase 2 核心功能已落地（2026-12-11，36 项后端测试通过，前端构建通过）  
> **技术栈基线**：Python 3.12+、FastAPI、Pydantic v2、SQLAlchemy 2.0 Async（兼容 SQLite / MySQL / PostgreSQL）、Redis（可选启用）、PydanticAI、AG-UI 协议（`ag-ui-protocol` / `@ag-ui/core`）

---

## 1. 文档定位与设计边界

### 1.1 Phase 1 范围（本文档覆盖）
本文档聚焦**多 Agent 协同底层运行时底座**的技术选型与核心模块设计，覆盖以下端到端能力：
1. **初始默认 Agent 与主/子 Agent 递归同构执行**：默认主 Agent 与任意被调用的子 Agent 共享同一套执行内核——先拆解任务并实时更新进度、输出思考模式（Reasoning）、调用工具/产物、必要时继续委派子 Agent。
2. **平台控制面与持久化模型**：运行提交（Run 提交与后台异步解耦）、会话模型（Session & 父子 Run 树）、消息与产物（Messages & Artifacts）、顺序事件日志（Event Log）。
3. **AG-UI 标准公开流与双层恢复契约**：
   - **传输层恢复**：SSE 断线/刷新后凭 `Last-Event-ID`（或游标 `after_seq`）回放缺失事件并无缝切回实时流；
   - **业务层恢复**：暂停/审批/外部输入场景下遵循 AG-UI `RunAgentInput` + `resume` 契约续跑。
4. **失败处理与失败后继续对话**：LLM 中断、工具超时/报错、子 Agent 失败、进程异常取消后的消息一致性修复与无缝续聊。

### 1.2 Phase 2 配套设计与边界
Agent 业务配置层已拆分至配套设计文档 [AGENT_CONFIG_DESIGN.md](./AGENT_CONFIG_DESIGN.md)，并进一步划分为两层：
- **Phase 2A（已完成全量设计，随 M1/M3 同步落地）**：基本信息与版本快照、模型供应商与模型目录、系统指令与拼装策略、运行设置（`AgentRuntimeSettings`）、子 Agent 委派绑定、Tools 定义与绑定、MCP-Server 配置与绑定；
- **Phase 2B（已定注册表、绑定关系与 Toolset 契约，内部重型管道后置）**：Skills（按需加载契约，沙箱/编辑后置）、知识库（检索接口契约，文档解析/切片/Embedding/向量库后置）。

### 1.3 对 `/docs` 既有规范的继承与调整说明
本次为**零历史包袱的重新选型实现**，不沿用历史文档中的业务假设（例如遗留的 `workflows/` 或 LangGraph 绑定），仅继承合理的工程规范并做明确调整：

| 来源规范 | 继承的合理规范 | 本方案明确调整项 |
| :--- | :--- | :--- |
| [BACKEND_GUIDELINES.md](./BACKEND_GUIDELINES.md) | 三层分离（`api` → `services` → `models`），路由层严禁 `commit/rollback/refresh/flush`；Python 3.12+ 现代类型注解（PEP 604/585）；`StrEnum` 按领域拆文件且不同领域独立建模；ORM 继承 `CustomBaseModel`、显式 `__table_name__`、中文表/字段 `comment`、**不建数据库级外键 `ForeignKey`**、建业务索引；Schema 带中文 `description`/`examples` 与边界校验；异步不阻塞红线与结构化脱敏日志。 | 1. 废弃遗留 `workflows/`（LangGraph）目录假设，新增纯执行层 `app/runtime/` 隔离 LLM 执行引擎与业务 Service。<br>2. **规避基类字段冲突**：现有 `app/models/base.py` 的 `CustomBaseModel` 在开启审计列时已自带 `status: Mapped[int]`（`BigInteger`），因此本方案所有业务生命周期状态列统一命名为 `state`（`String(32)`）；高频只追加表 `run_event` 显式关闭 `__enable_audit_columns__ = False`。<br>3. 表前缀遵循 `app/models/base.py` 实际 `TABLE_PREFIX`（已统一为 `yp_`，共 22 张 `yp_*` 业务表），ORM 中只写无前缀 `__table_name__`。 |
| [FRONTEND_GUIDELINES.md](./FRONTEND_GUIDELINES.md) | 协议解析统一收口到 `ag-ui.ts`（`@ag-ui/core` + `eventsource-parser`），页面不直连/直解 SSE；状态枚举由服务端决定并映射到 5 档语义色（`success`/`processing`/`warning`/`error`/`default`），未知值原文 + `default`；流式切终态不清空已有正文、仅在吸底时自动滚底；提交操作携带幂等键 `request_id`；HTML 产物预览强制 `sandbox=""` iframe，文件下载走授权接口。 | 1. 调整历史文档第 250 行“不展示内部思维链”的约束：按新需求展示服务端经 AG-UI `REASONING_*` 显式公开的**思考模式过程**（默认可折叠，与最终回答正文分离展示）；仍严格禁止泄露系统提示词、密钥与内部凭据。 |

---

## 2. 底层技术选型与架构决策

### 2.1 核心判断：控制面自建，执行引擎选型
多 Agent 平台的核心难点中，**运行提交、会话模型、消息与产物、SSE 断线恢复、失败后继续对话**属于分布式后端控制面问题，**必须以自有业务表作为单一事实源（SSOT）**，不能外包给任何 Agent 框架的黑盒 Checkpointer（否则后期必然出现框架状态表与业务表双写不一致）。

本次选型只解决**执行引擎层**，并配以薄的多 Agent Harness 与标准 AG-UI 协议层。

### 2.2 候选方案对比

| 维度 | **PydanticAI（推荐执行引擎）** | **LangChain-Core** | **Deepagents** | **LangGraph（补充）** | **Agno / CrewAI（补充）** | **厂商系 SDK（OpenAI / Claude / Google ADK）** |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **定位** | 轻量强类型异步 Agent 执行引擎 | 底层模型/工具原语 | 基于 LangGraph 的高阶 Agent Harness | 图状态机编排引擎 | 模板化/全栈多 Agent 框架 | 厂商生态绑定 Agent SDK |
| **技术栈契合度** | **极高**（原生 Pydantic v2 + FastAPI + Async） | 中（Callback/Runnable 抽象重） | 中（绑定 LangChain + LangGraph + Deepagents 三层栈） | 中高 | 中 | 一般 |
| **AG-UI 协议支持** | **原生一等公民**（`pydantic_ai.ui.ag_ui`，支持 Thinking 与 DeferredTool 恢复） | 无（需全部自写） | 间接（需穿透 LangGraph 子图流并大量定制转换） | 较好（`ag-ui-langgraph`） | 有官方集成，但自定义细粒度控制较弱 | 弱/社区适配为主 |
| **主/子 Agent 递归同构** | **极佳**：同一执行器递归运行，共享事件总线并注入 `subagentRunId` | 需全套自研 Loop 与调度 | **理念最契合**（`TodoList` + `SubAgent` + `Filesystem`），但封装强意见 | 可做（Subgraphs），但动态装配偏重 | 偏角色模板化（尤其 CrewAI 偏固定流） | 各厂商抽象差异大 |
| **动态平台配置能力** | **极佳**：按 Run 从 DB 动态构建 `Agent`/`Model`/`Toolset`/`Capabilities`，原生 `MCPToolset` | 模型生态全，但编排全自写 | **较僵硬**：内置固定 Prompt 与中间件链，魔改成本高 | 需自建动态图构造层 | 中 | Claude 锁模型；OpenAI 偏 Responses API；ADK 偏 Gemini 生态 |
| **失败后继续对话可控性** | **极高**：`message_history` 透明结构化，易于修复悬空 `tool_call` | 高（全自写） | 较差（受底层 Checkpointer 与中间件黑盒状态约束） | 中（易与业务表双写冲突） | 中 | 中 |

### 2.3 最终选型结论
> **推荐组合：`自建平台控制面（FastAPI + SQLAlchemy 2.0 + Redis/内存双模事件总线）` + `自研薄 Harness（吸收 Deepagents 四大范式）` + `PydanticAI（执行引擎）` + `ag-ui-protocol（公开流协议）`**

- **为什么选 PydanticAI**：与现有 FastAPI + Pydantic v2 + Async 栈完全同构；原生支持 AG-UI、Thinking/Reasoning、`MCPToolset`、`DeferredToolRequests`（审批暂停/恢复）；无静态图编译负担，天然适配 Phase 2 的数据库驱动动态配置；`message_history` 结构干净，失败续聊可控性最高；未来如需超长任务进程级崩溃续跑，可平滑接入 Temporal / DBOS。
- **为什么吸收 Deepagents 范式而不直接依赖其库**：Deepagents 的 `TodoList`（任务拆解）、`SubAgent`（上下文隔离委派）、`Filesystem/Artifacts`（大产物落盘）、`Summarization`（上下文压缩）非常契合需求，但这四个模块在 PydanticAI 的 `Toolset` 体系下实现很薄（每模块约 100~300 行），自研薄层可 100% 对齐自有 DB 模型与 AG-UI `subagentRunId` 事件规范，避免三层框架黑盒魔改成本。

### 2.4 分层架构图

```mermaid
flowchart TD
    FE["Frontend: React + @ag-ui/core + SSE Last-Event-ID"]
    API["API Layer: FastAPI (AG-UI Submit/Resume + REST + SSE)"]

    subgraph CP["Control Plane (Self-Built SSOT)"]
        SVC["Session / Run / Artifact Services"]
        EXEC["Decoupled Background RunExecutor & Cancel Registry"]
        EB["RunEventBus (In-Memory / Redis Dual Mode)"]
        REC["HistoryRepairService & FailureClassifier"]
        DB["SQLAlchemy 2.0 Async DB (SSOT + run_event Log)"]
    end

    subgraph HARNESS["Thin Multi-Agent Harness (Symmetric for Root & Sub-Agents)"]
        RUNNER["Unified AgentRunner (Recursive)"]
        PLAN["PlanningToolset (Task Decomposition & Progress)"]
        SUB["SubAgentToolset (Sync/Parallel Delegation)"]
        ART["ArtifactToolset (Large Output Offload & Artifacts)"]
        COMP["ContextCompactor (Summary & Token Budget)"]
    end

    subgraph ENGINE["Execution Engine: PydanticAI"]
        FACTORY["AgentFactory (Dynamic Model / Prompt / Tools / MCP / Skills / KB)"]
        PAI["PydanticAI Agent + Thinking Stream + Deferred Tools + MCPToolset"]
    end

    FE -->|"AG-UI RunAgentInput / resume / Last-Event-ID"| API
    API --> SVC
    API -->|"Attach / Replay SSE"| EB
    SVC --> DB
    SVC --> EXEC
    EXEC --> REC
    REC --> DB
    EXEC --> RUNNER
    RUNNER --> PLAN
    RUNNER --> SUB
    RUNNER --> ART
    RUNNER --> COMP
    SUB -->|"Spawn Child Run (subagentRunId)"| RUNNER
    RUNNER --> FACTORY
    FACTORY --> PAI
    RUNNER -->|"Persist & Emit AG-UI Events"| DB
    RUNNER -->|"Publish Live Events"| EB
```

---

## 3. 后端模块与目录结构规划

遵循 `BACKEND_GUIDELINES.md` 的分层原则，同时新增 `app/runtime/` 承载与 HTTP 解耦的多 Agent 运行时内核：

```text
app/
├── api/
│   └── v1/
│       ├── ag_ui.py                  # AG-UI 标准流提交/恢复入口（POST /api/v1/ag-ui/runs）
│       ├── sessions.py               # 会话 CRUD、消息与 Run 列表查询、解耦提交 Run
│       ├── runs.py                   # Run 详情、SSE 断线恢复流、取消、中断审批提交
│       └── artifacts.py              # 产物列表、预览元数据、授权下载
├── core/
│   └── enums/                        # 从单文件 app/core/enums.py 升级为领域包
│       ├── __init__.py               # 统一导出全部公开枚举（兼容既有 UserStatus/Environment/TriggerType/LoginType）
│       ├── system.py                 # 既有系统枚举迁移至此
│       ├── agent.py                  # AgentRoleType, ThinkingMode, SubagentExecutionMode
│       ├── session.py                # SessionState, MessageRole, MessageState, MessageVisibility
│       ├── run.py                    # RunState, RunKind, RunTriggerType, PlanTaskState, InterruptKind, InterruptState, RunFailureCode, RepairAction
│       ├── tool.py                   # ToolSourceType, ToolInvocationState
│       └── artifact.py               # ArtifactKind, ArtifactStorageType, ArtifactState
├── models/
│   ├── __init__.py                   # 显式导出全部 ORM 模型供 Alembic 发现
│   ├── base.py                       # 既有 CustomBaseModel / ShanghaiDateTime
│   ├── agents/
│   │   ├── __init__.py
│   │   └── agent_profile.py          # AgentProfile（Phase 1 最小运行骨架，Phase 2 扩展业务字段）
│   ├── sessions/
│   │   ├── __init__.py
│   │   ├── agent_session.py          # AgentSession
│   │   └── session_message.py        # SessionMessage
│   └── runs/
│       ├── __init__.py
│       ├── agent_run.py              # AgentRun（主/子 Run 树）
│       ├── run_plan_task.py          # RunPlanTask（主/子任务拆解与进度）
│       ├── run_tool_invocation.py    # RunToolInvocation（工具调用审计）
│       ├── run_artifact.py           # RunArtifact（产物元数据与内容/引用）
│       ├── run_interrupt.py          # RunInterrupt（暂停/审批/用户输入中断）
│       └── run_event.py              # RunEvent（顺序 AG-UI 事件日志，支撑 SSE 恢复）
├── schemas/
│   ├── ag_ui/
│   │   └── protocol.py               # AG-UI RunAgentInput / ResumeEntry / ForwardedProps 校验契约
│   ├── sessions/
│   │   └── agent_session.py          # SessionCreateIn / SessionOut / SessionRunCreateIn / MessageOut
│   ├── runs/
│   │   └── run.py                    # RunOut / RunTreeOut / PlanTaskOut / InterruptOut / RunCancelIn
│   └── artifacts/
│       └── artifact.py               # ArtifactOut / ArtifactListQuery
├── services/
│   ├── sessions/
│   │   └── session_service.py        # 会话管理、并发 Run 锁（active_run_uid）管理
│   ├── runs/
│   │   ├── run_service.py            # Run 创建（幂等）、恢复校验、取消、树查询
│   │   └── event_stream_service.py   # SSE 历史回放 + 实时流无缝拼接
│   └── artifacts/
│       └── artifact_service.py       # 产物存储（DB 内联/本地/对象存储）与授权下载
└── runtime/                          # 独立运行时层（严禁依赖 FastAPI Request/Response）
    ├── context.py                    # RuntimeDeps（注入 RunContext 的只读上下文与服务句柄）
    ├── engine/
    │   ├── agent_factory.py          # 从配置快照动态装配 PydanticAI Agent / Model / Toolsets
    │   └── pydantic_runner.py        # 统一递归执行器 AgentRunner（主/子 Agent 完全同构）
    ├── harness/
    │   ├── planning_toolset.py       # PlanningToolset（任务拆解与进度更新）
    │   ├── subagent_toolset.py       # SubAgentToolset（同步/并行子 Agent 委派与护栏）
    │   ├── artifact_toolset.py       # ArtifactToolset（显式产出与大输出自动落盘）
    │   └── context_compactor.py      # ContextCompactor（长会话压缩与预算管理）
    ├── events/
    │   ├── event_bus.py              # RunEventBus（内存 Queue + Redis 双模扇出 + seq 分配）
    │   └── ag_ui_mapper.py           # PydanticAI / Harness 事件 → 标准 AG-UI 事件序列化
    ├── recovery/
    │   ├── failure_classifier.py     # 异常分类 → RunFailureCode 与脱敏错误文案
    │   └── history_repair.py         # HistoryRepairService（悬空 tool_call 修复与上下文重建）
    └── executor/
        └── run_executor.py           # 解耦后台任务调度器与级联取消信号注册表
```

---

## 4. 业务枚举设计

遵循 `BACKEND_GUIDELINES.md` §8：全部继承 `enum.StrEnum`，按领域独立建模（不跨领域复用同名值），调用方统一从 `app.core.enums` 导入。

### 4.1 枚举定义清单

#### `app/core/enums/agent.py`
```python
from enum import StrEnum


class AgentRoleType(StrEnum):
    """Agent 角色定位枚举。"""

    DEFAULT_COORDINATOR = "default_coordinator"
    SPECIALIST_SUBAGENT = "specialist_subagent"
    GENERAL = "general"


class ThinkingMode(StrEnum):
    """思考模式控制策略枚举。"""

    DISABLED = "disabled"
    AUTO = "auto"
    ENABLED = "enabled"


class SubagentExecutionMode(StrEnum):
    """子 Agent 委派执行模式枚举。"""

    SYNC = "sync"
    ASYNC_PARALLEL = "async_parallel"
```

#### `app/core/enums/session.py`
```python
from enum import StrEnum


class SessionState(StrEnum):
    """会话生命周期状态枚举。"""

    ACTIVE = "active"
    ARCHIVED = "archived"


class MessageRole(StrEnum):
    """消息角色枚举。"""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class MessageState(StrEnum):
    """消息完整性状态枚举。"""

    STREAMING = "streaming"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    REPAIRED = "repaired"


class MessageVisibility(StrEnum):
    """消息可见性边界枚举（区分主对话时间线与子 Agent 隔离上下文）。"""

    PUBLIC = "public"
    INTERNAL = "internal"
```

#### `app/core/enums/run.py`
```python
from enum import StrEnum


class RunState(StrEnum):
    """运行实例生命周期状态枚举。"""

    QUEUED = "queued"
    RUNNING = "running"
    WAITING_RESUME = "waiting_resume"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class RunKind(StrEnum):
    """运行实例层级类型枚举。"""

    ROOT = "root"
    SUBAGENT = "subagent"


class RunTriggerType(StrEnum):
    """运行触发来源枚举。"""

    USER_MESSAGE = "user_message"
    RESUME = "resume"
    RETRY_CONTINUE = "retry_continue"
    SUBAGENT_DELEGATION = "subagent_delegation"


class PlanTaskState(StrEnum):
    """任务拆解项状态枚举。"""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class InterruptKind(StrEnum):
    """运行中断类型枚举。"""

    TOOL_APPROVAL = "tool_approval"
    USER_INPUT = "user_input"
    SUBAGENT_ESCALATION = "subagent_escalation"


class InterruptState(StrEnum):
    """中断处理状态枚举。"""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    RESOLVED = "resolved"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class RunFailureCode(StrEnum):
    """运行失败归因错误码枚举。"""

    LLM_ERROR = "llm_error"
    LLM_TIMEOUT = "llm_timeout"
    TOOL_ERROR = "tool_error"
    TOOL_TIMEOUT = "tool_timeout"
    SUBAGENT_FAILED = "subagent_failed"
    BUDGET_EXCEEDED = "budget_exceeded"
    MAX_DEPTH_EXCEEDED = "max_depth_exceeded"
    MAX_STEPS_EXCEEDED = "max_steps_exceeded"
    CANCELLED_BY_USER = "cancelled_by_user"
    INTERNAL_ERROR = "internal_error"


class RepairAction(StrEnum):
    """失败后历史消息修复动作枚举。"""

    SYNTHETIC_TOOL_ERROR = "synthetic_tool_error"
    ROLLBACK_INCOMPLETE_TURN = "rollback_incomplete_turn"
    MARK_PARTIAL_COMPLETED = "mark_partial_completed"
```

#### `app/core/enums/tool.py`
```python
from enum import StrEnum


class ToolSourceType(StrEnum):
    """工具来源分类枚举。"""

    BUILTIN_HARNESS = "builtin_harness"
    CUSTOM_TOOL = "custom_tool"
    MCP_SERVER = "mcp_server"
    KNOWLEDGE_BASE = "knowledge_base"
    SKILL = "skill"
    SUBAGENT = "subagent"


class ToolInvocationState(StrEnum):
    """工具调用执行状态枚举。"""

    PENDING = "pending"
    WAITING_APPROVAL = "waiting_approval"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    REJECTED = "rejected"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
```

#### `app/core/enums/artifact.py`
```python
from enum import StrEnum


class ArtifactKind(StrEnum):
    """产物内容类型枚举。"""

    TEXT = "text"
    MARKDOWN = "markdown"
    CODE = "code"
    JSON = "json"
    HTML = "html"
    TABLE = "table"
    FILE = "file"
    IMAGE = "image"


class ArtifactStorageType(StrEnum):
    """产物存储介质枚举。"""

    INLINE_DB = "inline_db"
    LOCAL_FS = "local_fs"
    OBJECT_STORAGE = "object_storage"


class ArtifactState(StrEnum):
    """产物生命周期状态枚举。"""

    READY = "ready"
    DELETED = "deleted"
```

### 4.2 Run 状态机流转

```mermaid
stateDiagram-v2
    [*] --> queued : Submit Run
    queued --> running : Worker Picked Up
    queued --> cancelled : User Cancel

    running --> waiting_resume : HITL Interrupt / Deferred Tool
    running --> completed : Normal Finish
    running --> failed : Unrecoverable Error
    running --> cancelled : User Cancel / Parent Cascade
    running --> timed_out : Wall-Clock Timeout

    waiting_resume --> running : AG-UI resume Payload Validated
    waiting_resume --> cancelled : User Cancel / Interrupt Rejected Terminal
    waiting_resume --> timed_out : Interrupt Expired

    completed --> [*]
    failed --> [*]
    cancelled --> [*]
    timed_out --> [*]
```

> 说明：终态（`completed / failed / cancelled / timed_out`）的 Run 不可变；用户在失败后继续对话或重试时，**创建一个新的 `AgentRun`**（`trigger_type = retry_continue`，`resumed_from_run_uid = <原失败 run_uid>`），保证历史 Trace 完整可审计。

### 4.3 后端状态枚举与前端语义色映射（对齐 `FRONTEND_GUIDELINES.md` §7）

| 前端 Tag 语义色 | 对应的后端状态枚举值 |
| :--- | :--- |
| `success` | `RunState.COMPLETED`、`PlanTaskState.COMPLETED`、`ToolInvocationState.COMPLETED`、`InterruptState.APPROVED`、`InterruptState.RESOLVED`、`ArtifactState.READY`、`SessionState.ACTIVE`、`MessageState.COMPLETED` |
| `processing` | `RunState.QUEUED`、`RunState.RUNNING`、`PlanTaskState.PENDING`、`PlanTaskState.IN_PROGRESS`、`ToolInvocationState.PENDING`、`ToolInvocationState.RUNNING`、`MessageState.STREAMING` |
| `warning` | `RunState.WAITING_RESUME`、`ToolInvocationState.WAITING_APPROVAL`、`InterruptState.PENDING`、`MessageState.INCOMPLETE`、`MessageState.REPAIRED` |
| `error` | `RunState.FAILED`、`RunState.TIMED_OUT`、`PlanTaskState.FAILED`、`ToolInvocationState.FAILED`、`ToolInvocationState.REJECTED`、`ToolInvocationState.TIMED_OUT`、`InterruptState.REJECTED`、`InterruptState.EXPIRED`、`MessageState.FAILED` |
| `default` | `RunState.CANCELLED`、`PlanTaskState.SKIPPED`、`PlanTaskState.CANCELLED`、`ToolInvocationState.CANCELLED`、`InterruptState.CANCELLED`、`SessionState.ARCHIVED`、`ArtifactState.DELETED`、任意未知状态值 |

---

## 5. 数据库表结构设计

### 5.1 全局持久化约定
1. **双 ID 策略**：业务实体表继承 `CustomBaseModel`（保留自增 `id` 用于内部排序与高效分页），同时统一拥有带可读前缀的唯一业务字符串 ID（基于 `shortuuid` 生成：`agt_`、`sess_`、`run_`、`msg_`、`task_`、`inv_`、`art_`、`int_`），对外 API 与 AG-UI 协议一律使用业务 UID（`threadId = session_uid`、`runId = run_uid`、`subagentRunId = child.run_uid`）。
2. **避免与基类 `status` 冲突**：`CustomBaseModel` 默认包含 `status: Mapped[int]`（`BigInteger`），因此全部业务状态列命名为 `state`（`String(32)`）。
3. **无数据库级外键**：遵循 `BACKEND_GUIDELINES.md` §5.3，关联均通过业务 UID 字段 + 索引维护，校验与清理在 Service 层完成。
4. **多数据库兼容**：遵循 `app/core/config.py` 同时支持 SQLite / MySQL / PostgreSQL 的要求，禁用方言独占类型（如 `JSONB`、`ARRAY`），统一使用 SQLAlchemy 通用 `JSON`、`Text`、`String`、`Integer`、`BigInteger`、`Boolean`、`ShanghaiDateTime`。
5. **高频日志表优化**：`run_event` 为只追加（Append-only）表，设置 `__enable_audit_columns__ = False`，仅保留 `create_time` 与 `create_timestamp`，避免无意义的更新列开销。

### 5.2 实体逻辑关系（ER 图）

```mermaid
erDiagram
    AGENT_PROFILE ||--o{ AGENT_SESSION : "default_agent_uid"
    AGENT_PROFILE ||--o{ AGENT_RUN : "agent_uid"
    AGENT_SESSION ||--o{ AGENT_RUN : "session_uid"
    AGENT_SESSION ||--o{ SESSION_MESSAGE : "session_uid"
    AGENT_RUN ||--o{ AGENT_RUN : "parent_run_uid"
    AGENT_RUN ||--o{ RUN_PLAN_TASK : "run_uid"
    AGENT_RUN ||--o{ SESSION_MESSAGE : "run_uid"
    AGENT_RUN ||--o{ RUN_TOOL_INVOCATION : "run_uid"
    AGENT_RUN ||--o{ RUN_ARTIFACT : "run_uid"
    AGENT_RUN ||--o{ RUN_INTERRUPT : "run_uid"
    AGENT_RUN ||--o{ RUN_EVENT : "root_run_uid"
    RUN_TOOL_INVOCATION ||--o| RUN_ARTIFACT : "artifact_uid"
```

### 5.3 核心表字段明细（共 9 张表）

#### 表 1：`agent_profile`（`app/models/agents/agent_profile.py` — 完整定义见配套文档）
> **说明**：下表仅列示 Phase 1 运行时最小依赖字段；正式全量表结构（含模型绑定、系统指令、`AgentRuntimeSettings`、版本快照、子 Agent / Tools / MCP / Skills / 知识库绑定表）请以 [AGENT_CONFIG_DESIGN.md](./AGENT_CONFIG_DESIGN.md#4-数据库表结构设计共-13-张表) 为准。  
> **表注释**：`智能体配置主表`  
> **索引**：`uq_agent_profile_uid (agent_uid, unique)`、`uq_agent_profile_code (code, unique)`、`idx_agent_profile_default (is_default, is_enabled, is_deleted)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `agent_uid` | `String(64)` | 否 | - | Agent 业务唯一标识（如 `agt_xxx`） |
| `code` | `String(64)` | 否 | - | Agent 唯一编码（默认主 Agent 如 `default_coordinator`） |
| `name` | `String(128)` | 否 | - | Agent 显示名称 |
| `role_type` | `String(32)` | 否 | `AgentRoleType.GENERAL` | Agent 角色定位（默认协调者 / 专家子 Agent / 通用） |
| `is_default` | `Boolean` | 否 | `False` | 是否为初始默认主 Agent |
| `description` | `String(512)` | 是 | `None` | Agent 职责简介（也用于父 Agent 选择子 Agent 时的路由描述） |
| `config_version` | `Integer` | 否 | `1` | 配置版本号（乐观锁与运行快照溯源） |
| `runtime_config_json` | `JSON` | 否 | `{}` | Phase 1 临时运行配置占位（Phase 2 细化为独立结构化字段/关联表） |
| `owner_id` | `BigInteger` | 是 | `None` | 创建者/归属用户 ID |

#### 表 2：`agent_session`（`app/models/sessions/agent_session.py`）
> **表注释**：`多 Agent 会话表`  
> **索引**：`uq_agent_session_uid (session_uid, unique)`、`idx_agent_session_user_state (user_id, state, update_time)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `session_uid` | `String(64)` | 否 | - | 会话业务唯一标识（对外映射 AG-UI `threadId`） |
| `user_id` | `BigInteger` | 否 | - | 归属用户 ID |
| `default_agent_uid` | `String(64)` | 否 | - | 会话绑定的默认主 Agent UID |
| `title` | `String(255)` | 是 | `None` | 会话标题 |
| `state` | `String(32)` | 否 | `SessionState.ACTIVE` | 会话状态（`active` / `archived`） |
| `active_run_uid` | `String(64)` | 是 | `None` | 当前活跃（运行中或等待恢复）的根 Run UID，用于会话级并发互斥 |
| `last_run_uid` | `String(64)` | 是 | `None` | 最近一次根 Run UID |
| `last_message_seq` | `Integer` | 否 | `0` | 当前会话最大消息序号（单调递增） |
| `context_summary` | `Text` | 是 | `None` | 长对话上下文压缩摘要 |
| `metadata_json` | `JSON` | 否 | `{}` | 会话级扩展元数据 |

#### 表 3：`session_message`（`app/models/sessions/session_message.py`）
> **表注释**：`会话消息记录表`  
> **索引**：`uq_session_message_uid (message_uid, unique)`、`uq_session_message_seq (session_uid, seq, unique)`、`idx_session_message_run (run_uid, seq)`、`idx_session_message_visibility (session_uid, visibility, seq)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `message_uid` | `String(64)` | 否 | - | 消息业务唯一标识（映射 AG-UI `messageId`） |
| `session_uid` | `String(64)` | 否 | - | 所属会话 UID |
| `root_run_uid` | `String(64)` | 是 | `None` | 所属顶层根 Run UID |
| `run_uid` | `String(64)` | 是 | `None` | 产生该消息的 Run UID（主或子 Agent） |
| `parent_message_uid` | `String(64)` | 是 | `None` | 父消息 UID（用于追踪触发关系或重试链） |
| `seq` | `Integer` | 否 | - | 会话内严格递增消息序号 |
| `role` | `String(32)` | 否 | - | 消息角色（`system` / `user` / `assistant` / `tool`） |
| `state` | `String(32)` | 否 | `MessageState.COMPLETED` | 消息状态（`streaming` / `completed` / `incomplete` / `failed` / `repaired`） |
| `visibility` | `String(32)` | 否 | `MessageVisibility.PUBLIC` | 可见性（`public` 主时间线上下文 / `internal` 子 Agent 隔离上下文） |
| `content_text` | `Text` | 是 | `None` | 面向用户展示的正文纯文本/Markdown |
| `reasoning_text` | `Text` | 是 | `None` | 服务端公开的思考过程文本 |
| `parts_json` | `JSON` | 否 | `[]` | 结构化消息片段（严格保存文本、思考、加密思考块、`tool_call`、`tool_return` 等，用于无损重建 PydanticAI `ModelMessage`） |
| `repair_action` | `String(64)` | 是 | `None` | 失败恢复修复动作标记（`RepairAction`） |
| `token_usage_json` | `JSON` | 是 | `None` | 本条消息对应模型调用 Token 用量 |

> **上下文隔离关键设计**：主 Agent 对话消息写入 `visibility = "public"`；子 Agent 执行过程中产生的中间思考、工具调用、工具返回写入 `visibility = "internal"`（按子 `run_uid` 归属）。主 Agent 下轮重建历史仅加载 `visibility = "public"`，天然实现上下文隔离，同时前端 Trace 面板仍可完整查看子 Agent 每一步明细。

#### 表 4：`agent_run`（`app/models/runs/agent_run.py`）
> **表注释**：`Agent 运行实例表（支持主/子 Run 树）`  
> **索引**：`uq_agent_run_uid (run_uid, unique)`、`idx_agent_run_session (session_uid, create_time)`、`idx_agent_run_root (root_run_uid, depth, create_time)`、`idx_agent_run_parent (parent_run_uid)`、`idx_agent_run_idempotency (session_uid, idempotency_key)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `run_uid` | `String(64)` | 否 | - | 运行实例唯一标识（根 Run 映射 AG-UI `runId`，子 Run 映射 `subagentRunId`） |
| `session_uid` | `String(64)` | 否 | - | 所属会话 UID |
| `root_run_uid` | `String(64)` | 否 | - | 顶层根 Run UID（根 Run 自身等于 `run_uid`，子 Run 指向最顶层根 Run） |
| `parent_run_uid` | `String(64)` | 是 | `None` | 直接父 Run UID（根 Run 为 `None`） |
| `parent_tool_call_id` | `String(128)` | 是 | `None` | 触发本子 Run 的父级 `tool_call_id` |
| `agent_uid` | `String(64)` | 否 | - | 执行本 Run 的 Agent UID |
| `agent_name` | `String(128)` | 否 | - | 执行时刻的 Agent 名称快照 |
| `run_kind` | `String(32)` | 否 | `RunKind.ROOT` | 层级类型（`root` / `subagent`） |
| `depth` | `Integer` | 否 | `0` | 递归深度（根 Run 为 `0`，每层子委派 `+1`） |
| `trigger_type` | `String(32)` | 否 | `RunTriggerType.USER_MESSAGE` | 触发来源（用户消息 / 审批恢复 / 失败续聊 / 子 Agent 委派） |
| `state` | `String(32)` | 否 | `RunState.QUEUED` | 运行生命周期状态（`RunState`） |
| `idempotency_key` | `String(128)` | 是 | `None` | 客户端提交幂等键（防重复提交） |
| `thinking_mode` | `String(32)` | 否 | `ThinkingMode.AUTO` | 本次运行生效的思考模式 |
| `input_payload_json` | `JSON` | 否 | `{}` | 提交或委派时的规范化入参快照 |
| `agent_config_snapshot_json` | `JSON` | 否 | `{}` | 运行启动时刻的 Agent 全量配置快照（隔离后续配置修改影响） |
| `output_summary` | `Text` | 是 | `None` | 运行结束时的结果摘要（子 Run 返回给父 Agent 的核心结果） |
| `failure_code` | `String(64)` | 是 | `None` | 失败错误码（`RunFailureCode`） |
| `error_message` | `String(1024)` | 是 | `None` | 面向前端展示的脱敏错误说明 |
| `error_detail_json` | `JSON` | 是 | `None` | 内部排障结构化错误上下文（严禁直出给前端） |
| `step_count` | `Integer` | 否 | `0` | 已执行模型推理步数 |
| `usage_json` | `JSON` | 否 | `{}` | 累计 Token / 费用统计（含自身与汇总） |
| `resumed_from_run_uid` | `String(64)` | 是 | `None` | 失败续聊或重试来源 Run UID |
| `started_at` | `ShanghaiDateTime` | 是 | `None` | 实际开始执行时间 |
| `finished_at` | `ShanghaiDateTime` | 是 | `None` | 进入终态时间 |

#### 表 5：`run_plan_task`（`app/models/runs/run_plan_task.py`）
> **表注释**：`运行任务拆解与进度表（主/子 Agent 通用）`  
> **索引**：`uq_run_plan_task_uid (task_uid, unique)`、`idx_run_plan_task_root (root_run_uid, run_uid, sort_order)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `task_uid` | `String(64)` | 否 | - | 任务项业务唯一标识（`task_xxx`） |
| `session_uid` | `String(64)` | 否 | - | 所属会话 UID |
| `root_run_uid` | `String(64)` | 否 | - | 所属根 Run UID |
| `run_uid` | `String(64)` | 否 | - | 归属执行 Run UID（主或子 Agent 各自拥有独立拆解列表） |
| `parent_task_uid` | `String(64)` | 是 | `None` | 父任务项 UID（支持嵌套子任务） |
| `sort_order` | `Integer` | 否 | `0` | 同级展示顺序 |
| `title` | `String(255)` | 否 | - | 任务简短标题 |
| `description` | `Text` | 是 | `None` | 任务执行说明或验收标准 |
| `state` | `String(32)` | 否 | `PlanTaskState.PENDING` | 任务状态（`PlanTaskState`） |
| `progress_percent` | `Integer` | 否 | `0` | 进度百分比（`0..100`） |
| `assigned_subagent_run_uid` | `String(64)` | 是 | `None` | 若该任务委派给子 Agent，关联其子 `run_uid` |
| `result_summary` | `Text` | 是 | `None` | 任务完成或失败摘要 |
| `started_at` | `ShanghaiDateTime` | 是 | `None` | 任务开始时间 |
| `finished_at` | `ShanghaiDateTime` | 是 | `None` | 任务结束时间 |

#### 表 6：`run_tool_invocation`（`app/models/runs/run_tool_invocation.py`）
> **表注释**：`工具调用审计记录表`  
> **索引**：`uq_run_tool_inv_uid (invocation_uid, unique)`、`idx_run_tool_inv_call (run_uid, tool_call_id)`、`idx_run_tool_inv_root (root_run_uid, create_time)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `invocation_uid` | `String(64)` | 否 | - | 工具调用记录唯一标识（`inv_xxx`） |
| `tool_call_id` | `String(128)` | 否 | - | LLM 生成的 `tool_call_id`（与 AG-UI `toolCallId` 一致） |
| `session_uid` | `String(64)` | 否 | - | 所属会话 UID |
| `root_run_uid` | `String(64)` | 否 | - | 所属根 Run UID |
| `run_uid` | `String(64)` | 否 | - | 所属 Run UID |
| `message_uid` | `String(64)` | 是 | `None` | 发起该工具调用的助手消息 UID |
| `tool_name` | `String(128)` | 否 | - | 工具名称 |
| `tool_source` | `String(32)` | 否 | `ToolSourceType.BUILTIN_HARNESS` | 工具来源分类（`ToolSourceType`） |
| `state` | `String(32)` | 否 | `ToolInvocationState.PENDING` | 调用执行状态（`ToolInvocationState`） |
| `requires_approval` | `Boolean` | 否 | `False` | 是否需要人工审批 |
| `arguments_json` | `JSON` | 否 | `{}` | 调用入参快照 |
| `result_json` | `JSON` | 是 | `None` | 结构化返回结果（超阈值时仅存摘要与 `artifact_uid`） |
| `result_preview` | `String(1024)` | 是 | `None` | 用于列表/卡片展示的截断预览文本 |
| `artifact_uid` | `String(64)` | 是 | `None` | 大输出自动落盘或产出文件关联的产物 UID |
| `error_message` | `String(1024)` | 是 | `None` | 失败时的脱敏错误文案 |
| `duration_ms` | `Integer` | 是 | `None` | 执行耗时（毫秒） |
| `started_at` | `ShanghaiDateTime` | 是 | `None` | 开始执行时间 |
| `finished_at` | `ShanghaiDateTime` | 是 | `None` | 结束执行时间 |

#### 表 7：`run_artifact`（`app/models/runs/run_artifact.py`）
> **表注释**：`运行产物表`  
> **索引**：`uq_run_artifact_uid (artifact_uid, unique)`、`idx_run_artifact_session (session_uid, create_time)`、`idx_run_artifact_root (root_run_uid, run_uid)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `artifact_uid` | `String(64)` | 否 | - | 产物业务唯一标识（`art_xxx`） |
| `session_uid` | `String(64)` | 否 | - | 所属会话 UID |
| `root_run_uid` | `String(64)` | 否 | - | 所属根 Run UID |
| `run_uid` | `String(64)` | 否 | - | 产出该产物的 Run UID（主或子 Agent） |
| `message_uid` | `String(64)` | 是 | `None` | 关联消息 UID |
| `tool_invocation_uid` | `String(64)` | 是 | `None` | 若由工具产出或大输出落盘生成，关联调用 UID |
| `name` | `String(255)` | 否 | - | 产物名称/文件名 |
| `kind` | `String(32)` | 否 | `ArtifactKind.TEXT` | 产物类型（`ArtifactKind`） |
| `mime_type` | `String(128)` | 否 | `"text/plain"` | MIME 类型 |
| `storage_type` | `String(32)` | 否 | `ArtifactStorageType.INLINE_DB` | 存储介质（`inline_db` / `local_fs` / `object_storage`） |
| `content_text` | `Text` | 是 | `None` | 小文本产物内联内容（建议 <= 64 KB） |
| `storage_uri` | `String(512)` | 是 | `None` | 外部存储路径或对象存储 Key（不暴露直链，通过授权接口下载） |
| `size_bytes` | `BigInteger` | 否 | `0` | 产物字节大小 |
| `sha256` | `String(64)` | 是 | `None` | 内容 SHA-256 校验值 |
| `state` | `String(32)` | 否 | `ArtifactState.READY` | 产物状态（`ready` / `deleted`） |
| `metadata_json` | `JSON` | 否 | `{}` | 产物扩展元信息（如代码语言、表格行列数、来源说明） |

#### 表 8：`run_interrupt`（`app/models/runs/run_interrupt.py`）
> **表注释**：`运行中断与人工恢复记录表`  
> **索引**：`uq_run_interrupt_uid (interrupt_uid, unique)`、`idx_run_interrupt_root_state (root_run_uid, state)`、`idx_run_interrupt_run (run_uid, tool_call_id)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `interrupt_uid` | `String(64)` | 否 | - | 中断唯一标识（映射 AG-UI `interruptId`） |
| `session_uid` | `String(64)` | 否 | - | 所属会话 UID |
| `root_run_uid` | `String(64)` | 否 | - | 所属根 Run UID |
| `run_uid` | `String(64)` | 否 | - | 触发中断的具体 Run UID（支持子 Agent 触发审批暂停） |
| `tool_call_id` | `String(128)` | 是 | `None` | 关联的延迟审批 `tool_call_id` |
| `kind` | `String(32)` | 否 | `InterruptKind.TOOL_APPROVAL` | 中断类型（`InterruptKind`） |
| `state` | `String(32)` | 否 | `InterruptState.PENDING` | 中断状态（`InterruptState`） |
| `title` | `String(255)` | 否 | - | 审批/交互卡片标题 |
| `prompt_text` | `Text` | 是 | `None` | 向用户说明的影响范围与操作提示 |
| `request_payload_json` | `JSON` | 否 | `{}` | 中断上下文快照（工具名、参数等） |
| `response_schema_json` | `JSON` | 否 | `{}` | 允许客户端提交的 `resume.payload` JSON Schema（服务端强制校验，Deny-by-default） |
| `resolution_payload_json` | `JSON` | 是 | `None` | 用户提交的恢复裁决结果 |
| `resolved_by_user_id` | `BigInteger` | 是 | `None` | 处理该中断的用户 ID |
| `expires_at` | `ShanghaiDateTime` | 是 | `None` | 中断过期时间 |
| `resolved_at` | `ShanghaiDateTime` | 是 | `None` | 解决时间 |

#### 表 9：`run_event`（`app/models/runs/run_event.py` — 只追加事件日志）
> **表注释**：`运行 AG-UI 顺序事件日志表`  
> **基类开关**：`__enable_audit_columns__ = False`  
> **索引**：`uq_run_event_root_seq (root_run_uid, seq, unique)`、`idx_run_event_session (session_uid, create_timestamp)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `id` | `Integer` | 否 | 自增 | 主键 ID（来自 `CustomBaseModel`） |
| `session_uid` | `String(64)` | 否 | - | 所属会话 UID |
| `root_run_uid` | `String(64)` | 否 | - | 顶层根 Run UID（同一根 Run 下所有主/子事件共用单调 `seq`） |
| `run_uid` | `String(64)` | 否 | - | 产生该事件的 Run UID（主或子 Agent） |
| `seq` | `BigInteger` | 否 | - | 根 Run 内严格递增序号（直接作为 SSE 帧 `id: <seq>` 与 `Last-Event-ID` 游标） |
| `event_type` | `String(64)` | 否 | - | AG-UI 标准事件类型（如 `REASONING_MESSAGE_CONTENT`、`SUBAGENT_STARTED`） |
| `payload_json` | `JSON` | 否 | `{}` | 完整 AG-UI 事件 JSON 负载 |
| `create_time` | `ShanghaiDateTime` | 否 | `shanghai_now` | 事件写入时间 |
| `create_timestamp` | `BigInteger` | 否 | `int(time.time())` | 事件写入秒级时间戳 |

### 5.4 ORM 编码示范（严格遵从 `BACKEND_GUIDELINES.md` §5 & §11）

#### 示例 A：`app/models/runs/agent_run.py`
```python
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
        Index("uq_agent_run_uid", "run_uid", unique=True),
        Index("idx_agent_run_session", "session_uid", "create_time"),
        Index("idx_agent_run_root", "root_run_uid", "depth", "create_time"),
        Index("idx_agent_run_parent", "parent_run_uid"),
        Index("idx_agent_run_idempotency", "session_uid", "idempotency_key"),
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
```

#### 示例 B：`app/models/runs/run_event.py`
```python
import time
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime, shanghai_now


class RunEvent(CustomBaseModel):
    """只追加 AG-UI 顺序事件日志模型，支撑 SSE Last-Event-ID 断线恢复。"""

    __table_name__ = "run_event"
    __table_args__ = (
        Index("uq_run_event_root_seq", "root_run_uid", "seq", unique=True),
        Index("idx_run_event_session", "session_uid", "create_timestamp"),
        {
            "comment": "运行 AG-UI 顺序事件日志表",
        },
    )

    __enable_audit_columns__ = False

    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属会话 UID")
    root_run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="顶层根 Run UID")
    run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="产生事件的 Run UID")
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="根 Run 内严格递增事件序号")
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, comment="AG-UI 事件类型")
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="AG-UI 事件完整 JSON 负载")
    create_time: Mapped[datetime] = mapped_column(
        ShanghaiDateTime(),
        nullable=False,
        default=lambda: shanghai_now(naive=True),
        comment="事件写入时间",
    )
    create_timestamp: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=lambda: int(time.time()),
        comment="事件写入秒级时间戳",
    )
```

---

## 6. AG-UI 公开流、提交与恢复契约设计

### 6.1 核心接口总览
同时支持 **AG-UI 一体化标准流提交** 与 **解耦式提交 + SSE 断线重连**，两者底层共享同一个后台 `RunExecutor` 与 `run_event` 事件日志：

| 方法与路径 | 用途 | 响应类型 | 说明 |
| :--- | :--- | :--- | :--- |
| `POST /api/v1/ag-ui/runs` | **AG-UI 标准提交 / 审批恢复入口** | `text/event-stream` | 接收标准 `RunAgentInput`（支持新轮次、`resume[]` 恢复、失败续聊）；在后台启动/唤醒 Run 后立即附着 SSE 流（从 `seq=0` 或恢复点推送）。HTTP 断开不会中止后台 Run。 |
| `POST /api/v1/sessions/{session_uid}/runs` | 解耦提交 Run（可选） | `application/json` | 落库并异步启动 Run，立即返回 `{run_uid, state}`，适合需要显式先拿 `run_uid` 再订阅的场景。 |
| `GET /api/v1/runs/{run_uid}/events` | **SSE 订阅与断线恢复端点** | `text/event-stream` | 支持请求头 `Last-Event-ID: <seq>` 或查询参数 `?after_seq=<seq>`，先回放缺失事件再无缝切实时流。 |
| `POST /api/v1/runs/{run_uid}/cancel` | 取消运行 | `application/json` | 向根 Run 及全部活跃子 Run 广播级联取消信号。 |
| `GET /api/v1/sessions/{session_uid}` | 会话详情与快照恢复 | `application/json` | 返回会话元信息、当前 `active_run_uid`、`public` 消息历史、最近产物与待处理中断。 |
| `GET /api/v1/runs/{run_uid}/tree` | 主/子 Run 树与任务进度 | `application/json` | 返回完整父子 Run 树、各节点 `run_plan_task`、工具调用与产物索引（供 Trace/检查栏使用）。 |
| `GET /api/v1/artifacts/{artifact_uid}/download` | 产物授权下载 | 文件流 | 每次鉴权校验归属权限，不暴露永久公开直链。 |

### 6.2 AG-UI 标准提交与恢复入参契约

#### 场景 A：提交新对话 / 失败后继续对话
```json
{
  "threadId": "sess_01JXYZ...",
  "runId": "run_01JABC...",
  "messages": [
    {
      "id": "msg_client_001",
      "role": "user",
      "content": "帮我调研这三家竞品的定价策略，并输出对比报告。"
    }
  ],
  "state": {},
  "tools": [],
  "context": [],
  "forwardedProps": {
    "agent_uid": "agt_default_01",
    "thinking_mode": "enabled",
    "idempotency_key": "req_8f9a2c...",
    "trigger_type": "user_message",
    "resumed_from_run_uid": null
  }
}
```
> **安全边界**：服务端以数据库 `session_message` 为会话历史单一事实源（SSOT），只提取 `messages` 末尾新增的本轮用户输入，**不信任客户端篡改的历史消息或系统提示词**。

#### 场景 B：中断审批 / 外部输入恢复（AG-UI `resume` 契约）
```json
{
  "threadId": "sess_01JXYZ...",
  "runId": "run_01JABC...",
  "messages": [],
  "state": {},
  "tools": [],
  "context": [],
  "resume": [
    {
      "interruptId": "int_01JDEF...",
      "toolCallId": "call_99182",
      "status": "resolved",
      "payload": {
        "approved": true,
        "comment": "确认执行该写入操作"
      }
    }
  ],
  "forwardedProps": {
    "idempotency_key": "req_resume_01..."
  }
}
```
> 服务端必须校验：`interruptId` 属于当前用户且处于 `pending`、`toolCallId` 匹配、`payload` 通过 `run_interrupt.response_schema_json` 校验（Deny-by-default）。校验通过后将 `run_interrupt` 标记为 `approved / rejected / resolved`，将 `agent_run` 从 `waiting_resume` 置回 `running`，映射为 PydanticAI 的 `DeferredToolResults` 继续执行。

### 6.3 AG-UI 标准事件映射表

所有对外事件严格输出为标准 SSE 帧：
```text
id: 42
event: message
data: {"type":"REASONING_MESSAGE_CONTENT","messageId":"msg_xxx","delta":"先拆解为三个子调研任务...","subagentRunId":"run_sub_01"}

```

| 业务语义 | AG-UI 标准事件类型 | 关键字段与归属说明 |
| :--- | :--- | :--- |
| 根 Run 生命周期 | `RUN_STARTED` / `RUN_FINISHED` / `RUN_ERROR` | `threadId`, `runId`；`RUN_ERROR` 携带 `code`（`RunFailureCode`）与脱敏 `message` |
| 单轮推理步进 | `STEP_STARTED` / `STEP_FINISHED` | `stepName`（如 `model_turn_1`）、可选 `subagentRunId` |
| **思考模式（Reasoning）** | `REASONING_START` / `REASONING_MESSAGE_START` / `REASONING_MESSAGE_CONTENT` / `REASONING_MESSAGE_END` / `REASONING_END` / `REASONING_ENCRYPTED_VALUE` | 与最终文本流严格分离；主/子 Agent 均发送，子 Agent 事件附带 `subagentRunId` |
| 最终回答正文 | `TEXT_MESSAGE_START` / `TEXT_MESSAGE_CONTENT` / `TEXT_MESSAGE_END` | `messageId`, `role="assistant"`, `delta`；子 Agent 附带 `subagentRunId` |
| 工具调用过程 | `TOOL_CALL_START` / `TOOL_CALL_ARGS` / `TOOL_CALL_END` / `TOOL_CALL_RESULT` | `toolCallId`, `toolCallName`, `parentMessageId`, `delta`/`content`；子 Agent 附带 `subagentRunId` |
| **任务拆解与进度 / 产物 / 中断状态同步** | `STATE_SNAPSHOT` / `STATE_DELTA`（RFC 6902 JSON Patch） | 统一同步 `state.plans[run_uid]`、`state.artifacts`、`state.interrupts` |
| **主/子 Agent 协同树** | `SUBAGENT_STARTED` / `SUBAGENT_FINISHED` / `SUBAGENT_ERROR` | 标记子 Agent 启动、挂起、完成或失败，携带 `subagentRunId`、`parentRunId`、`parentToolCallId`、`agentName`、`depth` |

#### `STATE_SNAPSHOT` 共享状态结构约定
```json
{
  "plans": {
    "run_root_01": {
      "run_uid": "run_root_01",
      "agent_name": "默认协调助手",
      "tasks": [
        {
          "task_uid": "task_01",
          "title": "调研三家竞品定价",
          "state": "in_progress",
          "progress_percent": 50,
          "assigned_subagent_run_uid": "run_sub_01"
        }
      ]
    },
    "run_sub_01": {
      "run_uid": "run_sub_01",
      "agent_name": "调研子 Agent",
      "tasks": [
        {
          "task_uid": "task_02",
          "title": "抓取官网价格页并提炼档位",
          "state": "completed",
          "progress_percent": 100,
          "assigned_subagent_run_uid": null
        }
      ]
    }
  },
  "artifacts": [
    {
      "artifact_uid": "art_01",
      "run_uid": "run_sub_01",
      "name": "pricing_comparison.md",
      "kind": "markdown",
      "size_bytes": 4280
    }
  ],
  "interrupts": []
}
```

### 6.4 SSE 断线恢复机制（Write-Ahead Event Log + 双模 EventBus）

为兼容单机开发（`REDIS_ENABLED = False`）与多实例生产（`REDIS_ENABLED = True`），`RunEventBus` 采用**双模扇出 + DB 持久化回放**：
1. **写前落库（Write-Ahead）**：任意主/子 Agent 产出事件时，先在 `root_run_uid` 作用域内分配严格单调 `seq`（Redis 开启时用 `INCR run:seq:{root_run_uid}`，未开启时用进程内 `asyncio.Lock` + DB 最大值初始化），先写入 `run_event` 表，再通过 `RunEventBus` 广播。
2. **无缝重连去重**：客户端带 `Last-Event-ID: N` 连入 `GET /api/v1/runs/{run_uid}/events` 时：
   - 第一步：先注册实时订阅队列（缓冲新到达事件，防止查库与订阅之间丢事件）；
   - 第二步：从 `run_event` 查询 `root_run_uid = ? AND seq > N ORDER BY seq ASC` 并逐条推送；
   - 第三步：消费实时队列，丢弃 `seq <= last_replayed_seq` 的重复事件，持续推送直至收到终态事件（`RUN_FINISHED` / `RUN_ERROR`）或 `waiting_resume` 暂停边界。

```mermaid
sequenceDiagram
    participant C as Frontend (@ag-ui/core)
    participant API as FastAPI SSE Endpoint
    participant BUS as RunEventBus (Memory/Redis)
    participant DB as run_event Table (SSOT)
    participant BG as Background AgentRunner

    C->>API: POST /api/v1/ag-ui/runs (RunAgentInput)
    API->>BG: Spawn Decoupled Background Run
    API->>BUS: Subscribe live(root_run_uid)
    loop Streaming
        BG->>DB: Insert run_event(seq=1..10)
        BG->>BUS: Publish(seq=1..10)
        BUS-->>API: Event(seq=1..10)
        API-->>C: SSE id: 1..10
    end
    Note over C,API: Network drop or page refresh at seq=10
    BG->>DB: Continues running, writes seq=11..15
    BG->>BUS: Publish(seq=11..15)
    C->>API: GET /api/v1/runs/{run_uid}/events (Last-Event-ID: 10)
    API->>BUS: Subscribe live(root_run_uid) [buffer]
    API->>DB: SELECT * FROM run_event WHERE seq > 10
    DB-->>API: Events seq=11..15
    API-->>C: Replay SSE id: 11..15
    Note over API: Drain live buffer, deduplicate seq <= 15
    BG->>DB: Insert run_event(seq=16, RUN_FINISHED)
    BG->>BUS: Publish(seq=16)
    BUS-->>API: Event(seq=16)
    API-->>C: Live SSE id: 16 (Close cleanly)
```

---

## 7. 主/子 Agent 递归同构执行与薄 Harness 设计

### 7.1 统一递归执行器（`AgentRunner`）
默认主 Agent 与所有子 Agent 均由同一个 `AgentRunner.execute(run_uid)` 驱动，没有任何“主 Agent 一套逻辑、子 Agent 另一套简化逻辑”的割裂：
1. 读取 `agent_run` 及其冻结的 `agent_config_snapshot_json`。
2. 根 Run 调用 `HistoryRepairService` 加载并修复 `visibility = "public"` 历史；子 Run 以隔离上下文启动（仅接收父 Agent 委派的任务目标、必要引用与产物指针）。
3. 通过 `AgentFactory` 动态组装 PydanticAI `Agent`：注入 `Model`、系统指令（含任务拆解协作规范）、业务 `Tools`、`MCPToolset`（Phase 2）、以及四大内置 Harness Toolsets。
4. 通过 `agent.run_stream_events(message_history=..., deps=runtime_deps)` 消费实时流：
   - `ThinkingPart` → 映射为 AG-UI `REASONING_*` 事件；
   - `TextPart` → 映射为 AG-UI `TEXT_MESSAGE_*` 事件；
   - `ToolCallPart` / `ToolReturnPart` → 落库 `run_tool_invocation` 并映射为 `TOOL_CALL_*`；
   - `DeferredToolRequests` → 落库 `run_interrupt`，更新 `agent_run.state = waiting_resume`，推送 `STATE_DELTA` 并正常结束当前 SSE 窗口等待 `resume`。
5. 统一落库 `session_message`、累计 `usage_json`，并在进入终态时释放 `agent_session.active_run_uid`（仅根 Run）。

### 7.2 四大薄 Harness 模块（借鉴 Deepagents 范式）

| 模块 | 暴露给模型的工具 / 钩子 | 核心行为与事件产出 |
| :--- | :--- | :--- |
| **`PlanningToolset`** | `create_or_update_plan(tasks)`、`update_task_progress(task_uid, state, progress, summary)` | 主/子 Agent 在处理复杂目标时先拆解任务清单并持久化到 `run_plan_task`；每次变更实时计算 JSON Patch 并推送 AG-UI `STATE_DELTA`（按 `run_uid` 隔离，互不覆盖）。 |
| **`SubAgentToolset`** | `delegate_subagent(agent_uid, task, mode, artifact_refs)` | 创建子 `AgentRun(parent_run_uid=cur.run_uid, root_run_uid=cur.root_run_uid, depth=cur.depth+1)`；**复用父级 `RunEventBus` 并注入 `subagent_run_id = child.run_uid`**；发送 `SUBAGENT_STARTED`，支持 `sync` 单委派与 `async_parallel` 并发扇出（`asyncio.gather`）；子 Run 结束后发送 `SUBAGENT_FINISHED / SUBAGENT_ERROR`，仅向父 Agent 返回结构化摘要与 `artifact_uid` 列表（实现上下文隔离）。 |
| **`ArtifactToolset`** | `create_artifact(name, kind, content)`、`read_artifact(artifact_uid)` + 工具返回拦截器 | 显式创建命名产物；当任意工具返回文本超过阈值（如 8 KB）时自动落盘为 `run_artifact`，仅向模型上下文返回预览摘要 + `artifact_uid`，防止上下文窗口爆炸。 |
| **`ContextCompactor`** | Run 启动前 / 步间钩子 | 当 `public` 历史估算 Token 逼近模型上下文上限时，保留最近 N 轮完整消息，将更早历史压缩更新到 `agent_session.context_summary`。 |

### 7.3 递归与资源安全护栏
- **最大递归深度**：`MAX_SUBAGENT_DEPTH`（默认 `3`），超限直接拒绝创建并返回明确工具错误（`RunFailureCode.MAX_DEPTH_EXCEEDED`），不崩溃主 Run。
- **循环委派检测**：`RuntimeDeps` 携带当前调用链 `ancestry_agent_uids`，禁止无边界环路委派（或限制同 Agent 重入次数）。
- **并发与步数/预算配额**：单 Run 最大并发子 Agent 数（默认 `5`）、单 Run 最大推理步数（默认 `30`）、单次外部调用强制超时（`httpx` / LLM / MCP 显式 `timeout`）。
- **级联取消**：`RunExecutor` 维护按 `root_run_uid` 索引的取消信号（单机 `asyncio.Event`，多机 Redis Pub/Sub 取消频道）；取消根 Run 时所有运行中的子 Run 与工具协程立即收到取消信号并有序落库 `cancelled`。

---

## 8. 失败处理与失败后继续对话机制

### 8.1 失败场景处理矩阵

| 失败场景 | 系统处理策略 | 数据一致性保障 | 后续继续对话行为 |
| :--- | :--- | :--- | :--- |
| **LLM 流式输出中途报错/超时** | 分类为 `llm_error / llm_timeout`；已收到的部分文本落库为 `MessageState.INCOMPLETE`；发送 `RUN_ERROR`。 | 保留已完成的思考、任务进度与产物；释放 `active_run_uid`。 | 用户发“继续”或新指令时，新 Run 携带部分正文并附带恢复提示继续。 |
| **单个工具调用报错或超时** | 写入 `run_tool_invocation(state=failed/timed_out)`，向模型返回结构化错误 `ToolReturnPart`。 | 模型可自行感知错误并尝试替代方案或向用户说明，不强杀整次 Run。 | 正常继续当前或后续对话。 |
| **子 Agent 执行失败** | 子 Run 落库 `failed` 并发送 `SUBAGENT_ERROR`；保留子 Run 已拆解进度与已产出产物。 | 父 Agent 的 `delegate_subagent` 工具收到结构化失败摘要（含子 `run_uid` 与错误原因），由父 Agent 决定重试、换子 Agent 或汇总汇报。 | 主 Run 可优雅降级完成，无需整棵树崩溃。 |
| **进程崩溃 / 用户强制取消导致悬空 `tool_call`** | 助手消息已记录 `ToolCallPart`，但缺少对应 `ToolReturnPart`。 | 触发 `HistoryRepairService` 自动修补，严禁把未闭合的 `tool_call` 直接喂给下一轮 LLM API（否则触发 400 协议错误）。 | 修复后用户可无感知继续对话。 |
| **审批被拒或中断超时** | `run_interrupt` 标记 `rejected / expired`。 | 审批拒绝时注入拒绝结果的 `ToolReturnPart` 让 Agent 收尾；超时则 Run 进入 `timed_out` 并释放会话锁。 | 用户可补充指令发起新一轮 Run。 |

### 8.2 `HistoryRepairService` 修复算法（每次根 Run 启动前执行）
1. 按 `seq ASC` 读取当前会话所有 `visibility = "public"` 且 `is_deleted = 0` 的 `session_message`。
2. 扫描 `parts_json` 中所有的 `tool_call_id` 集合 `C` 与所有 `tool_return` 覆盖的 `tool_call_id` 集合 `R`。
3. 若存在悬空集合 `D = C - R`：
   - 若对应 `run_tool_invocation` 已有终态错误记录，使用该错误摘要；否则生成统一说明 `"该工具调用因前次运行中断未能完成，未产生有效结果。"`。
   - 追加一条 `role = "tool"`、`state = MessageState.REPAIRED`、`repair_action = RepairAction.SYNTHETIC_TOOL_ERROR` 的修复消息（补齐所有 `D` 中的 `ToolReturnPart`），持久化落库后参与后续上下文重建。
4. 若最后一条 `assistant` 消息处于 `streaming` 状态（典型于服务异常重启）：将其修正为 `MessageState.INCOMPLETE`，若 `content_text` 为空且无有效 `parts_json`，标记 `repair_action = RepairAction.ROLLBACK_INCOMPLETE_TURN` 并在重建历史时跳过该空壳消息。
5. 检查 `agent_session.active_run_uid`：若对应 Run 已处于终态或已超过心跳租约（孤儿运行），自动清理 `active_run_uid` 并补偿写入 `RUN_ERROR`。

---

## 9. 前端 AG-UI 消费与界面契约（对齐 `FRONTEND_GUIDELINES.md`）

1. **协议收口**：前端全部 SSE 连接、断线重连（指数退避 + `Last-Event-ID` 持久化于当前会话内存状态）与事件归约统一封装在 `web/src/ag-ui.ts`（依赖 `@ag-ui/core`、`eventsource-parser`），页面组件只消费归约后的只读视图模型。
2. **主/子 Agent 树与任务进度展示**：
   - 归约器按 `subagentRunId` 将流事件分组挂接到父 `toolCallId` 对应的子 Agent 折叠面板下；
   - 顶部/侧栏读取 `state.plans[root_run_uid]`，每个子 Agent 卡片内读取 `state.plans[subagent_run_uid]`，实现主/子完全对称的任务进度清单。
3. **思考模式展示**：
   - `REASONING_MESSAGE_*` 归约到独立的 `reasoning` 区块，**默认折叠（流式进行中可显示实时摘要与耗时）**，与 `TEXT_MESSAGE_*` 最终回答正文视觉分离。
4. **流式体验与状态如实**：
   - 收到 `RUN_FINISHED` / `RUN_ERROR` 切终态时**严禁清空已渲染内容**；
   - 仅当滚动条停留在底部时自动跟随滚动；用户上滑阅读历史时保持位置并显示“回到底部”跳转按钮；
   - 状态标签严格使用第 4.3 节的 5 档语义色，未知状态按原字符串 + `default` 展示。
5. **安全与幂等**：
   - 每次提交/恢复请求由 `createClientId()` 生成 `idempotency_key`，按钮加 `loading` 防重；
   - Markdown 统一经安全渲染组件（禁止原始 HTML），HTML 产物预览强制在 `sandbox=""` 的 `iframe` 中渲染；
   - 错误提示仅展示服务端脱敏后的 `error_message` 与可执行下一步（如“重试”或“继续对话”）。

---

## 10. Phase 2 扩展预留与分阶段实施路线

### 10.1 Phase 2 Agent 业务配置字段扩展挂载点
Phase 1 已将运行时与配置解耦（通过 `agent_run.agent_config_snapshot_json` 与 `AgentFactory`）；Phase 2A 的完整表结构、审批优先级、凭据加密与 `AgentFactory` 装配细则以及 Phase 2B 的 Skills/知识库契约均已沉淀至 [AGENT_CONFIG_DESIGN.md](./AGENT_CONFIG_DESIGN.md)，无需重构 Phase 1 的 8 张运行时核心表与 AG-UI 协议：

| 后续业务配置域 | Phase 2 数据建模方向 | Phase 1 运行时挂载点（无破坏性接入） |
| :--- | :--- | :--- |
| **基本信息** | 扩展 `agent_profile`（图标、标签、发布状态、可见范围、版本历史） | `agent_run.agent_name` / `agent_config_snapshot_json` 已快照化 |
| **模型** | 新增模型供应商/模型目录表，`agent_profile` 关联 `model_id` 与模型参数 | `AgentFactory.build_model(snapshot)` 统一解析为 PydanticAI `Model` |
| **系统指令** | `agent_profile` 扩展 `system_prompt` / 变量模板 | `AgentFactory` 动态拼装基础指令 + Harness 协作指令 |
| **Tools** | 新增工具注册表与 `agent_tool_binding` 关联表（含审批策略） | `AgentFactory` 转为 PydanticAI `FunctionToolset` + `requires_approval` |
| **MCP-Server** | 新增 MCP Server 配置表（transport/URL/鉴权/超时）与绑定表 | `AgentFactory` 直接装配 PydanticAI 原生 `MCPToolset` |
| **Skills** | 新增技能工作区/技能包表与绑定表 | 封装为 PydanticAI `Capabilities` / 延迟加载 Toolset |
| **知识库** | 新增知识库/文档/检索策略表与绑定表 | 封装为 `KnowledgeRetrievalToolset`（`ToolSourceType.KNOWLEDGE_BASE`） |
| **运行设置** | 步数、最大深度、并发子 Agent、Token 预算、超时、默认思考模式 | 统一收敛为 `RuntimeLimits` Schema，注入 `AgentRunner` 护栏 |

### 10.2 分阶段实施里程碑

| 阶段 | 核心交付内容 | 验收标准 |
| :--- | :--- | :--- |
| **M1：枚举、模型与迁移** | 拆分 `app/core/enums/` 包；落地 Phase 1 运行时 8 张表 + [AGENT_CONFIG_DESIGN.md](./AGENT_CONFIG_DESIGN.md) 中的 Phase 2A/2B 配置与绑定表，并在 `app/models/__init__.py` 注册；生成并审查 Alembic 迁移脚本。 | `alembic upgrade head`、`alembic check`、`ruff check` 与既有测试全通过。 |
| **M2：控制面与 SSE 恢复** | 实现 `SessionService`、`RunService`（幂等/并发锁）、`RunEventBus`（内存+Redis 双模）、`EventStreamService` 与 `GET /runs/{uid}/events`。 | 模拟后台持续写入事件时客户端断开并带 `Last-Event-ID` 重连，零丢事件、零重复顺序正确。 |
| **M3：PydanticAI 执行器与薄 Harness** | 实现 `AgentFactory`、`AgentRunner`、`PlanningToolset`、`SubAgentToolset`、`ArtifactToolset` 与 `AGUIEventMapper`，打通 `POST /api/v1/ag-ui/runs`。 | 默认主 Agent 能拆解任务、流式输出思考与工具调用，并递归调用子 Agent 同步输出带 `subagentRunId` 的 AG-UI 事件流。 |
| **M4：审批恢复、失败续聊与回归测试** | 实现 `run_interrupt` 审批暂停与 AG-UI `resume`、`HistoryRepairService`、级联取消，补齐 Mock LLM 的异步单元与集成测试。 | 覆盖断线恢复、工具审批拒绝/通过、工具报错、子 Agent 失败、悬空 `tool_call` 修复后继续对话全链路测试。 |

---

## 11. 最终落地与迭代变更记录（As-Built Summary）

截至 2026-12-11，Phase 1、Phase 2、Phase 3（3A / 3B / 3C）与 Phase 4（4A / 4B / 4C）全路线核心能力已全部落地并验证通过，以下记录实现阶段相对初版设计的关键演进：

1. **数据库统一前缀与实际表清单（共 25 张 `yp_*` 表）**：
   - `app/models/base.py` 统一设置 `TABLE_PREFIX = "yp_"`，通过 8 份规范 Alembic 迁移（`645d6a1df0af` → `63a58f7673d8` → `d4ea484c477f` → `7fdd341baf01` → `d0ee88568eb0` → `e9799d00a1f6` → `168de747305d` → `94f0723bdc6f`）维护。
   - **已移除**：`yp_agent_version_snapshot`、`yp_agent_subagent_binding`，以及 `role_type`、`publish_state`、`published_at`、`subagent_selection_mode`、`context_window` 等冗余字段。
   - **已新增**：`yp_api_key`（程序化 API Key 鉴权表）、`yp_session_message.feedback_json`（助手回复点赞/点踩与原因持久化）、`yp_attachment`（多模态图片与文档附件表）、`yp_kb_document` / `yp_kb_chunk`（知识库文档与切片向量表），以及 `yp_mcp_server.allow_auto_match`、`yp_knowledge_base.allow_auto_match`、`yp_skill_definition.allow_auto_match` 自动路由开关。
2. **动态多 Agent 协同**：
   - 启动时自动幂等初始化全局唯一默认主 Agent（`agt_default_coordinator`），其余业务 Agent 均平等配置、保存即生效。
   - 新增 `app/runtime/engine/subagent_matcher.py` 两阶段动态匹配器，对话时按用户 `message` 实时匹配可用业务 Agent 并委派，内置防循环委派（`ancestor_agent_uids`）与每根 Run 并发限流信号量。
3. **双模式事件总线与分布式取消**：
   - `app/runtime/events/event_bus.py` 支持 `REDIS_ENABLED=False`（纯 DB + 进程内存）与 `REDIS_ENABLED=True`（DB SSOT + Redis `INCR yp:run:seq:{uid}` 冷启动对齐 + Pub/Sub 实时推送 + 跨 Worker 级联取消广播）无缝切换。
4. **鉴权安全加固**：
   - 会话令牌采用 SHA-256 哈希键存入 Redis（`yp:auth:token:{hash}`），支持 7 天滑动续期与 `HttpOnly; SameSite=Lax` Cookie（`yp_session`），彻底移除 URL `?token=` 传参。
   - 新增独立程序化 `yp_sk_` API Key 体系（`/api/v1/auth/api-keys`），支持 `Authorization: Bearer yp_sk_...` 与 `X-API-Key`。
5. **可观测性与极简对话工作台**：
   - 支持单轮 `model_uid` 与思考模式切换、会话累计轮次/耗时/Token、每轮 `context_breakdown` 请求构成明细、回复底部操作栏（复制/重生成/点赞点踩/朗读/引用追问/导出 Markdown/历史 Run 树轨迹检查）、用户消息复制与流式运行态动效、Agent 卡片/表格双视图、模型供应商多协议自动发现与完整 CRUD、深浅主题与双侧栏折叠。
6. **Phase 3A / 3B / 3C 全链路落地**：
   - **Phase 3A（真实 MCP + 自定义 HTTP 工具 + 两层路由）**：`app/runtime/harness/external_toolsets.py` 基于 PydanticAI `MCPToolset` / `FastMCPClient` 支持 Streamable HTTP / SSE / stdio 与自定义 HTTP `Tool.from_schema`；`app/runtime/engine/mcp_matcher.py` 实现「手动勾选/Agent 绑定必选 + 消息自动匹配 Top-2」两层路由与单节点不可达自动熔断隔离，并在 Run Inspector 透明展示 `mcp_routing`。
   - **Phase 3B（真实附件解析 + 多模态视觉）**：`app/services/attachments/attachment_service.py` 与 `/api/v1/attachments` 支持 TXT/MD/代码/DOCX/PDF 正文提取与图片校验，通过 PydanticAI `BinaryContent` 透传多模态视觉输入并统计真实 `attachments` / `images` 字节与 Token，前端支持拖拽上传、截图 `Cmd+V` 粘贴与图片大图预览。
   - **Phase 3C（知识库 RAG + 本地 Ollama Embedding + 两层路由 + 原文引用溯源）**：`app/services/knowledge/rag_service.py` 实现段落智能切分、OpenAI 兼容 `/v1/embeddings`（实测打通本地 Ollama `embeddinggemma:latest` 768 维向量）+ 中英双语 BM25 混合召回及无向量自动降级；`app/runtime/engine/kb_matcher.py` 实现知识库两层决策路由与 Run Inspector `kb_routing` 展示；运行时通过 `search_knowledge_base` 沉淀 `kb_citations`，前端渲染正文内联可点击 `[1]` 角标、底部「参考文档」来源区及右侧全文上下文高亮定位预览抽屉。
   - **Skills 两层决策路由与独立导航**：`app/runtime/engine/skill_matcher.py` 统一实现「手动勾选常驻/Agent 绑定必选 + 按消息自动匹配 Top-2 按需加载（`on_demand`）」两层路由，在 Run Inspector 展示 `skill_routing`，前端侧边栏拆分为独立的「工具与 MCP」「技能 Skills」「知识库」一级菜单。
7. **Phase 4A / 4B / 4C 全链路收官**：
   - **Phase 4A（真实高危工具人机审批暂停/恢复）**：`app/runtime/harness/external_toolsets.py` 接入 PydanticAI v2 原生 `.approval_required(...)` 拦截高危 HTTP 工具（`write_destructive` / `external_side_effect` 或开启默认审批）与受控 MCP 工具；`app/runtime/engine/pydantic_runner.py` 启用 `output_type=[str, DeferredToolRequests]`，将 `ModelMessagesTypeAdapter` 完整消息状态持久化到 `AgentRun.input_payload_json["deferred_messages_json"]`，创建 `RunInterrupt` + `RunToolInvocation(WAITING_APPROVAL)`；支持多中断批量审批并通过 `DeferredToolResults(approvals=...)` 无缝恢复执行，前端审批卡片展示工具徽章与格式化 JSON 入参。
   - **Phase 4B（长会话自动/手动上下文压缩 Context Compaction）**：新增 `app/runtime/recovery/context_compactor.py`，复用 `yp_agent_session.context_summary` 与 `metadata_json["compaction"]`（零数据库迁移），按用户轮次边界自动或手动压缩早期历史为结构化摘要（25s LLM 摘要 + 抽取式兜底），`AgentFactory` 注入摘要且 `PydanticRunner` 仅回放 `seq > compacted_up_to_seq`；暴露 `POST / DELETE /api/v1/sessions/{session_uid}/compact`，前端支持顶部一键压缩与消息流内联可折叠摘要锚点（支持更新压缩与恢复全文）。
   - **Phase 4C（前端 API Keys 管理页 + 生产部署脚手架）**：新增 `web/src/pages/ApiKeysPage.tsx`（`/api-keys` 路由与侧边栏入口，支持 `yp_sk_` 创建、一次性明文展示与 Quickstart 示例、过期状态与吊销）；交付 `Dockerfile`、`scripts/docker_entrypoint.sh`、`web/Dockerfile`、`web/nginx.conf`（AG-UI SSE 零缓冲）、`docker-compose.yml`（PostgreSQL + Redis + 宿主机 Ollama `host.docker.internal` 互通）、`.env.docker.example` 及 [DEPLOYMENT.md](./DEPLOYMENT.md)。
   - 自动化测试已覆盖 **47 项**后端单测与集成测试（`tests/test_multi_agent_runtime.py`）。
