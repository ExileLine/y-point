# Y-Point-x Agent 配置与装配层设计（Phase 2A + Phase 2B 契约）

> **配套主文档**：[MULTI_AGENT_RUNTIME_DESIGN.md](./MULTI_AGENT_RUNTIME_DESIGN.md)（Phase 1 底层运行时、AG-UI 契约、主/子同构执行与失败恢复）  
> **状态**：Phase 2A 全量配置面 + Phase 2B 注册表已落地（2026-12-11，统一 `yp_` 表前缀，含多协议模型自动发现与完整 CRUD）

---

## 1. 文档定位与 Phase 2A / 2B 切分边界

为了避免“运行时与配置层返工”同时防止陷入重型子系统过度设计，本文档将 Agent 业务配置域清晰拆分为两层：

| 层次 | 覆盖域 | 本文档设计深度 | 落地节奏 |
| :--- | :--- | :--- | :--- |
| **Phase 2A（强耦合装配层）** | 基本信息与版本快照、模型供应商与模型目录、系统指令与拼装策略、运行设置（`AgentRuntimeSettings`）、子 Agent 委派绑定、Tools 定义与绑定、MCP-Server 配置与绑定 | **完整设计**：枚举、表结构、索引、安全脱敏、审批优先级、运行时快照与 `AgentFactory` 装配流程 | 随 Phase 1 的 **M1（模型迁移）** 与 **M3（AgentFactory 装配）** 同步落地 |
| **Phase 2B（重型独立子系统）** | **Skills（技能）**、**知识库（Knowledge Base）** | **只定注册表、绑定关系表与 Runtime Toolset 接口契约**；具体文档解析/切片/Embedding/向量库及技能包沙箱执行留到独立专题 | 注册与绑定表可随 M1 建好，Toolset 先提供契约接口与轻量实现，重型后端管道独立迭代 |

### 核心工程红线（继承自 Phase 1 规范）
1. **全局唯一默认主 Agent、无发布流程与动态子 Agent 匹配**：
   - `默认主 Agent`（`is_default = True`，`agt_default_coordinator`）全局唯一，在应用启动初始化时自动幂等生成，不可删除、不可停用、不可通过新建/编辑接口修改归属；
   - Agent 配置仅保留直接「保存」（乐观锁 `config_version`），**已移除发布流程、发布状态与历史快照表**（已删除 `yp_agent_version_snapshot`、`publish_state`、`published_at`）；
   - 用户新建的 Agent 不需要填写 `角色定位（role_type）`，也无需手动绑定子 Agent（已删除 `yp_agent_subagent_binding`、`role_type`、`subagent_selection_mode`），均为平等的业务 Agent；
   - 默认主 Agent 对话时通过两阶段动态匹配器（`SubagentMatcher`）按用户 `message` 实时匹配可用业务 Agent 并按需委派。
2. **规避基类字段冲突**：`CustomBaseModel` 自带 `status: Mapped[int]`（`BigInteger`），因此全部业务生命周期字段命名为 `state`（`String(32)`），启停开关统一命名为 `is_enabled`（`Boolean`）。
2. **无数据库级外键**：所有一对多/多对多关联均保存业务字符串 UID（`prv_`、`mdl_`、`agt_`、`tol_`、`mcp_`、`skl_`、`kb_`）并建组合/唯一索引，存在性与权限由 Service 层校验。
3. **多数据库兼容**：仅使用 SQLAlchemy 通用列类型（`String`、`Text`、`Integer`、`BigInteger`、`Boolean`、`JSON`、`ShanghaiDateTime`），兼容 SQLite / MySQL / PostgreSQL。
4. **密钥严格隔离**：模型供应商 API Key 与 MCP 鉴权凭据统一密文落库（`*_encrypted`）+ 脱敏掩码展示（`*_masked`），**严禁明文返回接口、严禁写入日志、严禁写入 `agent_run.agent_config_snapshot_json`**，仅在 `AgentFactory` 执行装配瞬间按需解密。

---

## 2. 新增与扩展模块目录规划

```text
app/
├── core/
│   ├── security.py                     # 补充凭据对称加密/解密与掩码工具（Fernet / AES-GCM）
│   └── enums/
│       ├── __init__.py                 # 统一导出全部 Phase 1 + Phase 2 枚举
│       ├── model.py                    # ModelProviderType, ModelCapability, ModelConfigState
│       ├── agent.py                    # 扩展：AgentVisibility, PromptMergeStrategy, ApprovalPolicy
│       ├── tool.py                     # 扩展：ToolExecutionType, ToolRiskLevel, ToolCallability, McpTransportType, McpAuthType, McpHealthState
│       └── resource.py                 # Phase 2B：SkillLoadMode, SkillState, KnowledgeBaseState, KnowledgeRetrievalMode
├── models/
│   ├── auth/
│   │   └── api_key.py                  # ApiKey（yp_api_key 程序化 API 密钥表）
│   ├── llm/                            # 避免使用 app/models/models/ 命名重复
│   │   ├── __init__.py
│   │   ├── model_provider.py           # ModelProvider（yp_model_provider）
│   │   └── model_config.py             # ModelConfig（yp_model_config）
│   ├── agents/
│   │   └── agent_profile.py            # AgentProfile（yp_agent_profile，已移除快照与静态子 Agent 绑定表）
│   ├── runtime/engine/subagent_matcher.py # 两阶段动态子 Agent 匹配器
│   ├── tools/
│   │   ├── __init__.py
│   │   ├── tool_definition.py          # ToolDefinition
│   │   ├── agent_tool_binding.py       # AgentToolBinding
│   │   ├── mcp_server.py               # McpServer
│   │   └── agent_mcp_binding.py        # AgentMcpBinding
│   ├── skills/
│   │   ├── __init__.py
│   │   ├── skill_definition.py         # SkillDefinition（Phase 2B 最小注册表）
│   │   └── agent_skill_binding.py      # AgentSkillBinding
│   └── knowledge/
│       ├── __init__.py
│       ├── knowledge_base.py           # KnowledgeBase（Phase 2B 最小注册表）
│       └── agent_kb_binding.py         # AgentKbBinding
├── schemas/
│   ├── llm/                            # Provider / Model In/Out/Update/Test
│   ├── agents/                         # AgentProfile / AgentRuntimeSettings / Bindings / Publish
│   ├── tools/                          # ToolDefinition / McpServer / SyncToolsOut
│   ├── skills/                         # SkillDefinition / AgentSkillBinding
│   └── knowledge/                      # KnowledgeBase / AgentKbBinding / KnowledgeChunkHit
├── services/
│   ├── llm/                            # 供应商密钥加密、连通性探测、模型解析
│   ├── agents/                         # Agent CRUD、版本发布、乐观锁校验、快照生成
│   ├── tools/                          # Tool 注册管理、MCP 探测与工具列表缓存同步
│   ├── skills/                         # Skill 注册与绑定
│   └── knowledge/                      # 知识库注册与绑定
├── runtime/
│   ├── engine/
│   │   ├── agent_factory.py            # AgentFactory：快照 → PydanticAI Agent 动态装配
│   │   └── approval_resolver.py        # 四级审批优先级判定器
│   └── harness/
│       ├── skill_toolset.py            # SkillToolset 渐进式按需加载接口契约
│       └── knowledge_toolset.py        # KnowledgeRetrievalToolset 检索接口契约
└── api/
    └── v1/
        ├── llm.py                      # 模型供应商与模型目录接口
        ├── agents.py                   # Agent 配置、发布、版本与各类绑定接口
        ├── tools.py                    # Tool 与 MCP-Server 管理/探测/同步接口
        ├── skills.py                   # Skill 最小注册接口
        └── knowledge.py                # 知识库最小注册接口
```

