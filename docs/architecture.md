# 架构与核心业务

了解主要模块、对象关系和数据边界。

[文档总览](README.md) · [项目首页](../README.md)

## 核心业务概览

管理员配置模型供应商和用户。登录用户可在 Agent Studio 配置自己的 Agent，也可通过 Playground 进入本人或获共享 Agent 的会话。工作区对话提供自动匹配、指定 Agent 和多方协作。需要重复执行固定分工时，用户可在 Workflow 目录手动编辑和发布串行步骤。

Agent 会话通过 AG-UI 提交。工作区的自动匹配、多方协作和指定成员都通过派发接口创建轮次和成员 Run，Workflow 执行同样写入工作区轮次。独立 Worker 从数据库领取 Run，保存检查点、最终消息和可回放的公开事件。刷新或断线后，工作台通过快照和协议线游标恢复观察；PostgreSQL 部署在事件提交后主动唤醒观察连接。

| 业务环节 | 当前能力 |
| --- | --- |
| 身份与模型 | 用户、会话和资源授权；供应商名称唯一、凭据加密及冲突回滚，主密钥可轮换并保留旧密钥解密；模型接入、能力探测、用量及估算成本记录。用户可签发和吊销个人 API Key，用于创建会话、提交 AG-UI、读取 Run 和 SSE，账号管理与人工审批仍使用登录令牌。按目录 ID 配置备用模型后，主模型在首份数据前的可重试故障用尽时，同一预算内改用备用模型。嵌入协议覆盖 Ollama、OpenAI 兼容、Azure OpenAI、Gemini 和 Bedrock Titan。 |
| 账号安全与审计 | API 与浏览器访问令牌均为 15 分钟，刷新后续期。登录按「登录标识 + 来源 IP」和来源 IP 限流，未知账号与错误密码走相同的密码校验；刷新令牌每次轮换，失效凭证重用时撤销整个会话；同一浏览器的多个标签页同步登录与退出。审计事件记录操作人、资源类型与 ID、请求 ID 和来源 IP，管理员可筛选并按游标翻页。 |
| Agent 与对话 | Agent 配置历史可按期望版本回滚，恢复时生成新版本并重新核对 Skill、工具、MCP 和知识库授权；指令版本可用私有评测数据集按完整答案和 JSON 键比较通过率、耗时与 Token。模型思考偏好、知识回答模式（智能融合/仅知识库）、可空输出额度和运行快照；可选「负责台账」用于财务对账的原值归属；多会话隔离、多轮检查点续聊、会话内模型切换、指定用户共享与撤权；长会话摘要、窗口预算和原文分页回读。每轮可临时选择 Skill 与 MCP 连接（共享 Agent 限已绑定范围）。提交前估算系统提示、工具、输入、附件和输出预留，超出窗口返回 413，长附件改由模型分页读取。普通会话可在模型请求或工具派发前安全暂停并补充指示，模型也可通过 `ask_user` 提问后从原检查点继续；含内联文本附件的终态轮次可重读附件建立分支。 |
| 工作区协作 | 同一线程可以切换对话模式，三种模式统一经派发接口提交。派发前复核可用成员。消息开头的 `@名称：`、成员全名或别名加冒号/逗号按名称和别名精确匹配，唯一命中时不调用路由模型；超过 24 位候选时先按名称、别名、描述和授权能力摘要做关键词召回，配置嵌入模型后叠加向量排序，无命中时分批回退的次数有上限。每次派发记录路由原因，快照与状态流按轮次返回，页面显示为标签。按轮持久化分工、成员 Run、调用次数和来源；配置了整轮、用户日/月或组织日 Token 额度时，模型调用同时预留各项额度，任一不足即整体回滚，未配置额度时不写预留明细。轮次按发生顺序连续编号。后续成员通过统一封装获得有总量上限的前序交付，可按来源分页读取原文。汇总摘录携带来源 Run 与原答中的字符区间，可定位并高亮原文，来源撤权后隐去区间。交付契约分为通用与财务对账，对账契约下服务端归一期间、币种和数量单位后做多方复算。主对话通过一条 SSE 状态流接收快照与成员过程；删除后的派发与额度记录按保留期清理。 |
| Workflow | 草稿版本用于并发比较。发布版固定交付契约、步骤顺序、Agent ID 与指令。执行创建工作区线程与顺序依赖，沿用 Run 的预算、授权、审批和交付机制；步骤调用上界超过整轮额度时编辑页给出提示。 |
| Skill | 以 Anthropic Agent Skills 为规范格式的文件包工作区，支持草稿/校验/发布、参考资料、完整 ZIP、多个模板独立契约、受管脚本沙箱及 Agent/Run 版本固定；Worker 按包哈希校验并复用本地只读副本，同一包版本的后续调用不再从资源存储读取。`allowed-tools` 与 Agent 已授权工具取交集，未登记的 `scripts/` 作为标准脚本首次执行前审批。Agent 关联数量不设上限，系统提示中的目录按 Token 预算展示；未绑定的可见 Skill 可由模型按需搜索并只读加载正文。报告 Skill ID、模板名称和字段错误支持在原运行预算内修正，候选仅来自本轮有权限的固定绑定。 |
| Tool | 私有或公开的 Python/Bash 脚本及 MCP 工具。脚本试运行由 API 排队、Worker 执行并返回任务 ID；私有只读脚本、Skill 脚本及连接所有者明确声明的 MCP 只读工具可按版本声明结果缓存有效期，远端 `readOnlyHint` 不会单独开启缓存；超过保留期且解除引用的旧版本由 Worker 退役。MCP 支持 Streamable HTTP 和固定镜像中的受控 stdio，内网和回环 HTTP 端点需由管理员在连接页面登记（解析到的 IP 随连接版本保存），或在部署配置中预先登记 URL 与 IP，出站时解析结果出现未登记地址即拒绝。HTTP 连接可声明为无状态，会话丢失后自动重新握手；支持变更通知的服务端缓存工具目录。只读工具的远端错误和单次超时作为错误结果交回模型，结果未知的外部写仍结束本轮。多个 Tool 可复用同一连接，Run 调用时复核授权并记录脱敏状态。HTTPS 连接支持 OAuth 2.1 授权码 + PKCE 的按用户授权，以及工具执行中的表单询问；带静态凭据的连接须使用 HTTPS 或登记地址全部位于私有网段/回环的 HTTP 端点，OAuth 连接须使用 HTTPS，同步差异比较远端描述，审批卡片提示 `destructiveHint`。 |
| Tool 治理 | MCP 凭据轮换、清除与撤销；连接停用、撤权与共享范围在目录、固定快照和执行入口使用同一判断；执行中的租约监视与等待审批时的 MCP 会话保活共用同一套 Run 授权复核；传输及发现限额；跨进程调用与依赖准备名额；外部写幂等契约验收及结果不明禁止重放；临时目录独立到期回收，依赖环境按引用和保留期淘汰。 |
| 知识库 | 私有或指定只读共享；TXT/Markdown/DOCX 按文本结构处理，XLSX/CSV 保留完整记录和单元格来源，PDF 支持按页提取、本地 OCR、质量检查及原页核对；HTML 提取静态主文，JSON/YAML 保留配置路径与字段类型，PPTX 区分正文、表格及备注；可独立配置文本模型生成检索解释；后台索引、关键词/向量混合检索、发布代加工预览及固定引用，Agent 可按检索返回的片段补读同一文档版本的相邻段落，支持撤权、删除、取消与恢复。关键词通道设词项覆盖下限，手动检索可选模型重排。更新单个文档时，其他文档按处理指纹直接复用原片段与向量；旧索引代按保留规则回收，超长输入按字符边界拆分。PostgreSQL 可选 pgvector 原生列与 HNSW 索引；固定评测集在 CI 中回归检索质量。 |
| 个人记忆 | 手动录入与对话提炼，按账号或 Agent 范围使用，可关闭检索与注入；更正保留历史版本。提炼结果与已有记忆冲突时显示「待确认」，由用户采用或保留原版；每条记忆可设置最多 8 个别名，账号全部有效记忆可导出为 JSON。 |
| Run 执行 | 数据库队列（PostgreSQL 用 `SKIP LOCKED` 批量领取）、幂等提交、租约与心跳、取消/超时/失败终态；新 Run 默认带累计执行时限和模型/工具调用次数上限，排队与审批等待不计时；审批默认 24 小时到期；单次模型/工具时限及图步数预算。模型响应前连接失败按各 SDK 的状态码分类重试，上下文与输出截断分类、工具并发排队和参数同轮纠正；Worker 收到终止信号后在宽限期内完成在途任务；worker 故障后按条件恢复已完成的无工具运行。 |
| 外部资料封装 | 路由分工、补证字段、前序交接、附件正文、知识检索、个人记忆和外部工具结果在送入模型前统一加来源标签和独立边界，用户原文单独发送；补证请求使用指标、期间、口径和缺失项等结构化字段。系统提示固定部分在前，便于供应商缓存命中。 |
| 文件与产物 | 私有上传和授权下载；TXT、PDF、DOCX、XLSX、PPTX 等附件上下文及图片输入；模型生成常见格式文件、会话内按需读取旧产物并记录来源关系；开发环境管理员可按 Agent/会话盘点本人文件，并按名称批量清理本地正文。 |
| 观测与统计 | 概览提供本人 Agent、共享 Agent 和选定会话统计。执行历史提供会话 Run 和管理员平台视图。Execution Trace 关联状态、事件时间线、调用、审批、输入输出、文件及工作区成员；逐次模型记录可检查已报告用量、缓存命中 Token、首数据和脱敏失败分类，可选按 OTLP/HTTP 导出不含私有正文的模型调用 Span。请求 ID 写入 Run 并贯穿 API 与 Worker 日志，日志可切换为 JSON 行格式。 |
| 实时与恢复 | 持久化事件、SSE、快照和游标补发；模型增量按时间窗或字节数合批写入，事件序号与事件同事务分配；PostgreSQL 提交后通知唤醒观察端，其他数据库定期补查；非终态连接以心跳保持至 3600 秒。失败、超时或取消后保留已公开的未完成正文；审计可证明安全的只读调用（含完整结束的知识检索）及无产物失败报告支持继续对话；助手消息关联产物，上传附件保留在用户消息中。 |
| 部署与运维 | Nginx 为页面、静态资源和 API 统一发送安全响应头和仅报告模式的 CSP，自带 HTTPS 时发送 HSTS；应用默认关闭调试、接口文档和跨域来源，生产启动校验关闭状态并拒绝仓库内置的开发密钥。启用沙箱时 Docker socket 只挂载到 Worker。`yp backup` / `yp restore --verify` 在同一停写窗口备份并隔离校验数据库、Redis、配置、文件和证书；`yp rotate-credentials` 轮换凭据主密钥。 |

