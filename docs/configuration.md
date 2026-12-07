# 配置与运行限额

查阅附件容量、模型与 Agent 参数、覆盖顺序、长任务设置和排查方法。

[文档总览](README.md) · [项目首页](../README.md)

## 附件容量与运行参数配置

API 与 worker 通过同一套环境配置读取附件容量和单次调用时限。可在 `.env.development.local` 配置本机值，部署时使用环境变量；完整参数见 `.env.example`。配置加载后在进程内缓存，修改后须重启 API 与 worker，前端重新加载页面以读取当前配置。

新 Run 默认共享 30 分钟累计执行预算、30 次模型调用和 50 次工具调用。等待排队和人工审批时暂停累计执行计时，审批本身默认在 24 小时后到期。MCP 协议会话空闲与累计存活预算也暂停计算人工审批等待，协议会话数量配额仍生效。

| 配置项 | 默认值 | 生效范围 |
| --- | --- | --- |
| `ARTIFACT_UPLOAD_MAX_BYTES` | `20971520`（20 MiB） | 对话上传单文件字节上限；multipart 请求总限额自动按 5 个文件加 1 MiB 开销计算。 |
| `ATTACHMENT_CONTEXT_MAX_BYTES` | `20971520`（20 MiB） | 本轮附件提取正文及 JSON 元信息的 UTF-8 字节预算；预检查与 worker 共用。 |
| `AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS` | `300` | 新 Agent 和独立 Run 的单次模型时限。普通生成与历史摘要使用保存值，部署变量留空可关闭默认倒计时。 |
| `AGENT_MAX_MODEL_TIMEOUT_SECONDS` | `3600` | Agent 及供应商管理允许设置的模型或请求超时上限。 |
| `AGENT_DEFAULT_TOOL_TIMEOUT_SECONDS` | `120` | 新 Agent 默认的单次工具调用时限。 |
| `AGENT_MAX_TOOL_TIMEOUT_SECONDS` | `3600` | 允许设置的单次工具调用时限上限。 |
| `AGENT_DEFAULT_MAX_OUTPUT_TOKENS` | `4096` | 创建 Agent 时省略额度采用的单次输出 Token 默认值；Agent 显式传 `null` 可交由供应商决定。 |
| `AGENT_MAX_OUTPUT_TOKENS` | `65536` | Agent 创建、修改时允许填写的最大整数额度；不约束显式 `null`，也不代表供应商实际输出上限。 |
| `AGENT_MODEL_CONNECTION_MAX_RETRIES` | `1` | 模型尚未返回数据时，白名单瞬时错误最多额外尝试的次数。范围 0–3，0 停用额外尝试。 |
| `AGENT_MODEL_CONNECTION_RETRY_DELAY_SECONDS` | `1` | 指数退避的基准秒数，范围 0–30。供应商等待提示可延长等待，所有尝试共用原单次模型时限。 |
| `AGENT_APPROVAL_TTL_SECONDS` | `86400` | 新建工具审批的有效期秒数。 |
| `AGENT_DEFAULT_MAX_MODEL_CALLS` | `30` | Run 的默认模型调用数。留空关闭默认上限。 |
| `AGENT_DEFAULT_MAX_TOOL_CALLS` | `50` | Run 的默认工具调用数。留空关闭默认上限。 |
| `AGENT_DEFAULT_RUN_TIMEOUT_SECONDS` | `1800` | Run 的累计执行秒数。排队与等待人工审批期间暂停计时。留空关闭上限。 |
| `WORKER_SHUTDOWN_GRACE_SECONDS` | `60` | Worker 收到终止信号后等待在途 Run 完成的秒数。 |
| `MCP_TOOL_SCHEMA_MODE` | `static` | `static` 全量绑定；`dynamic` 在 Run 固定授权集合内用 `tool_search` 搜索并按需绑定 MCP Schema。不是供应商原生功能开关；其他工具保持原方式，API/Worker 须配置一致。 |
| `MCP_CONNECT_TIMEOUT_SECONDS` | `10` | MCP HTTP 建连、写入及连接池等待时限。 |
| `MCP_DISCOVERY_TIMEOUT_SECONDS` | `15` | 页面发现 MCP 工具的一次完整操作，包含建连、握手及分页。 |
| `MCP_CALL_TIMEOUT_SECONDS` | `120` | 一次正式 MCP 操作，包含建连、握手、工具结构复核及远端调用；各阶段共享本次时限。 |
| `MCP_RESPONSE_MAX_BYTES` | 1048576（1 MiB），1 KiB–16 MiB。 | MCP SDK 解码前的传输接收硬上限，Run 复用连接累计；未完整接收的外部写响应仍可能为结果未知。 |
| `MCP_RESULT_MAX_BYTES` | 8388608（8 MiB），1 KiB–10 MiB。 | 解码后响应 JSON 留存预算，与传输预算独立；已确认成功但留存超限不会自动重做操作。不是解析器内存硬配额。 |
| `MCP_RESULT_PREVIEW_BYTES` | 8192（8 KiB），1–32 KiB。 | 模型预览正文预算；有界元数据另计。结果分页每页最多此值四分之一的 Unicode 字符，避免中文/emoji 放大字节。 |
| `MCP_RESULT_MAX_PER_RUN` | 20，1–100。 | 每 Run 的 MCP 与脚本共用大结果留存数量，沿用原配置键。计入 Artifact 用户容量和数量配额，删除不返还本轮名额。 |
| `SCRIPT_RESULT_MAX_BYTES` | 65536（64 KiB），1–256 KiB。 | 正式 Run 的脚本 JSON 序列化后留存上限，与 stdout/stderr 各自的 64 KiB 采集硬上限独立。 |
| `SCRIPT_RESULT_PREVIEW_BYTES` | 8192（8 KiB），1–32 KiB。 | 正式 Run 的脚本模型可见预览正文预算，元数据另计。每个分页最多返回此值四分之一的 Unicode 字符。 |
| `MCP_SESSION_IDLE_SECONDS` | 300 秒，5–3600。 | 同一 Run 的 MCP 会话空闲预算，不包含人工审批等待；恢复后继续使用原连接及剩余预算。 |
| `MCP_SESSION_MAX_SECONDS` | 3600 秒，10–86400。 | 协议会话累计有效存活预算，不包含人工审批等待；等待中保留有健康拥有者的容器与目录，失主仍由资源核对回收。 |
| `MCP_SESSION_MAX_PER_RUN` | 8，1–64。 | 每个 Run 同时保留的会话上限；按实际用户、Run、连接及配置/凭据版本隔离。 |
| `MCP_SESSION_MAX_PER_WORKER` | 64，1–1024。 | 每个 Worker 的会话资源上限，达到后在发送业务请求前拒绝。 |
| `KNOWLEDGE_SEARCH_TIMEOUT_SECONDS` | `60` | 一次知识检索，HTTP 检索与 Agent 检索共用。 |
| `KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS` | `60` | 一批嵌入请求，检索与索引共用，并受嵌入供应商请求时限约束。 |
| `SCRIPT_EXECUTION_TIMEOUT_SECONDS` | `30` | 一次正式脚本执行，适用于用户 Tool 和 Skill 脚本。 |
| `SCRIPT_TEST_TIMEOUT_SECONDS` | `10` | 页面上的 Tool 和 Skill 脚本试运行。 |
| `SCRIPT_SANDBOX_MEMORY_MIB` | `128` | 单个脚本容器内存 MiB，32–4096；不允许额外 swap。 |
| `SCRIPT_SANDBOX_CPUS` | `1` | 单个脚本容器 CPU 配额，大于 0 且不超过 4。 |
| `SCRIPT_SANDBOX_PIDS_LIMIT` | `64` | 单个脚本容器进程数，16–256。 |
| `SCRIPT_SANDBOX_TMPFS_MIB` | `8` | `/tmp` 容量 MiB，1–512，也计入容器内存。 |
| `SCRIPT_SANDBOX_NOFILE_LIMIT` | `256` | 单个脚本进程文件描述符软硬上限，64–65536。 |
| `RUNTIME_RECURSION_LIMIT` | `512` | 每次执行或审批恢复的 LangGraph 最大图步数；包括编排和中间件步骤，不等于模型或工具调用次数，也不是秒数。 |