---

## 3. 业务枚举设计

全部继承 `enum.StrEnum`，按领域独立建模，从 `app.core.enums` 统一导出。

### 3.1 `app/core/enums/model.py`（新增）
```python
from enum import StrEnum


class ModelProviderType(StrEnum):
    """模型供应商协议类型枚举。"""

    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GOOGLE_GEMINI = "google_gemini"
    OPENAI_COMPATIBLE = "openai_compatible"
    DEEPSEEK = "deepseek"
    AZURE_OPENAI = "azure_openai"
    BEDROCK = "bedrock"


class ModelCapability(StrEnum):
    """模型能力标签枚举。"""

    CHAT = "chat"
    REASONING = "reasoning"
    TOOL_CALLING = "tool_calling"
    VISION = "vision"
    STRUCTURED_OUTPUT = "structured_output"
    EMBEDDING = "embedding"
    RERANK = "rerank"


class ModelConfigState(StrEnum):
    """模型配置生命周期状态枚举。"""

    ACTIVE = "active"
    DEPRECATED = "deprecated"
    DISABLED = "disabled"
```

### 3.2 `app/core/enums/agent.py`（在 Phase 1 基础上扩展）
```python
from enum import StrEnum


class AgentVisibility(StrEnum):
    """Agent 可见范围枚举。"""

    PRIVATE = "private"
    WORKSPACE = "workspace"
    PUBLIC = "public"


class AgentPublishState(StrEnum):
    """Agent 发布生命周期状态枚举。"""

    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class PromptMergeStrategy(StrEnum):
    """用户系统指令与内置 Harness 协作指令的合并策略枚举。"""

    APPEND_HARNESS = "append_harness"
    PREPEND_HARNESS = "prepend_harness"


class ApprovalPolicy(StrEnum):
    """Agent 级工具审批策略枚举。"""

    NEVER = "never"
    ON_RISKY_TOOLS = "on_risky_tools"
    ALWAYS = "always"


class SubagentSelectionMode(StrEnum):
    """父 Agent 可委派子 Agent 的范围策略枚举。"""

    BOUND_ONLY = "bound_only"
    ALL_ENABLED_SUBAGENTS = "all_enabled_subagents"
```

### 3.3 `app/core/enums/tool.py`（在 Phase 1 基础上扩展）
```python
from enum import StrEnum


class ToolExecutionType(StrEnum):
    """工具底层执行机制枚举。"""

    PYTHON_BUILTIN = "python_builtin"
    HTTP_WEBHOOK = "http_webhook"
    MCP_DISCOVERED = "mcp_discovered"
    SUBAGENT_DELEGATE = "subagent_delegate"
    KB_RETRIEVAL = "kb_retrieval"
    SKILL_LOADER = "skill_loader"


class ToolRiskLevel(StrEnum):
    """工具操作风险等级枚举（参与默认审批判定）。"""

    READ_ONLY = "read_only"
    WRITE_SAFE = "write_safe"
    WRITE_DESTRUCTIVE = "write_destructive"
    EXTERNAL_SIDE_EFFECT = "external_side_effect"


class ToolCallability(StrEnum):
    """工具可调用性状态枚举（独立于启停开关）。"""

    CALLABLE = "callable"
    REQUIRES_APPROVAL = "requires_approval"
    DISABLED = "disabled"
    MISCONFIGURED = "misconfigured"


class McpTransportType(StrEnum):
    """MCP Server 传输协议类型枚举。"""

    STREAMABLE_HTTP = "streamable_http"
    SSE = "sse"
    STDIO = "stdio"


class McpAuthType(StrEnum):
    """MCP Server 鉴权方式枚举。"""

    NONE = "none"
    BEARER_TOKEN = "bearer_token"
    API_KEY_HEADER = "api_key_header"
    CUSTOM_HEADERS = "custom_headers"


class McpHealthState(StrEnum):
    """MCP Server 连通性健康状态枚举。"""

    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNREACHABLE = "unreachable"
```

### 3.4 `app/core/enums/resource.py`（Phase 2B 新增）
```python
from enum import StrEnum


class SkillLoadMode(StrEnum):
    """Skill 注入加载策略枚举。"""

    ON_DEMAND = "on_demand"
    ALWAYS_INJECT = "always_inject"


class SkillState(StrEnum):
    """Skill 生命周期状态枚举。"""

    DRAFT = "draft"
    ACTIVE = "active"
    DISABLED = "disabled"
    ARCHIVED = "archived"


class KnowledgeBaseState(StrEnum):
    """知识库索引就绪状态枚举。"""

    EMPTY = "empty"
    INDEXING = "indexing"
    READY = "ready"
    ERROR = "error"
    ARCHIVED = "archived"


class KnowledgeRetrievalMode(StrEnum):
    """知识库检索模式枚举。"""

    HYBRID = "hybrid"
    SEMANTIC = "semantic"
    KEYWORD = "keyword"
```

### 3.5 前端状态语义色独立映射（严格遵循 `FRONTEND_GUIDELINES.md` §7）
不同业务概念各自独立渲染，互不推断（例如 `is_enabled = True` 不代表 `McpHealthState.HEALTHY` 或 `ToolCallability.CALLABLE`）：

| 语义色 | `is_enabled` | `AgentPublishState` | `ToolCallability` | `McpHealthState` | `KnowledgeBaseState` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `success` | `True`（已启用） | `published` | `callable` | `healthy` | `ready` |
| `processing` | - | - | - | - | `indexing` |
| `warning` | - | `draft` | `requires_approval` | `degraded` | `empty` |
| `error` | - | - | `misconfigured` | `unreachable` | `error` |
| `default` | `False`（已停用） | `archived` | `disabled` | `unknown` | `archived` / 未知值 |

---

## 4. 数据库表结构设计（共 13 张表）

### 4.1 实体逻辑关系（ER 图）