核心业务闭环：用户通过 `POST /api/v1/agents/{agent_id}/ag-ui` 携带 `forwardedProps.expected_session_version` 仅提交新用户消息；省略版本或传 `null` 时须提交完整公开历史及新用户消息。业务事务保存输入、排队状态和首个事件，Worker 领取后按模型配置执行并持续写入事件。完成时最终消息、运行内生成文件与交付屏障同事务提交，协议投影再输出成功终态；工作台通过标准 POST 流展示过程，并从 `/ag-ui/threads/{session_id}` 同步公开历史及交付信息。失败历史保留最后模型片段为未完成正文；下一轮在安全条件满足时从已确认检查点或干净起点继续。上传文件正文留在私有存储，访问时重新校验所有权和有效期；Skill 文本包另存于业务数据库。

当前使用说明见[文档总览](README.md)，运行时适配边界见[DeepAgents 兼容说明](deepagents-compatibility.md)。

## 模块与数据边界

| 模块 | 职责 |
| --- | --- |
| `web/src/layout`、`web/src/agents`、`web/src/workflows`、`web/src/runs` | React 工作台的导航、Agent Studio、Workflow、执行历史与追踪。浏览器使用同源认证，访问令牌保存在内存中。设计与编码约定见 [前端设计规范](../FRONTEND_GUIDELINES.md)。 |
| `app/api/v1`、`app/schemas` | HTTP 路由、认证与授权、请求校验、公开响应和 SSE 协议。路由只做参数转换、依赖注入和响应，业务事务在 `app/services`。 |
| `app/api/v1/ag_ui.py`、`app/services/ag_ui/ag_ui_submission.py` | 对话提交、审批恢复、能力查询与会话公开历史；路由只负责协议转换和开启 SSE，提交与恢复事务在服务层。 |
| `app/api/v1/agents.py`、`app/services/agents/agent_catalog.py` | Agent 的创建、列表、共享与撤销、更新、历史版本查看与恢复、删除，以及固定工具版本的升级预览与确认。 |
| `app/api/v1/agent_sessions.py`、`app/services/sessions/agent_sessions.py`、`session_runs.py` | 会话创建/编辑/删除、分支、模型切换、附件检查、Run 列表、统计与会话审批策略；`session_runs` 在单一事务中校验会话提交并固定运行资源，供 AG-UI 和工作区共用。 |
| `app/api/v1/workspace_chat.py`、`app/api/v1/workflows.py` | 工作区线程、派发、轮次状态流和历史查询，以及 Workflow 草稿、发布和执行。 |
| `app/services/workspace/workspace_threads.py`、`workspace_dispatch.py`、`workspace_routing.py`、`workspace_recall.py`、`workspace_continuation.py` | 主对话生命周期与授权、轮次编号、路由理由与摘录区间投影；意图识别、名称精确匹配与派发事务；语义路由与有上限的分批回退；在授权目录内做关键词与可选向量召回；按原轮次续跑。 |
| `app/services/workspace/workspace_coordination.py`、`workspace_budget.py`、`workspace_handoff.py`、`workspace_run_policy.py` | 成员汇总、补证与对账复算；整轮、用户日/月和组织日额度的预留与结算（普通 Run 共用同一账本，未配置任何额度时跳过）；前序交付读取与交接预算；以 Run 生命周期扩展管理整轮预算、并行槽和后继步骤。 |
| `app/services/workspace/workspace_process_stream.py`、`workspace_retention.py` | 在同一条工作区连接上分页回放所选轮次的公开事件；按保留期清理已删除主对话的派发与额度记录。 |
| `app/api/v1/runs.py`、`app/services/runs/platform_runs.py`、`run_model_calls.py`、`run_access.py` | Run 状态、消息、审批读取、调用与模型尝试、取消、协议快照和观察流；`run_access` 统一所有者与来源授权检查。管理员平台列表使用受限投影，Run 详情单独校验访问权。 |
| `app/services/models/model_adapter.py`、`model_connection_retry.py`、`otel_model_calls.py` | 将已启用的供应商与模型配置转换为 LangChain 聊天模型；按 SDK 状态码分类重试，并在首份数据前切换备用模型；可选导出模型调用 Span。 |
| `app/api/v1/personal_api_keys.py`、`app/core/security.py` | 个人 API Key 的签发、列表与吊销；访问令牌、浏览器会话与 API Key 的鉴权，以及 API Key 可访问的执行接口范围。 |
| `app/services/agents/agent_revisions.py`、`prompt_history.py` | Agent 配置历史与按期望版本恢复；系统指令版本、对照评测与私有评测数据集。 |
| `app/services/runs/run_pause.py`、`app/services/sessions/session_preflight.py`、`session_branches.py` | 安全节点的人工暂停、补充指示和 `ask_user` 答复；提交前上下文预检；会话分支与附件重读分支。 |
| `app/services/runs/run_manager.py`、`run_policies.py` | Run 状态、幂等键、租约、消息和事件的业务事务；`run_policies` 定义状态转换的扩展点，工作区等业务以注册策略接入，运行时不直接依赖工作区模块。 |
| `app/services/runs/run_event_cursor.py`、`app/db/run_event_notifications.py` | 在事件所属事务内分配连续序号；PostgreSQL 下用数据库通知唤醒同进程内的 Run 与工作区观察连接。 |
| `app/services/agents/agent_access.py` | Agent 所有者与指定用户授权检查，供会话、Run、SSE 和 worker 复用。 |
| `app/cli/run_worker.py`、`app/services/runs/run_dispatcher.py`、`run_executor.py` | 独立 Worker 进程通过 `RunQueue` 领取任务并支持优雅退出。Run 执行器按准备上下文、核对检查点、执行循环、收尾分段驱动 DeepAgents，异常经统一映射进入终态。Worker 也负责知识索引、工具环境准备、脚本试运行、索引代回收和旧版本退役等后台任务；这些任务所需的时限、存储、并发和容器配置在 Worker 启动时组装一次后传入。 |
| `app/services/runs/runtime_adapter.py`、`prompt_assembly.py` | 配置 DeepAgents 工具、检查点线程和长会话摘要（摘要调用计入 Run 预算）；把送给模型的外部资料编码为带来源的独立资料块。 |
| `app/services/runs/runtime_checkpoint.py` | 打开独立的 LangGraph SQLite 或 PostgreSQL Checkpointer。 |
| `app/services/artifacts/artifact_store.py`、`message_attachments.py`、`attachment_text.py` | 私有文件存储、消息附件引用、常见文件文本提取和清理。 |
| `app/services/artifacts/artifact_renderers.py`、`app/services/tools/worker_tools.py`、`fixed_tools.py` | 生成常见格式文件，按会话授权列出或读取旧产物；`WorkerToolResolver` 按工具规格装配本轮已授权的工具，提供审批暂停与监视入口，并在执行和结果交付前核对固定版本与运行上下文。 |
| `app/services/runs/run_access_monitor.py` | Run 授权复核：执行中的租约监视和等待审批时的 MCP 会话保活共用同一实现，核对用户、Agent、模型和固定工具。 |
| `app/services/tools/user_tools.py`、`tool_environments.py`、`tool_resources.py` | Tool 定义、授权、版本快照、自然名称映射；依赖准备任务、锁和缓存校验；临时资源与依赖环境的到期回收。 |
| `app/services/tools/script_sandbox.py`、`app/services/mcp/mcp_tools.py`、`mcp_stdio.py` | 在 Docker 中执行脚本，按包哈希校验、落盘并挂载 Skill 包的本地只读副本；通过标准 HTTP 或容器 stdio 发现和调用 MCP 工具，统一处理协议与结果限额。 |
| `app/services/mcp/mcp_connections.py`、`mcp_policy.py`、`app/services/sessions/session_approval.py` | 管理 MCP 连接、固定执行配置、凭据与撤权；计算分层审批及会话放行，Tool 与 Run 继续固定版本。 |
| `app/services/mcp/mcp_oauth.py`、`mcp_elicitation.py` | MCP OAuth 授权发现、PKCE 授权码流程与按「用户 × 连接 × 版本」加密保存的令牌；工具执行中的表单询问与一次性答复投递。 |
| `app/services/mcp/mcp_tool_provider.py`、`mcp_sessions.py`、`mcp_sdk.py` | 向执行器提供已授权的 MCP 工具与会话生命周期；管理 Run 内协议会话、无状态重建和工具目录缓存；隔离 SDK 的请求编号、取消通知与传输异常，并以锁定 SDK 版本的契约测试守护这些依赖。 |
| `app/services/mcp/mcp_tool_search.py`、`mcp_results.py` | 在固定授权集合内搜索并加载 Schema；大结果私有快照与分段读取。 |
| `app/services/mcp/outbound_http.py` | 校验 HTTP 出站端点，在线程中解析 DNS 并返回固定的连接地址，供 MCP 连接管理与执行共用。 |
| `app/api/v1/skill_packages.py`、`app/services/skills/skill_workspace.py` | Skill 包的创建、导入与替换，草稿编辑、文件上传与检查，包文件读取与预览，脚本试运行的准备与排队。 |
| `app/services/skills/skill_packages.py`、`skill_access.py`、`skill_publish.py` | Skill 文件包草稿、校验与资源；所有权、当前版本与字段投影；模板和文件资源的原子发布。 |
| `app/services/skills/skill_package_runtime.py`、`skill_discovery.py` | 本轮 Skill 的工具声明交集、标准脚本审批与复用；按需搜索和只读加载未绑定的 Skill。 |
| `app/services/tools/script_test_jobs.py`、`script_result_cache.py`、`tool_retirement.py` | Tool 与 Skill 脚本的异步试运行任务；独立脚本、Skill 脚本与 MCP 只读工具按版本声明的加密结果缓存；旧脚本版本退役与依赖回收。 |
| `app/api/v1/knowledge.py`、`app/services/knowledge/knowledge_management.py` | 知识库与共享、文档上传/预览/删除、重建索引、任务查询与重试、手动检索、引用、嵌入模型验证和 Run 检索记录的业务事务。 |
| `app/services/knowledge/knowledge.py`、`knowledge_jobs.py`、`knowledge_tool.py` | 知识库授权、完整索引代、检索审计，以及可恢复的后台解析和原子发布；Agent 的 `search_knowledge_base` 检索与 `read_knowledge_context` 前后文补读。 |
| `app/services/knowledge/knowledge_parser.py`、`knowledge_backend.py`、`app/services/models/embedding_adapter.py`、`app/services/knowledge/knowledge_rerank.py` | 文档结构与偏移、原生全文/向量后端（含可选 pgvector HNSW）、独立嵌入协议和维度验证、按请求的模型重排。 |
| `app/services/memory/personal_memory.py`、`memory_extraction.py`、`memory_retrieval.py` | 个人记忆的版本、别名、冲突建议与导出；从对话提炼记忆；按范围、词项、别名与语义检索并注入。 |
| `app/core/logging.py` | API 与 Worker 的应用日志格式（文本或 JSON 行）及请求 ID 关联字段。 |
| `app/core/enums/` | 按领域维护跨模块业务枚举，统一通过 `app.core.enums` 导入。 |
| `ypoint_cli` | `yp` 命令实现；开发启动、部署初始化、Compose 转发、部署检查、备份恢复和凭据主密钥轮换。入口与参数见[统一 CLI](cli.md)。 |
| `app/models`、`app/db`、`migrations/versions` | 业务表、数据库连接及 Alembic 迁移。 |
| `.importlinter`、`scripts/check_app_imports.py`、`.github/workflows` | 约束 `app.api` → `app.services` → `app.models` / `app.core` 的依赖方向，禁止跨模块导入私有名称、要求应用内延迟导入注明原因；在 Pull Request 中运行这两项分层检查和知识检索评测。 |