正式调用的有效时限按调用类型确定：

- 模型：Agent/Run 保存的 `model_timeout_seconds` 为正整数时控制一次调用的整体等待；为空时不设置平台倒计时，Worker 不补默认值，历史摘要遵守相同规则。供应商 `timeout_seconds` 独立控制 SDK 请求；OpenAI、兼容服务、Ollama 和 Azure 的异步流式数据块等待也显式使用供应商请求时限，SSE 心跳不会延长它。留空不取消供应商、网关或模型服务自身的限制；设置了平台倒计时时，较短的限制可能先触发。
- MCP：`min(Agent.tool_timeout_seconds, MCP_CALL_TIMEOUT_SECONDS)`；HTTP 建连另受 `MCP_CONNECT_TIMEOUT_SECONDS` 约束。初始化、结构复核和调用共享一次 MCP 预算，SDK 进度通知不延长它。工具发现使用单独的发现预算。
- 知识检索：Agent 中使用 `min(Agent.tool_timeout_seconds, KNOWLEDGE_SEARCH_TIMEOUT_SECONDS)`；独立 HTTP 检索采用部署的检索时限。嵌入请求还受 `min(嵌入供应商.timeout_seconds, KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS)` 约束，完整检索预算覆盖其内的多次嵌入和召回。
- 脚本：正式执行使用 `min(Agent.tool_timeout_seconds, SCRIPT_EXECUTION_TIMEOUT_SECONDS)`；页面试运行使用 `SCRIPT_TEST_TIMEOUT_SECONDS`。容器在超时或取消时清理；超时不会自动重放脚本或外部写入。
- Skill：纯文档 Skill 按授权的 `read_file` 工具读取，没有独立的整个 Skill 倒计时；Skill 调用的模型、MCP、脚本和知识库遵循各自的时限。

例如，为较长的审查任务配置工程默认值；已有 Agent 和供应商还需按下方对照表分别修改页面中的已保存值：

```dotenv
ARTIFACT_UPLOAD_MAX_BYTES=20971520
ATTACHMENT_CONTEXT_MAX_BYTES=20971520
AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS=1200
AGENT_MAX_MODEL_TIMEOUT_SECONDS=3600
AGENT_DEFAULT_TOOL_TIMEOUT_SECONDS=300
AGENT_MAX_TOOL_TIMEOUT_SECONDS=3600
AGENT_DEFAULT_MAX_OUTPUT_TOKENS=16384
AGENT_MAX_OUTPUT_TOKENS=65536
AGENT_MODEL_CONNECTION_MAX_RETRIES=1
AGENT_MODEL_CONNECTION_RETRY_DELAY_SECONDS=1
MCP_CONNECT_TIMEOUT_SECONDS=10
MCP_DISCOVERY_TIMEOUT_SECONDS=30
MCP_CALL_TIMEOUT_SECONDS=300
KNOWLEDGE_SEARCH_TIMEOUT_SECONDS=120
KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS=90
SCRIPT_EXECUTION_TIMEOUT_SECONDS=180
SCRIPT_TEST_TIMEOUT_SECONDS=30
AGENT_DEFAULT_RUN_TIMEOUT_SECONDS=3600
RUNTIME_RECURSION_LIMIT=512
```

上述时限、容量、输出整数额度和图步数必须大于零；连接重试次数及重试等待允许为 0。三个 Agent 默认值不能超过各自可设置上限。已经保存的 Agent 参数优先，新 Run 固定为配置快照；修改环境默认值不会改写已有 Agent 或历史 Run。已有 Agent 需在编辑页保存新的模型/工具超时、输出 Token，新提交的 Run 才采用新数值。供应商请求时限在供应商页面单独调整；输出还受实际模型能力和上下文窗口约束，大文件容量不代表模型能容纳同等大小输入。

`max_model_calls`、`max_tool_calls`、`max_total_tokens` 是每轮累计预算，与上表中的单次时限、单次输出上限分别生效：

| 参数 | 创建时省略或传 `null` | 填写时的范围与用途 |
| --- | --- | --- |
| `max_model_calls` | Run 使用 `AGENT_DEFAULT_MAX_MODEL_CALLS`。 | `1～100`，限制本轮可开始的模型调用次数，包含历史摘要、连接重试与纠正回合。 |
| `max_tool_calls` | Run 使用 `AGENT_DEFAULT_MAX_TOOL_CALLS`。 | `1～100`，限制本轮工具调用次数，失败调用也计数。 |
| `max_total_tokens` | 默认 `null`，不设置该项上限。 | `1～10000000`，限制本轮上游报告的累计 Token，包含输入和输出。 |

会话任务在 Agent 创建/编辑接口配置这些预算，提交时保存到 Run 快照；AG-UI 提交使用已授权 Agent 和会话的配置，不接受调用方另行指定预算。Agent 更新时省略字段保留原值，传 `null` 清除该项上限；`0` 不是关闭上限的合法值。这三项没有对应的环境默认数值，默认 `null` 也不会关闭单次调用时限、单次输出上限或图步数限制。模型是否报告完整用量决定累计 Token 的可核算范围；本轮已超额后会停止后续调用，无法保证上游单次请求不会越过剩余额度。