```mermaid
erDiagram
    MODEL_PROVIDER ||--o{ MODEL_CONFIG : "provider_uid"
    MODEL_CONFIG ||--o{ AGENT_PROFILE : "model_uid / fallback_model_uid"
    AGENT_PROFILE ||--o{ AGENT_VERSION_SNAPSHOT : "agent_uid"
    AGENT_PROFILE ||--o{ AGENT_SUBAGENT_BINDING : "parent_agent_uid"
    AGENT_PROFILE ||--o{ AGENT_SUBAGENT_BINDING : "child_agent_uid"
    AGENT_PROFILE ||--o{ AGENT_TOOL_BINDING : "agent_uid"
    TOOL_DEFINITION ||--o{ AGENT_TOOL_BINDING : "tool_uid"
    AGENT_PROFILE ||--o{ AGENT_MCP_BINDING : "agent_uid"
    MCP_SERVER ||--o{ AGENT_MCP_BINDING : "mcp_uid"
    AGENT_PROFILE ||--o{ AGENT_SKILL_BINDING : "agent_uid"
    SKILL_DEFINITION ||--o{ AGENT_SKILL_BINDING : "skill_uid"
    AGENT_PROFILE ||--o{ AGENT_KB_BINDING : "agent_uid"
    KNOWLEDGE_BASE ||--o{ AGENT_KB_BINDING : "kb_uid"
```

### 4.2 Phase 2A 完整表结构（9 张）

#### 表 1：`model_provider`（`app/models/llm/model_provider.py`）
> **表注释**：`模型供应商配置表`  
> **索引**：`uq_model_provider_uid (provider_uid, unique)`、`uq_model_provider_code (code, unique)`、`idx_model_provider_enabled (is_enabled, is_deleted)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `provider_uid` | `String(64)` | 否 | - | 供应商业务唯一标识（`prv_xxx`） |
| `code` | `String(64)` | 否 | - | 供应商唯一编码（如 `openai_main`、`deepseek_prod`） |
| `name` | `String(128)` | 否 | - | 供应商展示名称 |
| `provider_type` | `String(32)` | 否 | - | 协议类型（`ModelProviderType`） |
| `base_url` | `String(512)` | 是 | `None` | 自定义 API 网关或兼容协议地址 |
| `api_key_encrypted` | `Text` | 是 | `None` | 加密后的 API Key（严禁明文落库与对外回显） |
| `api_key_masked` | `String(64)` | 是 | `None` | 脱敏展示掩码（如 `sk-****a1b2`） |
| `extra_headers_json` | `JSON` | 否 | `{}` | 附加非敏感请求头配置 |
| `timeout_seconds` | `Integer` | 否 | `120` | 单次模型请求默认超时（秒） |
| `max_retries` | `Integer` | 否 | `2` | 临时网络/限流重试次数 |
| `is_enabled` | `Boolean` | 否 | `True` | 是否启用 |
| `is_default` | `Boolean` | 否 | `False` | 是否默认供应商 |
| `owner_id` | `BigInteger` | 是 | `None` | 创建人 ID |
| `remark` | `String(512)` | 是 | `None` | 备注说明 |

#### 表 2：`model_config`（`app/models/llm/model_config.py`）
> **表注释**：`模型目录与能力配置表`  
> **索引**：`uq_model_config_uid (model_uid, unique)`、`uq_model_config_provider_code (provider_uid, model_code, unique)`、`idx_model_config_enabled (is_enabled, state)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `model_uid` | `String(64)` | 否 | - | 模型配置业务唯一标识（`mdl_xxx`） |
| `provider_uid` | `String(64)` | 否 | - | 所属供应商 UID |
| `model_code` | `String(128)` | 否 | - | 上游 API 实际模型标识（如 `gpt-4o`、`claude-3-7-sonnet`） |
| `display_name` | `String(128)` | 否 | - | 前端展示名称 |
| `state` | `String(32)` | 否 | `ModelConfigState.ACTIVE` | 模型生命周期状态（`active` / `deprecated` / `disabled`） |
| `is_enabled` | `Boolean` | 否 | `True` | 是否允许新选择启用 |
| `is_default` | `Boolean` | 否 | `False` | 是否为系统默认对话模型 |
| `capabilities_json` | `JSON` | 否 | `[]` | 能力标签列表（`list[ModelCapability]`） |
| `supports_reasoning` | `Boolean` | 否 | `False` | 是否支持原生思考流（决定 `ThinkingMode.AUTO` 行为） |
| `supports_tools` | `Boolean` | 否 | `True` | 是否支持 Function / Tool Calling |
| `supports_vision` | `Boolean` | 否 | `False` | 是否支持图像输入 |
| `max_output_tokens` | `Integer` | 否 | `8192` | 单次最大输出 Token 数（注：已移除人为 `context_window` 限制，上下文上限交由上游模型决定） |
| `default_params_json` | `JSON` | 否 | `{}` | 默认推理参数（`temperature`、`top_p`、`reasoning_effort` 等） |
| `pricing_json` | `JSON` | 否 | `{}` | 参考单价配置（`input_per_1m`、`output_per_1m`、`currency`） |
| `sort_order` | `Integer` | 否 | `0` | 列表排序权重 |

#### 表 3：`agent_profile`（`app/models/agents/agent_profile.py` — 正式全量版）
> **表注释**：`智能体配置主表`  
> **索引**：`uq_agent_profile_uid (agent_uid, unique)`、`uq_agent_profile_code (code, unique)`、`idx_agent_profile_default (is_default, is_enabled, is_deleted)`、`idx_agent_profile_owner (owner_id, visibility, publish_state)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `agent_uid` | `String(64)` | 否 | - | Agent 业务唯一标识（`agt_xxx`） |
| `code` | `String(64)` | 否 | - | Agent 唯一编码（默认主 Agent 如 `default_coordinator`） |
| `name` | `String(128)` | 否 | - | Agent 显示名称 |
| `avatar_url` | `String(512)` | 是 | `None` | 头像地址 |
| `description` | `String(512)` | 是 | `None` | 职责简介（同时用于父 Agent 选择子 Agent 时的默认路由描述） |
| `tags_json` | `JSON` | 否 | `[]` | 业务分类标签列表 |
| `role_type` | `String(32)` | 否 | `AgentRoleType.GENERAL` | 角色定位（默认协调者 / 专家子 Agent / 通用） |
| `is_default` | `Boolean` | 否 | `False` | 是否为初始默认主 Agent（业务层保证同一作用域唯一） |
| `visibility` | `String(32)` | 否 | `AgentVisibility.PRIVATE` | 可见范围（`private` / `workspace` / `public`） |
| `publish_state` | `String(32)` | 否 | `AgentPublishState.DRAFT` | 发布状态（`draft` / `published` / `archived`） |
| `is_enabled` | `Boolean` | 否 | `True` | 是否启用 |
| `config_version` | `Integer` | 否 | `1` | 配置版本号（更新乐观锁，每次保存 `+1`） |
| `model_uid` | `String(64)` | 否 | - | 主模型配置 UID（引用 `model_config.model_uid`） |
| `fallback_model_uid` | `String(64)` | 是 | `None` | 降级备用模型 UID（主模型不可用时切换） |
| `model_params_override_json` | `JSON` | 否 | `{}` | 覆盖模型默认参数的局部配置（如 `temperature`、`max_tokens`） |
| `system_prompt` | `Text` | 否 | `""` | 用户编写的系统指令正文 |
| `prompt_variables_schema_json` | `JSON` | 否 | `{}` | 系统指令模板变量声明与默认值校验 Schema |
| `prompt_merge_strategy` | `String(32)` | 否 | `PromptMergeStrategy.APPEND_HARNESS` | 与内置 Harness 协作指令（拆任务/子 Agent 规则）的拼装顺序 |
| `subagent_selection_mode` | `String(32)` | 否 | `SubagentSelectionMode.BOUND_ONLY` | 可委派子 Agent 范围策略（默认白名单 `bound_only`） |
| `runtime_settings_json` | `JSON` | 否 | `{}` | 运行设置（写入前经 `AgentRuntimeSettings` 强校验） |
| `owner_id` | `BigInteger` | 是 | `None` | 创建者/归属用户 ID |
| `published_at` | `ShanghaiDateTime` | 是 | `None` | 最近一次发布时间 |

#### 表 4：`agent_version_snapshot`（`app/models/agents/agent_version_snapshot.py`）
> **表注释**：`Agent 发布版本快照表`  
> **索引**：`uq_agent_ver_uid (snapshot_uid, unique)`、`uq_agent_ver_num (agent_uid, config_version, unique)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `snapshot_uid` | `String(64)` | 否 | - | 快照唯一标识（`av_xxx`） |
| `agent_uid` | `String(64)` | 否 | - | 关联 Agent UID |
| `config_version` | `Integer` | 否 | - | 对应的发布版本号 |
| `snapshot_json` | `JSON` | 否 | `{}` | 完整无密钥配置快照（含模型、指令、运行设置及各类绑定关系） |
| `change_note` | `String(512)` | 是 | `None` | 版本变更说明 |
| `published_by_user_id` | `BigInteger` | 是 | `None` | 发布人 ID |