业务库保存用户、Agent、会话、Run、可见消息、事件和文件元数据。Checkpointer 按 `thread_id` 保存 LangGraph 状态，可能包含历史消息和工具结果；它与业务库不是同一个事务；可见消息只能重建受限的文字上下文，不能还原完整执行状态。文件正文在私有本地目录或 S3，不放入消息表或 SSE。进程心跳与 Run 租约心跳分别记录；反向代理和进程管理器应分别监测 API 与 worker。

### 核心业务关系

| 对象 | 关系与用途 |
| --- | --- |
| Agent、共享、会话 | Agent 归创建者所有；`yp_agent_share` 只授权指定用户使用配置。被授权用户创建并拥有自己的会话、Run 和文件，不继承 Agent 所有者的会话或文件。新会话继承 Agent 默认模型，之后独立保存当前模型；显式切换时更换 `thread_id` 并携带已完成文字历史。当前线程尚未完成过回答且其中历史 Run 均已终结、未调用工具时，下一轮也可更换线程恢复；旧 Run 与检查点保留。 |
| Run、消息 | Agent 会话每次发送创建一个 Run 和一条用户消息。Run 保存提交时的配置快照、状态和预算，完成后追加助手消息。AG-UI 标准公开历史按协议消息 ID 提供正文，`messageDetails` 提供文件、模型和运行元数据。 |
| 工作区线程、轮次、成员 Run | 一轮可以包含一个普通模型 Run、一个指定 Agent Run 或多个成员 Run。派发保存原始需求和路由信息，Worker 依据顺序依赖或并发配额领取任务。历史读取和结果交接按当前权限复核来源。 |
| Workflow、发布快照、运行实例 | Workflow 保存当前草稿和最新发布配置。执行时把所选发布快照写入新工作区轮次，每一步用当时可用的 Agent 配置创建独立 Run。草稿与当前运行分别保存。详见 [Workflow](workflows.md)。 |
| 事件、检查点 | Run 事件按 Run 内序号记录排队、运行、文本增量、工具和终态，供快照与 SSE 恢复；Checkpointer 保存模型内部状态。事件流不替代最终消息。 |
| 上传附件 | 上传文件先写入 `yp_artifact` 和私有存储；提交 Run 时，用户消息通过 `yp_agent_message_attachment` 保存有序引用及是否进入模型上下文。前端从用户消息的 `attachments` 展示原文件。 |
| 生成产物 | 模型调用工具后，文件以 `pending` 暂存并关联 Run；Run 完成时发布为 `ready`，写入 `artifact_published`。前端从对应助手消息的 `artifacts` 展示预览或下载入口，文件内容通过独立授权下载接口获取。`context_artifact_ids` 列出本轮提供的上传参考文件，`read_source_artifact_ids` 列出生成前工具成功读取的旧产物。 |

页面恢复从 `/agents/{agent_id}/ag-ui/threads/{session_id}` 读取公开 `messages` 与 `messageDetails`，处理过程按 AG-UI 分页快照和 SSE 协议线游标追平；新提交直接消费 POST 流。文件引用的 `available` 只表示当前元数据状态，预览和下载仍逐次检查所有权及期限。

前端在用户消息的 `attachments` 展示上传文件，在助手消息的 `artifacts` 展示生成文件；两者的 `artifact_id` 都可用于授权下载。`included_in_context` 表示该上传文件是否在本轮交给模型。`context_artifact_ids` 是本轮提供的上传文件 ID；`read_source_artifact_ids` 是生成前由 `read_session_file` 成功读取的本会话文件 ID，按首次读取顺序保存到 `yp_artifact_source`，源文件删除或过期后仍保留历史关系。产物详情与列表也返回这两个数组。读取记录不证明模型实际采用了哪些文件、段落或数据，也不等同于已有单值 `source_artifact_id` 的显式来源声明；逐项来源核对仍需要更细的引用证据。