模型目录中的 `context_window` 应填写当前供应商部署实际允许的窗口，不能直接照搬模型宣传上限。输入、系统提示、工具定义及预留输出共同占用窗口；例如部署窗口为 65536、完整输入已超过 32768 Token 时，再预留 32768 输出会被上游以 HTTP 400 拒绝，延长超时不能解决。Run 的 `context_budget` 可查看工具/系统/历史/附件等的近似 Token 与字节分解，前端可展开诊断；组件计数不含共同封装，估算不用于账单。未登记窗口时无法在本地可靠预检。平台将 SDK 上下文异常、明确的 `context_length_exceeded` 及兼容服务的最大上下文拒绝归为 `context_window_exceeded`，普通参数错误仍归为 `model_error`；摘要调用同样保留上下文原因码，不重发这类 400，也不保存上游错误正文。

自动摘要会把原始会话转存到检查点中的 `/conversation_history/*.md` 虚拟文件。模型可通过 `read_file` 的 `offset`、`limit` 分段回读当前线程实际存在的历史原文，补充摘要遗漏的附件事实；这些读取执行相同的运行授权、工具次数、租约和超时检查。宿主机路径、其他线程文件、嵌套路径及路径穿越不在授权范围内；既有 Skill 文件仍单独核对绑定与权限。

输出 Token 上限和调用时限需要分别判断。模型以 `length`、`max_tokens` 等结束原因停止时，平台记录 `failed/model_output_limit_exceeded`，不会把部分回答标为完成，也不会在相同额度下自动补救文件或执行被截断的工具参数；本轮已报告的模型用量仍进入 Run 和调用记录。思考模型可能在正文、工具参数生成前耗尽输出额度；应结合 Agent 的“模型思考模式”“最大输出 Token”、实际模型能力、上下文窗口和单次模型时限调整。没有明确的输出截断标记且最终正文为空时，仍记录 `empty_response`；不能仅凭输出用量等于上限判断截断。

Agent 的 `model_timeout_seconds` 支持显式 `null`：清空“单次模型超时（秒）”后保存，或在创建/修改请求中发送 `"model_timeout_seconds": null`。后续 Run 保留该空值快照，普通生成、连接重试和历史摘要不再套用平台默认倒计时；供应商连接的 `timeout_seconds`、上游限制、取消操作及其他预算仍生效。已有 Agent 的整数配置和历史 Run 不自动改变；默认值调整仅影响后续创建，清空 Agent 参数仅影响后续提交的运行。

Agent 的 `max_output_tokens` 支持显式 `null`：前端清空“最大输出 Token”后保存，或在 Agent 创建/修改请求中发送 `"max_output_tokens": null`，后续 Run 快照保留空值，支持的供应商请求不再发送 `max_tokens`、`max_completion_tokens` 或对应的输出额度参数。创建时省略字段仍使用 `AGENT_DEFAULT_MAX_OUTPUT_TOKENS`，修改时省略则保留原值；`0` 仍非法，既有整数配置和历史 Run 快照保持原值。此模式由供应商采用自身默认额度及模型硬上限，不保证自动使用模型最大输出能力；平台单次模型时限、已配置的累计 Token/费用/次数预算仍生效。Anthropic Messages 必须填写额度，配置或切换到该供应商时会返回明确提示，避免 SDK 隐式补额度。数据库结构变更后执行 `uv run alembic upgrade head`，再重启 API 与 worker。

未指定输出额度且已登记模型窗口时，上下文规划为生成预留窗口的四分之一，扣除固定开销后计算输入预算，摘要阈值为输入预算的 75%；这不改变 SDK 请求中的空输出参数。未登记窗口时无法据此证明输入可容纳；供应商自身限制和实际分词仍可能导致上下文拒绝。供应商报错继续使用脱敏故障码返回；即使请求没有指定额度，上游正常响应中的 `length`、`max_tokens` 等截断标记仍记录为 `model_output_limit_exceeded`，不会把不完整回答或工具参数当作成功，也不会以同样参数盲目重试。

Agent 编辑页 → 运行设置提供“模型思考模式”：`auto`（跟随模型，默认）、`enabled`（启用思考）、`disabled`（关闭思考）。`yp_agent_config.thinking_mode` 保存偏好，每次提交固定到 `yp_agent_run.agent_thinking_mode`；worker 使用该快照构造模型，修改 Agent 不改变已有 Run。Agent 创建/更新接口接受 `thinking_mode`，AG-UI 对话提交不覆盖该偏好，Run 响应返回 `agent_thinking_mode`；重复提交键须保持原偏好。

当前显式启闭仅适配实现 `chat_template_kwargs.enable_thinking` 的 `openai_compatible` 服务，参数通过 SDK 的 `extra_body` 写入请求体。其他供应商类型须使用 `auto`；Agent 保存、会话模型目录及提交会检查兼容性。兼容协议类型也不代表具体上游一定支持该扩展，需在目标服务验证。关闭思考不会关闭工具调用，工具仍按既有权限及自动选择规则使用；它也不能保证任意长报告都能在配置额度内生成。

`GET /api/v1/agents/runtime-limits` 向已登录用户返回附件限额、Agent 默认值、分类调用时限及图步数限制，不返回密钥、完整环境配置或整轮倒计时字段。页面读取该接口，加载失败时可以重试。知识库上传 10 MiB、生成产物 10 MiB、图片 2 MiB、脚本入参 64 KiB 及各格式解析页数/行数继续按各自限制处理。

## 模型与 Agent 配置对照及长任务实践

以下“默认值”来自当前代码和 `.env.example`，不是本机或生产环境一定采用的值。工程配置见 `app/core/config.py` 的 `BaseConfig`，页面当前可填写上限来自 `GET /api/v1/agents/runtime-limits`，已保存的具体参数以模型、供应商和 Agent 详情为准。Token、UTF-8 字节、秒数、调用次数和图步数分别计量，不能互相换算成同一项额度。

### 配置来源、覆盖顺序与生效时间