#### 表 5：`agent_subagent_binding`（`app/models/agents/agent_subagent_binding.py`）
> **表注释**：`主/子 Agent 协作委派绑定表`  
> **索引**：`uq_agent_subagent_pair (parent_agent_uid, child_agent_uid, unique)`、`idx_agent_subagent_parent (parent_agent_uid, is_enabled, sort_order)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `parent_agent_uid` | `String(64)` | 否 | - | 父 Agent UID |
| `child_agent_uid` | `String(64)` | 否 | - | 允许委派的子 Agent UID（Service 层严禁等于 `parent_agent_uid`） |
| `alias_name` | `String(64)` | 是 | `None` | 在父 Agent 视角下的子 Agent 别名 |
| `delegation_description` | `String(512)` | 是 | `None` | 覆盖子 Agent 默认简介的委派触发提示词 |
| `execution_mode_override` | `String(32)` | 是 | `None` | 覆盖默认执行模式（`sync` / `async_parallel`） |
| `max_calls_per_run` | `Integer` | 是 | `None` | 单次父 Run 中允许调用该子 Agent 的最大次数 |
| `is_enabled` | `Boolean` | 否 | `True` | 该绑定是否启用 |
| `sort_order` | `Integer` | 否 | `0` | 展示与提示词目录排序 |

#### 表 6：`tool_definition`（`app/models/tools/tool_definition.py`）
> **表注释**：`平台工具定义表`  
> **索引**：`uq_tool_def_uid (tool_uid, unique)`、`uq_tool_def_code (code, unique)`、`idx_tool_def_source (source_type, is_enabled)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `tool_uid` | `String(64)` | 否 | - | 工具业务唯一标识（`tol_xxx`） |
| `code` | `String(128)` | 否 | - | 工具唯一编码（暴露给模型的函数名） |
| `name` | `String(128)` | 否 | - | 工具显示名称 |
| `description` | `Text` | 否 | `""` | 工具用途说明（注入给模型） |
| `source_type` | `String(32)` | 否 | `ToolSourceType.CUSTOM_TOOL` | 工具来源分类（`ToolSourceType`） |
| `execution_type` | `String(32)` | 否 | `ToolExecutionType.PYTHON_BUILTIN` | 底层执行类型（`ToolExecutionType`） |
| `risk_level` | `String(32)` | 否 | `ToolRiskLevel.READ_ONLY` | 风险等级（`ToolRiskLevel`） |
| `callability` | `String(32)` | 否 | `ToolCallability.CALLABLE` | 可调用性状态（`ToolCallability`） |
| `input_schema_json` | `JSON` | 否 | `{}` | 参数 JSON Schema |
| `execution_config_json` | `JSON` | 否 | `{}` | 执行配置（如内置 Python Handler 路径或 HTTP Webhook 地址/方法） |
| `default_requires_approval` | `Boolean` | 否 | `False` | 默认是否需要人工审批 |
| `timeout_seconds` | `Integer` | 否 | `30` | 单次工具调用超时时间（秒） |
| `is_enabled` | `Boolean` | 否 | `True` | 是否启用 |
| `is_builtin` | `Boolean` | 否 | `False` | 是否为系统内置工具（内置工具不可删除） |
| `owner_id` | `BigInteger` | 是 | `None` | 创建者 ID |

#### 表 7：`agent_tool_binding`（`app/models/tools/agent_tool_binding.py`）
> **表注释**：`Agent 与工具绑定表`  
> **索引**：`uq_agent_tool_pair (agent_uid, tool_uid, unique)`、`idx_agent_tool_agent (agent_uid, is_enabled, sort_order)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `agent_uid` | `String(64)` | 否 | - | Agent UID |
| `tool_uid` | `String(64)` | 否 | - | 工具 UID |
| `is_enabled` | `Boolean` | 否 | `True` | 绑定是否启用 |
| `requires_approval_override` | `Boolean` | 是 | `None` | 审批显式覆盖（`True/False` 优先，`None` 继承工具与 Agent 策略） |
| `parameter_overrides_json` | `JSON` | 否 | `{}` | 固定注入或默认覆盖参数（不暴露给模型篡改） |
| `sort_order` | `Integer` | 否 | `0` | 排序权重 |

#### 表 8：`mcp_server`（`app/models/tools/mcp_server.py`）
> **表注释**：`MCP Server 注册配置表`  
> **索引**：`uq_mcp_server_uid (mcp_uid, unique)`、`uq_mcp_server_code (code, unique)`、`idx_mcp_server_enabled (is_enabled, health_state)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `mcp_uid` | `String(64)` | 否 | - | MCP Server 唯一标识（`mcp_xxx`） |
| `code` | `String(64)` | 否 | - | 唯一编码（用于工具命名空间前缀防重名） |
| `name` | `String(128)` | 否 | - | 展示名称 |
| `description` | `String(512)` | 是 | `None` | 服务用途说明 |
| `transport_type` | `String(32)` | 否 | `McpTransportType.STREAMABLE_HTTP` | 传输类型（`streamable_http` / `sse` / `stdio`） |
| `endpoint_url` | `String(512)` | 是 | `None` | HTTP/SSE 服务端点 URL |
| `command_json` | `JSON` | 是 | `None` | `stdio` 命令与参数（**生产多租户默认禁用，仅管理员白名单允许**） |
| `auth_type` | `String(32)` | 否 | `McpAuthType.NONE` | 鉴权方式（`McpAuthType`） |
| `auth_config_encrypted` | `Text` | 是 | `None` | 加密后的鉴权凭据 JSON（Token/Header，严禁明文回显） |
| `auth_config_masked` | `String(128)` | 是 | `None` | 脱敏展示掩码 |
| `timeout_seconds` | `Integer` | 否 | `30` | 连接与工具调用超时（秒） |
| `health_state` | `String(32)` | 否 | `McpHealthState.UNKNOWN` | 最近探测健康状态（`McpHealthState`） |
| `last_health_check_at` | `ShanghaiDateTime` | 是 | `None` | 最近一次探测时间 |
| `cached_tools_json` | `JSON` | 否 | `[]` | 最近同步发现的工具目录快照（名称/描述/Schema，供配置页离线勾选） |
| `default_requires_approval` | `Boolean` | 否 | `False` | 该 MCP Server 下工具默认是否需审批 |
| `is_enabled` | `Boolean` | 否 | `True` | 是否启用 |
| `owner_id` | `BigInteger` | 是 | `None` | 创建者 ID |

#### 表 9：`agent_mcp_binding`（`app/models/tools/agent_mcp_binding.py`）
> **表注释**：`Agent 与 MCP Server 绑定表`  
> **索引**：`uq_agent_mcp_pair (agent_uid, mcp_uid, unique)`、`idx_agent_mcp_agent (agent_uid, is_enabled, sort_order)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `agent_uid` | `String(64)` | 否 | - | Agent UID |
| `mcp_uid` | `String(64)` | 否 | - | MCP Server UID |
| `is_enabled` | `Boolean` | 否 | `True` | 绑定是否启用 |
| `allowed_tool_names_json` | `JSON` | 是 | `None` | 工具白名单（`None` 或空数组表示开放该 MCP 全部工具） |
| `blocked_tool_names_json` | `JSON` | 否 | `[]` | 工具黑名单（优先级高于白名单） |
| `approval_tool_names_json` | `JSON` | 否 | `[]` | 强制需要人工审批的工具名列表 |
| `sort_order` | `Integer` | 否 | `0` | 排序权重 |

### 4.3 Phase 2B 最小注册表与绑定表（4 张）

#### 表 10：`skill_definition`（`app/models/skills/skill_definition.py`）
> **表注释**：`技能最小注册表（Phase 2B 扩展点）`  
> **索引**：`uq_skill_def_uid (skill_uid, unique)`、`uq_skill_def_code (code, unique)`、`idx_skill_def_state (state, is_enabled)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `skill_uid` | `String(64)` | 否 | - | 技能业务唯一标识（`skl_xxx`） |
| `code` | `String(128)` | 否 | - | 技能唯一编码 |
| `name` | `String(128)` | 否 | - | 技能名称 |
| `description` | `String(512)` | 否 | - | 简短触发说明（注入目录供 Agent 判断何时按需加载） |
| `version` | `String(32)` | 否 | `"1.0.0"` | 技能版本号 |
| `state` | `String(32)` | 否 | `SkillState.ACTIVE` | 生命周期状态（`SkillState`） |
| `is_enabled` | `Boolean` | 否 | `True` | 是否启用 |
| `instructions_markdown` | `Text` | 是 | `None` | 轻量级指令正文（早期即可直接使用，Phase 2B 可扩展多文件包） |
| `package_uri` | `String(512)` | 是 | `None` | 技能包工作区/对象存储 URI（Phase 2B 扩展） |
| `tags_json` | `JSON` | 否 | `[]` | 技能标签 |
| `owner_id` | `BigInteger` | 是 | `None` | 创建者 ID |

#### 表 11：`agent_skill_binding`（`app/models/skills/agent_skill_binding.py`）
> **表注释**：`Agent 与技能绑定表`  
> **索引**：`uq_agent_skill_pair (agent_uid, skill_uid, unique)`、`idx_agent_skill_agent (agent_uid, is_enabled, sort_order)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `agent_uid` | `String(64)` | 否 | - | Agent UID |
| `skill_uid` | `String(64)` | 否 | - | 技能 UID |
| `load_mode` | `String(32)` | 否 | `SkillLoadMode.ON_DEMAND` | 加载模式（`on_demand` 省 Token / `always_inject` 常驻指令） |
| `is_enabled` | `Boolean` | 否 | `True` | 是否启用 |
| `sort_order` | `Integer` | 否 | `0` | 排序权重 |

#### 表 12：`knowledge_base`（`app/models/knowledge/knowledge_base.py`）
> **表注释**：`知识库最小注册表（Phase 2B 扩展点）`  
> **索引**：`uq_kb_uid (kb_uid, unique)`、`uq_kb_code (code, unique)`、`idx_kb_state (state, is_enabled)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `kb_uid` | `String(64)` | 否 | - | 知识库唯一标识（`kb_xxx`） |
| `code` | `String(64)` | 否 | - | 知识库唯一编码 |
| `name` | `String(128)` | 否 | - | 知识库名称 |
| `description` | `String(512)` | 否 | - | 内容领域描述（辅助 Agent 决定检索哪个知识库） |
| `state` | `String(32)` | 否 | `KnowledgeBaseState.EMPTY` | 索引就绪状态（`KnowledgeBaseState`） |
| `is_enabled` | `Boolean` | 否 | `True` | 是否启用 |
| `embedding_model_uid` | `String(64)` | 是 | `None` | 关联的 Embedding 模型 UID（引用 `model_config.model_uid`） |
| `default_retrieval_mode` | `String(32)` | 否 | `KnowledgeRetrievalMode.HYBRID` | 默认检索模式（`hybrid` / `semantic` / `keyword`） |
| `document_count` | `Integer` | 否 | `0` | 已入库文档数量（冗余统计字段） |
| `owner_id` | `BigInteger` | 是 | `None` | 创建者 ID |

#### 表 13：`agent_kb_binding`（`app/models/knowledge/agent_kb_binding.py`）
> **表注释**：`Agent 与知识库绑定表`  
> **索引**：`uq_agent_kb_pair (agent_uid, kb_uid, unique)`、`idx_agent_kb_agent (agent_uid, is_enabled, sort_order)`

| 字段名 | 类型 | 可空 | 默认值 | 中文注释与设计说明 |
| :--- | :--- | :---: | :---: | :--- |
| `agent_uid` | `String(64)` | 否 | - | Agent UID |
| `kb_uid` | `String(64)` | 否 | - | 知识库 UID |
| `retrieval_mode_override` | `String(32)` | 是 | `None` | 覆盖知识库默认检索模式 |
| `top_k` | `Integer` | 否 | `5` | 默认召回切片数量 |
| `score_threshold` | `Integer` | 否 | `0` | 最低相似度阈值（百分制整数 `0..100`，避免浮点精度差异） |
| `is_enabled` | `Boolean` | 否 | `True` | 是否启用 |
| `sort_order` | `Integer` | 否 | `0` | 排序权重 |

### 4.4 ORM 编码示范（严格遵从 `BACKEND_GUIDELINES.md` §5 & §11）