| 配置层 | 配置入口与读取规则 | 修改后的生效范围 |
| --- | --- | --- |
| 工程环境 | `FAST_API_ENV` 选择环境。常规加载的同名值优先级从高到低为：进程环境变量 → 开发环境 `.env.development.local` → `.env.<环境>` → `.env` → `ENV_FILE` 指定文件 → `BaseConfig` 代码默认值；不存在的可选文件跳过，显式指定但不存在的 `ENV_FILE` 会报错。 | API、worker 分别在进程内缓存，修改后需要两者重启并使用同一配置来源；`ENV_FILE` 在当前实现中首先装载，不是最高优先级。生产环境不加载开发本地文件。 |
| 工程默认值 `AGENT_DEFAULT_*` | 仅在创建 Agent 且对应字段省略时补默认值；Agent 新建页会先填入当前默认值。 | 修改默认值不会覆盖已有 Agent，也不会改历史 Run；需要编辑已有 Agent，再提交新任务。 |
| 工程上限 `AGENT_MAX_*` | 校验页面/API 允许填写的最大整数值，三个 `AGENT_DEFAULT_*` 不能超过对应上限。 | 调高上限只放宽后续填写校验，不会自动调高 Agent 值、供应商能力或模型部署窗口。 |
| 模型与供应商页面 | 管理员在“模型管理”维护连接、部署窗口、价格及已验证能力；Agent 通过模型 ID 引用它们。 | 保存通常无需重启。连接、模型标识和部署窗口等在执行器领取时读取；已经构造的模型实例不会在调用途中动态重建。启用成本预算时的价格/币种在提交时另存快照。修改被 Agent 默认模型引用的连接关键项、模型 ID/声明能力/窗口或停用时，接口可能要求先更换 Agent 默认模型。 |
| Agent 页面 | 默认模型、生成温度、思考模式、输出额度、模型/工具时限及每轮预算保存在 Agent。 | 保存无需重启；新提交的 Run 固定这些生成参数和预算快照，修改不改变已排队、正在运行或历史 Run 中的 Agent 快照。 |
| 会话选模 | 新会话采用 Agent 默认模型；已有会话使用自身选定模型，可在空闲时切换。 | 修改 Agent 默认模型不替换已有会话模型。切换时会重新校验文本/工具能力、思考模式、窗口和成本配置。模型目录的“默认”标记也不会批量覆盖已有 Agent 或会话。 |
| 请求重试与新测试 | 同一协议 `runId` 和相同完整输入表示同一次提交；重试保持用户消息 ID 不变，返回原业务 Run。 | 验证新配置时，等待当前运行结束或显式取消，重新读取公开历史后生成新的协议 `runId` 和用户消息 ID；会话版本通过 `forwardedProps.expected_session_version` 校验，Agent 修改采用当前 `expected_version`。 |

环境文件中的数值配置省略时使用上表优先级找到的值，所有来源均省略才使用代码默认。不要用 `KEY=`、`null` 或 `0` 表示通用的“无限制”：正整数配置的空字符串/`null` 会校验失败，只有字段明确允许时 `0` 才有专门含义。页面清空和 API 显式 JSON `null` 的规则按下表逐项判断；更新请求省略字段通常表示保留原值。

### 模型与供应商页面参数

| 页面字段 / API 参数 | 创建时默认、空值与范围 | 实际作用及使用建议 |
| --- | --- | --- |
| 供应商类型 `kind`、地址 `base_url` | 类型必选；地址通常必填，Gemini/Bedrock 由适配器按类型处理默认地址。 | 类型决定 SDK、认证和扩展参数路径；兼容协议不保证供应商实现了全部扩展。供应商模型 ID 需填写实际可调用的标识，显示名称可自行命名。 |
| API 密钥 / 自定义请求头 | 是否必需由供应商类型决定；编辑页留空保留已保存的凭据，API 显式 `null` 可清除凭据并重新校验。 | 使用页面保存或部署的凭据机制；页面不会回显已保存的密钥。清空输入框并保存不会自动清除原密钥。 |
| 接口版本 `api_version` / 区域 `region` | 一般可选，Azure 版本、Bedrock 区域等按供应商要求必填；缺失不是无限制。 | 填写与实际连接一致的值，避免把接口/鉴权错误当作模型或工具超时。 |
| 请求超时 `timeout_seconds` | 接口新建默认 `min(15, AGENT_MAX_MODEL_TIMEOUT_SECONDS)` 秒，页面通常初填 15；正整数，不能清空，最大值采用同一工程上限。 | 供应商 SDK 请求等待限制，与 Agent 单次调用总时限同时生效；OpenAI 系适配器的数据块等待也采用该值。长任务只调 Agent 到 1200 秒、供应商仍为 15 秒，仍可能提前中断。 |
| 声明能力 `capabilities` / 已验证能力 `verified_capabilities` | 声明默认空列表，表示待配置；声明不能传 `null`。 | 勾选能力不等于验证通过。Agent 使用已验证文本能力；绑定 Skill、Tool、知识库还要求已验证工具能力；图片等功能也要验证对应能力。整体“未全部验证”不表示每一项都不能用，查看单项 ✓。 |
| 实际访问状态 `availability_failure` / `availability_checked_at` | 系统维护；默认未知，不通过手动配置宣告可用。 | 实际调用确认 404、401、403 时阻断选择与发送，保留历史能力验证。管理员修复部署、接口或授权后测试文本调用，成功解除阻断；短暂网络、429、5xx 不形成持续阻断。 |
| 部署上下文窗口 `context_window` | 默认 `null`，页面留空表示未知；填写时必须为正整数。 | 包含输入、系统指令、历史、工具契约/结果及输出。未知窗口不会被视为真实无限上下文，平台无法据此可靠预检并依赖框架默认摘要阈值；填大数字不会扩容供应商部署。应登记当前服务实际允许的值。 |
| 输入 / 输出价格 `input_price`、`output_price` | 默认 `null` 表示未知；`0` 是合法的零估算价格，不能用未知代替零。最多 6 位小数，单位为每百万 Token。 | 成本预算要求输入、输出价格完整；按统一单价估算，未单独处理供应商其他计费项。价格留空不会限制普通调用，但不能启用需要该价格的成本预算。 |
| 币种 `price_currency` | 默认 `USD`，三位大写代码；不能清空。 | 价格和 Agent 成本上限使用此币种，平台不进行汇率换算。估算成本不是供应商账单硬限额。 |
| 启用状态 / 模型默认标记 | 新建默认启用；模型默认标记初始为否。 | 停用会影响可选性与执行前复核；默认标记不替代 Agent 的显式默认模型配置。更改连接关键参数或模型 ID/声明能力后需重新验证能力。 |

### Agent 页面参数与空值语义