#### 示例 A：`app/models/agents/agent_profile.py`
```python
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import (
    AgentPublishState,
    AgentRoleType,
    AgentVisibility,
    PromptMergeStrategy,
    SubagentSelectionMode,
)
from app.models.base import CustomBaseModel, ShanghaiDateTime


class AgentProfile(CustomBaseModel):
    """智能体配置主模型，统一管理基本信息、模型绑定、系统指令与运行设置。"""

    __table_name__ = "agent_profile"
    __table_args__ = (
        Index("uq_agent_profile_uid", "agent_uid", unique=True),
        Index("uq_agent_profile_code", "code", unique=True),
        Index("idx_agent_profile_default", "is_default", "is_enabled", "is_deleted"),
        Index("idx_agent_profile_owner", "owner_id", "visibility", "publish_state"),
        {
            "comment": "智能体配置主表",
        },
    )

    agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="Agent 业务唯一标识")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="Agent 唯一编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="Agent 显示名称")
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="头像地址")
    description: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="职责简介")
    tags_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, comment="业务分类标签列表")
    role_type: Mapped[str] = mapped_column(String(32), nullable=False, default=AgentRoleType.GENERAL, comment="Agent 角色定位")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否为初始默认主 Agent")
    visibility: Mapped[str] = mapped_column(String(32), nullable=False, default=AgentVisibility.PRIVATE, comment="可见范围")
    publish_state: Mapped[str] = mapped_column(String(32), nullable=False, default=AgentPublishState.DRAFT, comment="发布状态")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    config_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="配置乐观锁版本号")
    model_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="主模型配置 UID")
    fallback_model_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="降级备用模型 UID")
    model_params_override_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="模型参数局部覆盖")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="系统指令正文")
    prompt_variables_schema_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="指令模板变量 Schema")
    prompt_merge_strategy: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=PromptMergeStrategy.APPEND_HARNESS,
        comment="与内置 Harness 指令合并策略",
    )
    subagent_selection_mode: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=SubagentSelectionMode.BOUND_ONLY,
        comment="可委派子 Agent 范围策略",
    )
    runtime_settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="运行设置结构化配置")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="归属用户 ID")
    published_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="最近一次发布时间")
```

#### 示例 B：`app/models/tools/mcp_server.py`
```python
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import McpAuthType, McpHealthState, McpTransportType
from app.models.base import CustomBaseModel, ShanghaiDateTime


class McpServer(CustomBaseModel):
    """MCP Server 注册与健康探测配置模型。"""

    __table_name__ = "mcp_server"
    __table_args__ = (
        Index("uq_mcp_server_uid", "mcp_uid", unique=True),
        Index("uq_mcp_server_code", "code", unique=True),
        Index("idx_mcp_server_enabled", "is_enabled", "health_state"),
        {
            "comment": "MCP Server 注册配置表",
        },
    )

    mcp_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="MCP Server 业务唯一标识")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="MCP Server 唯一编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="展示名称")
    description: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="服务用途说明")
    transport_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=McpTransportType.STREAMABLE_HTTP,
        comment="传输协议类型",
    )
    endpoint_url: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="HTTP 或 SSE 端点地址")
    command_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="stdio 启动命令配置（仅管理员白名单可用）")
    auth_type: Mapped[str] = mapped_column(String(32), nullable=False, default=McpAuthType.NONE, comment="鉴权方式")
    auth_config_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True, comment="加密后的鉴权凭据")
    auth_config_masked: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="脱敏鉴权提示")
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30, comment="连接与工具调用超时秒数")
    health_state: Mapped[str] = mapped_column(String(32), nullable=False, default=McpHealthState.UNKNOWN, comment="最近探测健康状态")
    last_health_check_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="最近一次健康探测时间")
    cached_tools_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list, comment="最近同步的工具目录快照")
    default_requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="默认是否需要人工审批")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建者 ID")
```

---

## 5. 运行设置 Schema 与审批判定优先级

### 5.1 `AgentRuntimeSettings`（Pydantic v2 强校验契约）
`agent_profile.runtime_settings_json` 在写入与读取时均通过如下 Schema 严格校验，并直接注入 `AgentRunner` 护栏：

```python
from typing import Literal

from pydantic import BaseModel, Field

from app.core.enums import ApprovalPolicy, ThinkingMode


class AgentRuntimeSettings(BaseModel):
    """Agent 运行时行为与资源护栏配置。"""

    thinking_mode: ThinkingMode = Field(
        default=ThinkingMode.AUTO,
        description="思考模式策略：disabled 关闭、auto 按模型能力自动开启、enabled 强制开启",
        examples=[ThinkingMode.AUTO],
    )
    reasoning_effort: Literal["low", "medium", "high"] = Field(
        default="medium",
        description="思考深度档位（映射到支持该参数的模型）",
        examples=["medium"],
    )
    max_steps: int = Field(
        default=30,
        ge=1,
        le=200,
        description="单次 Run 允许的最大模型推理步数",
        examples=[30],
    )
    max_subagent_depth: int = Field(
        default=3,
        ge=0,
        le=6,
        description="允许递归委派子 Agent 的最大深度（0 表示禁止委派）",
        examples=[3],
    )
    max_concurrent_subagents: int = Field(
        default=5,
        ge=1,
        le=20,
        description="单次 Run 允许同时并行运行的子 Agent 上限",
        examples=[5],
    )
    run_timeout_seconds: int = Field(
        default=600,
        ge=10,
        le=3600,
        description="单次 Run 墙钟总超时时间（秒）",
        examples=[600],
    )
    tool_timeout_seconds: int = Field(
        default=30,
        ge=1,
        le=600,
        description="默认单次工具调用超时时间（秒）",
        examples=[30],
    )
    approval_policy: ApprovalPolicy = Field(
        default=ApprovalPolicy.ON_RISKY_TOOLS,
        description="工具审批策略：never 自动放行、on_risky_tools 高风险拦截、always 全部拦截",
        examples=[ApprovalPolicy.ON_RISKY_TOOLS],
    )
    artifact_offload_threshold_bytes: int = Field(
        default=8192,
        ge=1024,
        le=262144,
        description="工具输出超过该字节数时自动落盘为 Artifact 并仅返回摘要",
        examples=[8192],
    )
    context_compaction_trigger_ratio: float = Field(
        default=0.75,
        ge=0.3,
        le=0.95,
        description="历史上下文占模型 context_window 比例超过该阈值时触发摘要压缩",
        examples=[0.75],
    )
    keep_recent_turns: int = Field(
        default=6,
        ge=1,
        le=50,
        description="触发上下文压缩时保留的最近完整对话轮数",
        examples=[6],
    )
    enable_planning: bool = Field(
        default=True,
        description="是否默认挂载任务拆解与进度追踪工具（PlanningToolset）",
        examples=[True],
    )
    enable_subagent_delegation: bool = Field(
        default=True,
        description="是否允许挂载子 Agent 委派工具（SubAgentToolset）",
        examples=[True],
    )
```