| 页面字段 / API 参数 | 创建默认与留空含义 | 工程关联、填写范围和任务影响 |
| --- | --- | --- |
| 默认模型 `default_model_id` | API 必填，页面从可用模型中选择，不能传 `null`。 | 影响新会话；已有会话选模独立。绑定 Skill、Tool 或知识库后，应选择通过工具能力验证的模型。 |
| 系统指令 `system_prompt` | 默认空字符串，允许清空；空指令不等于请求没有平台/Skill 系统内容。 | 最多 32768 字符，每次请求占用输入窗口；长任务建议明确分章节审查、依据定位、结构化字段及产物要求。 |
| 生成温度 `temperature` | 默认 `1`，范围 `0～2`，不能为空；`0` 为合法温度。 | 控制随机性，不能增加输出长度或延长时间。供应商可能有额外约束；若支持可调温度，结构化审查可从较低温度试起，以实际质量比较。 |
| 最大输出 Token `max_output_tokens` | 创建时省略采用 `AGENT_DEFAULT_MAX_OUTPUT_TOKENS=4096`；页面清空或 API 显式 `null` 表示不向供应商指定额度；修改时省略保留原值。 | 整数范围 `1～AGENT_MAX_OUTPUT_TOKENS`，代码上限默认 65536；该上限不是模型实际能力。正文、工具参数和上游报告的思考输出可能共同占额度。`null` 使用供应商默认额度，不能保证无限或自动用满最大输出。Anthropic 要求填写整数。 |
| 模型思考模式 `thinking_mode` | 默认 `auto`（跟随供应商），不能清空；`auto` 不等于关闭思考。 | `enabled/disabled` 仅支持已实现 `enable_thinking` 扩展的 OpenAI 兼容服务。长思考同时消耗时间和输出额度；关闭思考仍保留工具权限，具体质量和扩展支持需在目标服务验证。 |
| 单次模型超时 `model_timeout_seconds` | 创建时省略采用 `AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS`，显式 `null` 始终清空，修改时省略保留原值。 | 留空不设置平台倒计时，继续使用供应商连接的请求超时及上游限制。填写时为正整数，最大 `AGENT_MAX_MODEL_TIMEOUT_SECONDS`（默认 3600）；每次完整调用分别计时，含思考、正文、工具参数生成和连接重试等待；历史摘要同样使用此值。 |
| 单次工具超时 `tool_timeout_seconds` | 创建时省略采用 `AGENT_DEFAULT_TOOL_TIMEOUT_SECONDS=120` 秒；不能为空。 | 正整数，最大 `AGENT_MAX_TOOL_TIMEOUT_SECONDS`（默认 3600）；MCP、知识检索、脚本采用该值与对应工程分类时限的较小值。纯 Skill 文档读取没有独立的整个 Skill 倒计时。 |
| 每轮模型调用上限 `max_model_calls` | 默认 `null`；留空不设置本轮该项上限，填写 `1～100`；`0` 非法。 | 不受 `AGENT_DEFAULT_*` 补值；包括生成、摘要、模型自我纠正及允许的连接重试。整轮长不等于某一次超时，但累计调用仍可能触顶。 |
| 每轮工具调用上限 `max_tool_calls` | 默认 `null`；留空不设置本轮该项上限，填写 `1～100`；`0` 非法。 | Skill 文件读取、正式工具调用和失败调用都会消耗次数；需要为读取说明、校验、修正和最终渲染预留次数。 |
| 每轮总 Token 上限 `max_total_tokens` | 默认 `null`；留空不设置本轮累计上限，填写 `1～10000000`；`0` 非法。 | 累计上游报告的输入 + 输出，包含摘要；历史在不同请求中重复发送会重复计入。与单次输出上限、模型窗口分别生效；启用后不能取得完整用量会失败，单次请求可能越过剩余额度。 |
| 每轮估算成本上限 `max_estimated_cost` | 默认 `null`；留空不设本轮该项上限，填写至少 `0.000001`、最多 6 位小数；`0` 非法。 | 依赖所选模型的完整价格和用量；按价格/币种快照累计，无法取得用量时不能可靠执行该预算。单次请求可能超出剩余额度；未启用此预算时 Run 的估算累计值不能当作完整账单。 |
| Skill / Tool / 知识库关联 | 默认空列表，表示未关联；空列表可清除关联，列表不能为 `null`。 | Skill 和 Tool 不设置关联数量上限（系统提示中的 Skill 目录按约 2048 Token 预算展示，超出部分只列名称）、知识库最多 8 项；提示词提及名称不能授予权限。关联越多，所需工具说明及上下文也可能增加；不要把缺少绑定或权限失败当作额度不足。 |