### 5.2 四级审批判定优先级（`ApprovalResolver`）
为避免 `Agent`、`Tool`、`MCP`、`Binding` 多处审批开关产生歧义，运行时严格按以下优先级从高到低判定某次工具调用是否触发 `DeferredToolRequests` / `run_interrupt`：

1. **豁免只读内置 Harness 工具**：`PlanningToolset`（更新任务进度）、`ArtifactToolset.read_artifact`、`SkillToolset.list/load` 等纯只读内置工具默认不触发人工审批，保证对话流畅性。
2. **绑定级显式覆盖最高优先**：
   - 普通工具：`agent_tool_binding.requires_approval_override` 非 `None` 时直接采用其布尔值；
   - MCP 工具：工具名命中 `agent_mcp_binding.approval_tool_names_json` 时强制为 `True`。
3. **Agent 级 `approval_policy` 判定**：
   - `ApprovalPolicy.ALWAYS` → 除第 1 条豁免外全部需要审批；
   - `ApprovalPolicy.ON_RISKY_TOOLS` → 当 `tool_definition.default_requires_approval == True` 或 `mcp_server.default_requires_approval == True` 或 `tool_definition.risk_level in {WRITE_DESTRUCTIVE, EXTERNAL_SIDE_EFFECT}` 时需要审批；
   - `ApprovalPolicy.NEVER` → 自动放行。
4. **不可调用兜底拒绝**：若工具处于 `ToolCallability.DISABLED` 或 `MISCONFIGURED`，在装配阶段直接不暴露给模型（不进入审批流程）。

---

## 6. Phase 2B Runtime Toolset 接口契约（Skills & 知识库）

Phase 2B 的内部管道（RAG 入库/向量检索、Skill 包编辑/沙箱）独立演进，但对外暴露给 `AgentFactory` 与 `PydanticAI` 的接口契约在此定型：

### 6.1 `SkillToolset` 渐进式加载契约
- **`always_inject` 技能**：在 `AgentFactory` 装配阶段直接拼入系统指令，适用于短小高频规则。
- **`on_demand` 技能（推荐默认）**：仅向系统指令注入极简目录（`code + name + description`），同时挂载两个只读工具：
  - `list_available_skills() -> list[SkillSummaryOut]`
  - `load_skill(skill_code: str) -> SkillContentOut`（按需拉取完整 `instructions_markdown` 及关联说明，避免上百个技能撑爆上下文窗口）。

### 6.2 `KnowledgeRetrievalToolset` 检索契约
```python
from typing import Protocol

from pydantic import BaseModel, Field

from app.core.enums import KnowledgeRetrievalMode


class KnowledgeChunkHit(BaseModel):
    """知识库检索命中的标准化切片结构。"""

    kb_uid: str = Field(description="命中的知识库 UID", examples=["kb_01JXYZ"])
    document_uid: str = Field(description="来源文档 UID", examples=["doc_01JABC"])
    document_title: str = Field(description="来源文档标题", examples=["产品定价手册 v2.pdf"])
    chunk_id: str = Field(description="切片唯一标识", examples=["chk_0042"])
    content: str = Field(description="切片正文内容", examples=["企业版按席位阶梯计价..."])
    score: float = Field(ge=0.0, le=1.0, description="归一化相关度分数", examples=[0.88])
    citation_label: str = Field(description="用于回答引用的可读标注", examples=["产品定价手册 v2.pdf#p12"])


class KnowledgeRetrieverProtocol(Protocol):
    """知识库检索引擎抽象协议（Phase 2B 可无缝替换向量库实现）。"""

    async def search(
        self,
        *,
        query: str,
        kb_uids: list[str],
        top_k: int,
        score_threshold: float,
        retrieval_mode: KnowledgeRetrievalMode,
    ) -> list[KnowledgeChunkHit]:
        """按指定知识库范围与检索策略返回标准化命中列表。"""
        ...
```
> 检索结果若总字节数超过 `artifact_offload_threshold_bytes`，自动通过 `ArtifactToolset` 落盘为 `ArtifactKind.JSON` 产物并向模型返回精简引用列表 + `artifact_uid`。

---

## 7. 运行时快照契约与 `AgentFactory` 动态装配流程

### 7.1 `agent_run.agent_config_snapshot_json` 标准结构（零明文密钥）
每次根 Run 或子 Run 启动时，由 `AgentConfigSnapshotBuilder` 读取数据库配置并冻结为无密钥 JSON 写入 `agent_run.agent_config_snapshot_json`，确保运行中途修改后台配置不会污染正在执行的 Run，也保证历史 Trace 完全可复现：

```json
{
  "schema_version": 1,
  "agent": {
    "agent_uid": "agt_default_01",
    "code": "default_coordinator",
    "name": "默认协调助手",
    "role_type": "default_coordinator",
    "config_version": 3
  },
  "model": {
    "model_uid": "mdl_01JABC",
    "provider_uid": "prv_01JXYZ",
    "provider_type": "anthropic",
    "model_code": "claude-3-7-sonnet",
    "supports_reasoning": true,
    "supports_tools": true,
    "context_window": 200000,
    "effective_params": {
      "temperature": 0.2,
      "max_tokens": 8192
    },
    "fallback_model_uid": "mdl_01JDEF"
  },
  "instructions": {
    "system_prompt": "你是企业研发协同总控助手...",
    "prompt_merge_strategy": "append_harness",
    "rendered_variables": {}
  },
  "runtime_settings": {
    "thinking_mode": "enabled",
    "reasoning_effort": "medium",
    "max_steps": 30,
    "max_subagent_depth": 3,
    "max_concurrent_subagents": 5,
    "run_timeout_seconds": 600,
    "tool_timeout_seconds": 30,
    "approval_policy": "on_risky_tools",
    "artifact_offload_threshold_bytes": 8192,
    "context_compaction_trigger_ratio": 0.75,
    "keep_recent_turns": 6,
    "enable_planning": true,
    "enable_subagent_delegation": true
  },
  "subagents": [
    {
      "agent_uid": "agt_research_01",
      "alias_name": "researcher",
      "delegation_description": "负责联网与文档深度调研，输出结构化对比结论",
      "execution_mode": "sync",
      "max_calls_per_run": 5
    }
  ],
  "tools": [
    {
      "tool_uid": "tol_web_search",
      "code": "web_search",
      "execution_type": "http_webhook",
      "risk_level": "read_only",
      "effective_requires_approval": false,
      "timeout_seconds": 20
    }
  ],
  "mcp_servers": [
    {
      "mcp_uid": "mcp_github_01",
      "code": "github",
      "transport_type": "streamable_http",
      "endpoint_url": "https://mcp.internal/github",
      "allowed_tool_names": ["list_issues", "get_pull_request"],
      "blocked_tool_names": [],
      "approval_tool_names": ["create_issue"],
      "default_requires_approval": false,
      "timeout_seconds": 30
    }
  ],
  "skills": [
    {
      "skill_uid": "skl_sql_audit",
      "code": "sql_audit",
      "load_mode": "on_demand",
      "description": "SQL 性能与安全审查规范"
    }
  ],
  "knowledge_bases": [
    {
      "kb_uid": "kb_arch_docs",
      "code": "arch_docs",
      "name": "内部架构文档库",
      "retrieval_mode": "hybrid",
      "top_k": 5,
      "score_threshold": 60
    }
  ]
}
```

### 7.2 `AgentFactory` 动态装配流程

```mermaid
flowchart TD
    SNAP["Frozen agent_config_snapshot_json"]
    CRED["CredentialStore: Decrypt Provider & MCP Secrets On-the-Fly"]
    MOD["Build PydanticAI Model (+ Fallback Model & Thinking Settings)"]
    PROMPT["Compose System Instructions (User Prompt + Harness Rules + always_inject Skills + SubAgent Catalog)"]

    subgraph TOOLSETS["Assemble Modular Toolsets"]
        T1["PlanningToolset (if enable_planning)"]
        T2["SubAgentToolset (if enable_subagent_delegation & depth < max_depth)"]
        T3["ArtifactToolset (Explicit & Auto-Offload)"]
        T4["FunctionToolset (Bound Tools + ApprovalResolver Wrapper)"]
        T5["MCPToolset (Bound MCP Servers + Allow/Block/Approval Wrapper)"]
        T6["SkillToolset (on_demand Progressive Loader)"]
        T7["KnowledgeRetrievalToolset (Bound KBs)"]
    end

    PAI["Ready-to-Run PydanticAI Agent Instance"]

    SNAP --> CRED
    SNAP --> MOD
    CRED --> MOD
    SNAP --> PROMPT
    SNAP --> TOOLSETS
    CRED --> T5
    MOD --> PAI
    PROMPT --> PAI
    TOOLSETS --> PAI
```

### 7.3 凭据加密与脱敏规范
- 在 `app/core/config.py` 新增环境变量配置 `CREDENTIAL_ENCRYPTION_KEY: str | None = None`（生产环境必填，开发环境缺失时可由 `SECRET_KEY` 经 HKDF 派生并打印 `WARNING`）。
- 加密实现统一收口在 `app/core/security.py`（Fernet / AES-GCM），入库前加密并生成脱敏掩码（保留前 3 位与后 4 位，中间以 `****` 替代）；更新配置时若前端未传入新密钥（`None` 或空），保留原密文不变。

---

## 8. 核心管理 API 与前端配置体验约定

### 8.1 管理面 REST 接口清单

| 领域 | 路径 | 用途 |
| :--- | :--- | :--- |
| **模型供应商与模型** | `GET/POST /api/v1/llm/providers`、`PUT/DELETE /api/v1/llm/providers/{provider_uid}`、`POST /api/v1/llm/providers/{provider_uid}/test` | 供应商 CRUD（响应仅含 `api_key_masked` + `has_api_key`）与连通性测试 |
| **模型目录** | `GET/POST /api/v1/llm/models`、`PUT/DELETE /api/v1/llm/models/{model_uid}` | 模型目录、能力标签与上下文窗口维护 |
| **Agent 配置** | `GET/POST /api/v1/agents`、`GET/PUT/DELETE /api/v1/agents/{agent_uid}`、`POST /api/v1/agents/{agent_uid}/publish`、`GET /api/v1/agents/{agent_uid}/versions` | Agent 全量配置（强制校验 `config_version` 乐观锁）、发布版本快照与历史回溯 |
| **Agent 绑定管理** | `PUT /api/v1/agents/{agent_uid}/subagents`、`PUT .../tools`、`PUT .../mcp-servers`、`PUT .../skills`、`PUT .../knowledge-bases` | 原子化保存各类绑定列表与覆盖策略 |
| **工具与 MCP** | `GET/POST /api/v1/tools`、`GET/POST/PUT/DELETE /api/v1/mcp-servers`、`POST /api/v1/mcp-servers/{mcp_uid}/test`、`POST /api/v1/mcp-servers/{mcp_uid}/sync-tools` | 工具目录维护、MCP 探测健康状态与实时拉取/缓存工具清单 |
| **Skills & 知识库（2B 最小注册）** | `GET/POST/PUT/DELETE /api/v1/skills`、`GET/POST/PUT/DELETE /api/v1/knowledge-bases` | 最小元信息注册，供 Agent 配置页即刻完成绑定联调 |

### 8.2 前端配置体验约定（对齐 `FRONTEND_GUIDELINES.md`）
1. **乐观锁冲突保护**：编辑 Agent 保存时必传当前 `config_version`；若服务端返回 `409 Conflict`，界面展示冲突提示并**保留用户当前未保存输入**，提供核对与重新提交路径。
2. **历史模型失效不静默清空**：`ModelSelector` 遇到已停用或已下线的历史 `model_uid` 时，保留该选中项并标注不可用原因，严禁静默清空导致误保存。
3. **密钥单向写入**：供应商与 MCP 编辑表单的密钥框默认为空占位（提示“已配置，留空则保持不变”），永不回显明文密钥。
4. **独立状态语义**：Agent 启停、发布状态、MCP 健康探测、工具可调用性分别以独立 `Tag` 渲染，不互相推导。

---

## 9. Phase 3 扩展落地记录

截至 2026-12-11，Phase 3 已在原有配置模型基础上增量扩展以下能力与接口：

1. **Embedding 模型分类与对话隔离**：
   - 模型发现（`GET /api/v1/llm/providers/{provider_uid}/discover-models`）自动识别 Embedding 模型并返回 `is_embedding`；模型管理页新增「对话 / 推理模型」与「向量模型（Embedding）」用途区分与紫色 `Embedding` 标签，对话与 Agent 模型选择器自动过滤纯 Embedding 模型。
2. **MCP、知识库与 Skills 统一两层决策路由与独立导航**：
   - `yp_mcp_server`、`yp_knowledge_base` 与 `yp_skill_definition` 均新增 `allow_auto_match`（默认 `True`），支持按需开启「自动匹配」或设为「仅手动」；运行快照统一记录 `mcp_routing` / `kb_routing` / `skill_routing`，并在对话 Run Inspector 抽屉中透明展示必选/自动匹配/跳过统计与命中依据。
   - 前端侧边栏已将原「工具与资源」拆分为独立的 **「工具与 MCP」**（`/tools`）、**「技能 Skills」**（`/skills`）与 **「知识库」**（`/knowledge-bases`）三个一级菜单与独立懒加载页面。
3. **新增 REST 接口清单**：
   - **附件多模态**：`POST /api/v1/attachments`、`GET /api/v1/attachments/{attachment_uid}/content`、`DELETE /api/v1/attachments/{attachment_uid}`。
   - **知识库 RAG 文档与召回**：`GET/POST /api/v1/knowledge-bases/{kb_uid}/documents`、`GET /api/v1/knowledge-bases/{kb_uid}/documents/{doc_uid}/chunks`、`DELETE /api/v1/knowledge-bases/{kb_uid}/documents/{doc_uid}`、`POST /api/v1/knowledge-bases/{kb_uid}/reindex`、`POST /api/v1/knowledge-bases/{kb_uid}/retrieve`。