使用空输出额度前须按[数据库迁移与测试](testing.md#数据库与测试)完成结构升级，并重启 API 与 Worker。每轮预算的 `null` 只关闭该项本地限制，模型窗口、供应商限制、单次时限、图步数、权限及资源配额继续生效。对话统一通过 AG-UI 提交；时限、每轮预算和输出上限由 Agent 配置快照决定，不能通过协议输入覆盖。

### 长任务中容易遗漏的工程阈值

| 工程参数 / 入口 | 代码默认值与空值规则 | 与页面参数的组合及排查重点 |
| --- | --- | --- |
| `MCP_CONNECT_TIMEOUT_SECONDS` | 10 秒，正整数，不能清空/设 0。 | MCP 建连、写入和连接池等待有独立限制；整次调用的预算较大也不能覆盖较短的建连限制。 |
| `MCP_DISCOVERY_TIMEOUT_SECONDS` | 15 秒，正整数。 | 页面发现工具时的总时限，含握手和分页；与对话中的正式调用时限独立。 |
| `MCP_CALL_TIMEOUT_SECONDS` | 120 秒，正整数。 | 正式 MCP 总预算为 `min(Agent.tool_timeout_seconds, 此值)`，含初始化、契约复核及调用；进度通知不会刷新总预算。 |
| `MCP_STDIO_PROFILES` | `{}`，JSON 对象。 | stdio 固定镜像和启动配置；API/Worker 保持一致，镜像提前导入。配置和禁网限制见 [MCP Tool](tools.md#mcp-tool)。 |
| `KNOWLEDGE_SEARCH_TIMEOUT_SECONDS` | 60 秒，正整数。 | Agent 检索预算为 `min(Agent.tool_timeout_seconds, 此值)`；独立检索接口也使用此工程值，完整检索涵盖其内的嵌入和召回。 |
| `KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS` | 60 秒，正整数。 | 单批嵌入预算还受嵌入供应商 `timeout_seconds` 限制；只调高聊天模型供应商不能解决嵌入超时。 |
| `SCRIPT_EXECUTION_TIMEOUT_SECONDS` / `SCRIPT_TEST_TIMEOUT_SECONDS` | 正式 30 秒 / 页面试运行 10 秒，均为正整数。 | 正式 Tool 和 Skill 脚本采用 `min(Agent.tool_timeout_seconds, 正式时限)`；试运行独立使用测试时限。依赖环境构建还有独立的 `SCRIPT_DEPENDENCY_BUILD_TIMEOUT_SECONDS=180`，不是脚本运行时限。 |
| `AGENT_MODEL_CONNECTION_MAX_RETRIES` / `AGENT_MODEL_CONNECTION_RETRY_DELAY_SECONDS` | 额外重试 1 次，退避基准 1 秒。范围分别为 0–3 次、0–30 秒。 | OpenAI/Anthropic SDK 及对应兼容服务在返回模型数据前，只有白名单故障允许重试。退避基准为 0 时仍遵循供应商等待提示。 |
| `RUNTIME_RECURSION_LIMIT` | 512，正整数。 | 单次执行/审批恢复的图步数，包含中间件及编排，不等于调用次数。通常先排查重复循环，再决定是否提高。旧 `RUN_EXECUTION_TIMEOUT_SECONDS` 已不生效。 |
| `ARTIFACT_UPLOAD_MAX_BYTES` / `ATTACHMENT_CONTEXT_MAX_BYTES` | 各 20971520 字节（20 MiB），正整数。 | 分别限制对话上传单文件和本轮正文/元信息总字节；满足容量检查仍可能超过模型 Token 窗口。窗口不足时按章节/批次审查并汇总，摘要后需要细节可分段回读已授权历史。 |
| `TOOL_CALL_GLOBAL_LIMIT` / `TOOL_CALL_USER_LIMIT` / `TOOL_CALL_RUN_LIMIT` | 16 / 4 / 2，均至少 1。 | 限制同时执行的工具数量，和 `max_tool_calls` 的累计次数不同。容量不足时应检查并发、资源和租约，单纯延长超时不能增加容量。 |
| 文件存储与配额 | 所有者默认最多 1 GiB、1000 个文件，保留期 30 天；生成单文件等还有各自上限。 | 参考“文件存储”“开发环境文件盘点与手动清理”。长任务完成文字审查后仍需有容量生成/发布文件；开发测试应定期盘点，不要把渲染或配额错误统称模型超时。 |
| worker / 代理 / 浏览器 | `GET /api/v1/health/worker` 检查 worker；反向代理/模型服务的时限由其部署决定。 | 无 worker 会排队，重启运行中的 worker 可能中断任务；心跳和租约用于判断存活，不是任务总时限。前端断线、刷新或某个预览请求被取消不等于 Run 已取消，应查询 Run 状态并恢复事件流。 |

### 按场景选择配置起点

以下数值是本项目的调试起点，不是保证完成时间或模型能力声明；先登记真实部署窗口，测量首包等待、模型整次耗时、工具耗时与上游用量，再为正常波动留出余量。调整工程默认值后，务必同步检查已有 Agent 和供应商页面值。不要为了测试一项参数而直接放大所有限制。

| 实际场景 | 模型与供应商页面 | 工具与工程分类时限 | 预算、上下文和流程 |
| --- | --- | --- | --- |
| 普通短问答 | Agent 单次模型 60～120 秒；供应商请求等待可从相近范围验证；输出 2048～4096 Token。 | 无工具可保留默认；有工具根据各自耗时设置。 | 可用较小且明确的调用/费用预算；思考模式先保持已验证的配置。 |
| 长文施工方案审查、结构化校验和报告 | Agent 单次模型 600～1200 秒；供应商请求超时同步检查，可从 600～1200 秒验证；输出从模型可支持的 16384 开始评估，或清空观察供应商默认行为。 | Agent 工具 300 秒；正式脚本可从 180 秒、MCP 300 秒、检索 120 秒/嵌入 90 秒验证，仅修改实际用到的分类；试运行时限另设。 | 开发定位阶段可清空每轮预算，观察真实调用/用量后再设置；生产用实测值加余量。保留读取 Skill、校验修正、最终渲染和回复所需次数。 |
| 思考模型首包慢或持续推理 | Agent 单次模型可从 1200～1800 秒验证，供应商等待同步覆盖预期首包/数据块等待。 | 模型思考耗时不需要同步放大脚本执行时限。 | 思考消耗输出额度；长时间仅有思考时，应比较受支持的关闭思考配置、缩小单次审查范围或切换已验证模型，不能保证调大额度会结束思考。 |
| 多轮、多步骤、历史较长 | 每次调用时限按单次耗时设置，整轮可以明显长于它。 | 分类时限按每次操作设置，避免把整轮分钟数直接填到每个工具。 | 为摘要、重复输入和纠正预留预算；示例：10 次调用每次输入约 40000、输出约 10000，累计约 500000 Token，另加摘要/重试，预算填 100000 会过早耗尽。 |
| 长时间远程 MCP 或大批检索 | 未变慢的聊天模型参数保持原值；单独检查嵌入供应商。 | 同步放宽 Agent 工具与实际分类时限，覆盖建连、握手、嵌入等内部阶段；超出默认工程可填上限时先调整相应 `AGENT_MAX_*`。 | 控制并发、分页和每批规模；远程服务本身的限额仍需核对。长耗时操作返回结果后才进入下一次模型调用。 |
| 文件输入接近部署窗口 | 填写实际 `context_window`，为输入和输出共同留空间。 | 上传容量按文件需要配置；解析/检索耗时分别评估。 | 示例：窗口 65536、指定输出 16384 时，最终完整请求按 SDK 的 5% 余量得到约 45875 Token 输入上限，包含消息、系统指令和工具；摘要触发沿用平台固定开销计算值的 75%，并受最终请求保护约束。估算仍非上游保证。清空输出额度时按登记窗口的四分之一预留生成空间，再扣固定开销；完整请求与摘要阈值共同遵守该输入预算。该预留不会向供应商发送固定输出上限，实际思考/正文仍可能触及供应商限制。 |

长文审查的 Agent 字段示例（在 Agent 编辑接口提交，修改时另附当前 `expected_version`；供应商页面还需检查 `timeout_seconds`，不会由此自动修改）：

```json
{
  "model_timeout_seconds": 1200,
  "tool_timeout_seconds": 300,
  "max_output_tokens": null,
  "thinking_mode": "auto",
  "max_model_calls": null,
  "max_tool_calls": null,
  "max_total_tokens": null,
  "max_estimated_cost": null
}
```

该示例采用供应商默认输出额度且清除了四项每轮预算，适合定位实际用量；正式运行的费用预算应结合业务要求和实测值设置。单次模型时限和部署分类限制继续生效。正式复测建议新建会话、使用同一份输入和模型对比；记录 `run_id`、`failure_code`、调用时间线及已报告用量，避免同时改变多项参数后无法确定改善来源。

### 按故障原因调整配置

| 状态 / 故障码或现象 | 先检查什么 | 对应处理 |
| --- | --- | --- |
| `timed_out / model_execution_timeout` | Agent/Run 的单次模型时限、最后一次模型调用和思考耗时。 | 有正常进展但预算不足时调大 Agent 单次时限；若一直思考/重复循环，缩小任务或比较模型/思考配置。 |
| `timed_out / provider_timeout` | 供应商请求/数据块等待时限，以及模型服务/网络/代理等待。 | 同步调整实际供应商或上游部署；只调 Agent 不足以覆盖较短的供应商限制。 |
| `timed_out / tool_execution_timeout` | 实际工具类型、Agent 工具时限、分类时限和内部阶段。 | 按上述 `min(...)` 规则调整两层，区分正式执行、页面试运行、发现和依赖构建。 |
| `failed / model_output_limit_exceeded` | 单次输出额度、实际供应商默认额度、思考输出及截断标记。 | 在真实窗口和模型能力允许时增加额度、清空交由供应商决定，或分批/改变思考模式；延长超时不增加 Token 额度。 |
| `failed / context_window_exceeded` | 实际部署窗口、输入/工具/历史长度与输出预留。 | 登记正确窗口、减少单次输入和工具上下文、按批审查；不能通过把目录窗口填写得比部署更大来修复。 |
| `failed / model_call_budget_exceeded`、`tool_call_budget_exceeded` | Run 中的每轮次数快照、摘要/失败/纠正调用是否计入。 | 在新 Run 中提高对应次数或清空；相同参数的模型自我纠正并不是固定重试次数配置。 |
| `failed / token_budget_exceeded`、`cost_budget_exceeded` | 已报告累计用量、重复输入、价格/币种与每轮预算。 | 核实计量后提高或清空对应预算，缩小每轮任务；单次请求可能越过剩余额度。 |
| `failed / token_usage_unavailable`、`cost_usage_unavailable` | 已开启的累计预算及供应商是否返回完整用量。 | 选择/修正能报告所需用量的供应商，或在接受失去该预算保护的前提下清空对应预算；增加数值不能补齐缺失用量。 |
| `failed / model_not_found`、`model_authentication`、`model_access_denied` | 调用记录中的 404、401、403、供应商实际模型 ID、部署路由、地址和当前 Key 授权。 | 在供应商侧恢复模型或修正连接/授权后，回到模型目录测试文本调用；成功后刷新会话模型状态。重发、重建 Agent 或调大超时无法修复访问拒绝。 |
| `failed / model_error`、`empty_response`、`summary_error` | 调用记录、供应商接口/能力、脱敏日志及对应模型/摘要阶段。 | 区分参数/连接/格式/空正文问题，不能统一视为额度低；输出截断另有明确故障码。 |
| `failed / graph_step_limit_exceeded`、`tool_capacity_exceeded` | 重复调用、图步数及工具并发/租约。 | 分别处理循环或容量；图步数和工具累计次数是不同限制。 |
| 校验工具失败或 `artifact_required` | 工具结果中的字段错误、脚本入参、报告模板、产物类型及文件配额。 | 修正输入/Skill 契约或产物流程；模型修正并再次调用会计次数，没有统一的“工具失败固定重试三次”。 |
| `lease_expired`、`lease_monitor_error` 或长时间排队 | worker 健康、进程日志、数据库连接/锁及租约。 | 恢复执行环境后按状态重新提交；避免在任务执行中重启 worker，不通过单纯延长模型超时修复。 |
| 预览请求 `(canceled)`、SSE 断开或刷新页面 | Run 是否仍为 `running`、是否出现终态事件。 | 先查询状态并恢复消息/事件读取，不因前端单次请求结束而重复创建任务；需要停止任务时使用显式取消。 |
| 历史 `timed_out / queue_timeout` | 对应 Run 保存的排队期限、Worker 在线状态及排队积压。 | 当前 AG-UI 入口不开放自定义排队预算；先核对历史运行和 Worker 状态。单次模型时限仅在模型调用时生效。 |
| `execution_timeout` 或旧整轮超时记录 | 是否为历史记录、内部执行调用方显式传入的时限。 | 当前默认对话无整轮总倒计时，旧 `RUN_EXECUTION_TIMEOUT_SECONDS` 不控制新对话；不要据此反复增加无效环境变量。 |

当前可直接核对的实现位置：`app/core/config.py`、`app/schemas/agents/agent.py`、`app/schemas/models/provider.py`、`app/schemas/runtime_limits.py`、`app/services/tools/call_timeouts.py`、`app/services/models/model_adapter.py`、`app/services/sessions/session_models.py`、`app/services/runs/run_manager.py` 与 `app/services/runs/run_executor.py`。本文中的建议用于选择可解释的配置，不保证供应商、网络、工具契约或模型生成必定成功。

## 工作区整轮模型额度

新轮次默认最多预留 48 次模型请求，由 `WORKSPACE_CHAT_MAX_MODEL_CALLS` 控制。路由分批、子 Run、补证及汇总共用此额度，连接重试也占一个名额。Workflow 可通过 `WORKFLOW_MAX_MODEL_CALLS` 配置单独的整轮上限，省略时沿用工作区上限。审批恢复或 Worker 重启会沿用已保存的额度。预算耗尽时保留已完成的成员交付。

`WORKSPACE_CHAT_MAX_ROUTING_CALLS` 可为新轮次额外设置路由调用上限。初筛、分工选择以及修正无效输出的请求均占用路由额度，同时计入整轮请求数。例：整轮上限为 48，路由上限为 8，路由最多占 8 次。该值随轮次预算保存，省略时仅使用整轮上限。

候选超过 24 位时，默认按名称、别名、描述、可见 Skill 和自有工具摘要召回，最多向文本模型传入 `WORKSPACE_CHAT_ROUTING_TOP_K` 位候选（默认 8）。将 `WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID` 设为已验证的嵌入模型 ID，可叠加向量排序。索引在进程内复用。待计算候选向量超过 128 条时，优先为关键词命中的候选计算最多 128 条向量。嵌入请求占用路由额度。嵌入不可用或超过 12 秒时使用关键词召回。关键词无有效命中时分批回退，最多 8 批和 24 次文本请求，超出时提示用户缩小范围或点名。

`WORKSPACE_CHAT_PARALLEL_LIMIT` 控制同一协作轮次同时占用的执行槽，默认 2。处于执行中或正在取消的任务占槽，等待审批时释放。SQLite 开发环境的调度上限为尽力限制。

可用 `WORKSPACE_CHAT_MAX_RESERVED_TOKENS` 和 `WORKSPACE_CHAT_MAX_RESERVED_COST` 限制整轮已结算和在途额度。请求前按完整输入估算和配置的输出上限预留，输出上限缺省时按模型上下文窗口的四分之一估算。供应商报告用量后按实际 Token 结算，成本继续按预留时固定的同币种价格估算。费用币种由 `WORKSPACE_CHAT_BUDGET_CURRENCY` 指定。例中输入估计为 200 Token，输出上限为 100 Token，先预留 300 Token。供应商报告实际使用 200 Token 后，另外 100 Token 可供本轮后续请求使用。未取得用量的调用在租约失效或独立请求到期后按预留额保守结算。部署改动应用于新轮次。

### 用户与组织额度

以下额度默认关闭，普通 Run、工作区成员、路由和汇总共用同一预留账本。相关 Token 与成本维度均无限额时，请求跳过明细预留和结算。整轮调用次数继续原子计数，实际用量由运行与模型调用记录提供。每次模型请求同时占用整轮、用户和组织额度，任一不足即整体回滚，并在 Run 中记录 `model_call_budget_exceeded`。收到供应商用量后按差额释放，未报告用量的请求保留预留。API 和 Worker 须使用相同配置。

| 配置 | 说明 |
| --- | --- |
| `MODEL_CALL_USER_DAILY_MAX_TOKENS` | 每位用户按上海自然日累计的 Token 上限，例如 `500000`。 |
| `MODEL_CALL_USER_MONTHLY_MAX_TOKENS` | 按用户 ID 设置上海自然月上限，例如 `{"1":5000000}`。登录调用与个人 API Key 共用余额，见[个人 API Key](authentication-and-models.md)。 |
| `MODEL_CALL_BILLING_ORGANIZATIONS` | 按组织标识设置成员与共享日上限，例如 `{"finance":{"owner_ids":[1,2],"daily_max_tokens":1000000}}`。同一用户只能归属一个组织，组织标识应保持稳定。成员转组或跨日结算时，仍调整原组织、原记账日。 |

`WORKSPACE_CHAT_DISPATCH_ENABLED` 默认开启，可暂停工作区的新任务派发和 Workflow 新执行。历史读取和在途任务继续按当前权限处理。详见 [Workflow](workflows.md)。

## 删除主对话后的保留期

删除主对话后，主对话和子会话立即从工作区隐藏。`WORKSPACE_DELETED_THREAD_RETENTION_DAYS` 默认 30 天，从删除事务的更新时间起算。超过保留期后，Worker 每分钟最多清理 100 个主对话的派发记录、整轮额度和调用结算明细。主对话删除标记、Run、消息和导出文件继续按各自的保留与授权规则处理。普通模型 Run 保留原轮次归属，以便已生成文件继续复核来源权限。

## MCP 审批部署约束

HTTP MCP 默认可连接公网地址。管理员在 MCP 连接页面保存内网或回环 URL 时，服务端将当前解析的 IP 随该连接版本一起保存。发现、执行和回收会重新解析，解析结果包含新地址时拒绝连接。管理员可重新保存连接以登记新地址。已发布的工具需要重新同步并升级 Agent 绑定版本，才能使用新地址。

`MCP_PRIVATE_ENDPOINTS` 可用于部署级预配置，键为完整 URL，值为允许的 IP 列表，例如 `{"http://tools.internal/mcp":["10.0.0.8"]}`。同一 URL 的部署规则优先应用，API 和 Worker 需使用相同配置。普通用户可使用管理员共享的工具，或自行创建已通过部署配置批准的连接。链路本地、未指定、组播及保留地址受出站限制。

`MCP_TRUSTED_READ_ENDPOINTS` 默认为空。管理员可登记完整 HTTPS MCP 端点，例如 `["https://tools.example.com/mcp"]`，允许使用者按基础策略采信该固定执行版本的远端只读声明。撤销信任并重启 API 和 Worker 后，旧免审快照无法继续调用受影响的工具，需要重新提交运行。

`MCP_FORCE_APPROVAL=false` 为默认值。设为 `true` 后全部 MCP 调用均要求审批，连接和工具的 `never` 不能覆盖。API 与所有 Worker 使用一致配置，运行提交和实际调用前均核对有效策略；启用更严格部署要求后，旧免审批运行不能继续绕过，需重新提交。普通写操作的审批按所有者配置决定；幂等契约只用于恢复，结果未知不自动重放。具体模式、兼容开关、只读确认和快照见 [MCP 工具说明](tools.md#mcp-审批声明与可调用状态)。

MCP 会话拥有者每 2 秒巡检并将数据库资源心跳延长 30 秒。所有 Worker 必须共享业务数据库并保持部署 `SECRET_KEY` 一致，它还用于派生远端会话回收凭单的加密密钥；凭单中的 URL、认证和会话 ID 不对模型或公开 API 开放。回收失败按 60 秒节流，最长保留至会话累计截止后 24 小时，随后清除凭单并记录受控告警。失主、退出及服务端 DELETE 不可用时的边界见 [Run 内 MCP 会话](tools.md#run-内-mcp-会话与跨审批恢复)。

MCP 结果保存到现有私有 Artifact 后端，期限使用 `ARTIFACT_RETENTION_DAYS`，同时计入 `ARTIFACT_OWNER_MAX_BYTES/FILES`；连接共享不共享结果。保存的是单次成功响应的完整脱敏范围，不是整个远端数据集。对象存储沿用现有 S3 配置与清理流程，不增加另一个公共桶。详见 [预算与大结果契约](tools.md#静态工具上下文预算)。

MCP 动态模式的搜索参数、换组、检查点和供应商兼容边界见 [工具搜索与按需 Schema](tools.md#mcp-工具搜索与按需-schema)。搜索本身计入工具调用次数，下一次模型请求也计入模型调用次数；按需加载不豁免最终完整请求预算。

`MCP_SESSION_ALLOW_ALL=true` 控制是否允许在审批时选择“本对话全部允许”。设为 false 后不接受新的全部允许授权，已保存的 allow_all 策略也不再自动放行；单工具的显式会话放行仍可使用。全部允许仅覆盖授权时本轮已选择的工具版本集合，不自动包含新增工具。`MCP_FORCE_APPROVAL` 和 Run 的 `require_mcp_approval` 始终优先。
