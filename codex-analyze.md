# Y-Point 功能盘点与业界对标

> 本文保留 2026-12-03 的盘点基线及后续验收记录。当前功能与操作入口见 [README](README.md) 和 [文档总览](docs/README.md)。

**整体对齐度为中。** 以一个受信任团队自行部署、多人各自使用的助手工作台为准，配置模型、共享 Agent、检索私有资料、审批工具、生成文件和断线恢复都已接通。把这些能力用于部门对账时，同一请求可以触发多个子 Run，但路由和汇总没有共用整轮预算，汇总文本也只需含一个有效来源编号即可通过。面向更多成员开放自定义 MCP 时，远端自报“只读”还会影响本地审批。这三件事直接影响费用、业务结论和授权边界。[ag_ui.py · submit_agent_input](app/api/v1/ag_ui.py#L135)、[workspace_coordination.py · summarize_workspace](app/services/workspace/workspace_coordination.py#L269)、[workspace_routing.py · plan_workspace_tasks](app/services/workspace/workspace_routing.py#L144)、[mcp_policy.py · approval_policy](app/services/mcp/mcp_policy.py#L33)

核查日期为 **2026-12-03**，代码基线为 `main@b7b64dd8f757`。直接依据包括 README 及其链接的部署、开发、认证、运行、AG-UI、文件、Skill、Tool、知识与测试文档，经文档总览还能读到个人记忆及各模块契约。两份 TODO 是当前机器上的本地资料，Git 跟踪两份迭代计划。历史测试数字注明出处，后文另列本次运行结果。[README.md](README.md)、[docs/README.md](docs/README.md)、y-point-web-todo.md（本地 `y-point-web-todo.md`，已删除）、y-point-server-todo.md（本地 `y-point-server-todo.md`，已删除）、y-point-agent-platform-iteration-plan.md（已删除，有效内容并入 [优化清单](claude-optimization-plan.md)）、[y-point-workspace-chat-plan.md](y-point-workspace-chat-plan.md)

## 改进实施记录

以下记录 2026-12-03 工作区改动及隔离验收。原功能表与对齐度统计对应 `main@b7b64dd8f757`。

| 优先级 | 改进项 | 实施与验收 | 代码及运行依据 |
| --- | --- | --- | --- |
| 高 | 共享 MCP 审批 | 已实现。默认要求审批未获部署信任的共享只读工具。管理员只可登记完整 HTTPS 端点，执行前复核固定版本的来源和当前信任。决策表覆盖受信、未受信和撤信。 | [approval_policy](app/services/mcp/mcp_policy.py#L33)、[策略回归](tests/test_mcp_policy.py#L78) |
| 高 | MCP 出站 | 已实现。默认允许公网，内网和回环要求 URL 和解析 IP 同时匹配部署配置。发现、执行和回收复用固定 IP 的传输。受控回环验证先拒绝，再登记并执行；生产网段和获批集成需现场验证。 | [validate_mcp_url](app/services/tools/user_tools.py#L64)、[固定地址传输](app/services/mcp/mcp_tools.py#L112)、[MCP 回归](tests/test_user_tools.py) |
| 高 | 工作区整轮预算 | 已实现。默认 48 次，路由、成员、补证、重试及汇总在调用供应商前共同预留。可选 Token 和成本上限按窗口和目录价格估计。SQLite 回归覆盖预算耗尽后保留已完成子任务。PostgreSQL 16 验证 `083 → 082 → 083`，8 个并发只成功预留 2 次，共 2,400 Token、0.0048 USD。 | [额度预留](app/services/workspace/workspace_budget.py#L47)、[迁移 083](migrations/versions/083_workspace_turn_budget.py)、[并发回归](tests/test_workspace_chat.py#L23) |
| 高 | 工作区汇总与对账 | 已实现来源摘录校验及同期间、同单位、同口径的两份数值复算。原始值关联对应成员 Run，缺项显示待核实。受控用例验证拒绝带有效编号的虚构金额。业务准确率及额外成本和耗时信息不足，需补充有标准答案的脱敏月报及三种执行方式的测量。 | [复算与汇总](app/services/workspace/workspace_coordination.py#L273)、[对账回归](tests/test_workspace_chat.py#L118)、[业务验收要求](y-point-workspace-chat-plan.md#L155) |
| 高 | 仅知识库回答 | 已实现。本轮检索的连续原文通过权限复核后才发布，来源由服务端生成，缺证给固定回应。受控运行覆盖无检索、无命中、纯问候、两份冲突资料以及检索后撤权取消。真实模型的检索覆盖和摘录选择质量信息不足，需补充制度题和供应商对照结果。 | [答复核验](app/services/knowledge/knowledge_policy.py#L24)、[运行出口](app/services/runs/run_executor.py#L1508)、[知识策略回归](tests/test_knowledge_answer_policy.py) |
| 中 | Web 会话、用户管理 | 已实现 HttpOnly Cookie、同源校验、15 分钟内存令牌及并发恢复。普通 API 保留 Bearer 契约。浏览器验收覆盖双标签退出、管理员创建/停用/重置及审计、普通用户拒绝访问和移动布局。API 回归覆盖已签发 SSE 票据撤销。 | [浏览器认证](app/api/v1/auth.py#L41)、[用户管理页](web/src/Users.tsx)、[个人改密页](web/src/AccountSettings.tsx)、[认证回归](tests/test_auth.py#L399) |
| 中 | 对话请求日志 | 已实现。AG-UI 提交与工作区对话请求仅保留访问元数据，正文交给业务处理。回归覆盖调试开关两种状态。隔离 HTTPS 部署验证代理与应用日志记录同一请求 ID，均未记录探针正文。 | [请求中间件](app/core/middleware.py#L268)、[日志回归](tests/test_m0.py#L75)、[代理日志格式](deploy/nginx/nginx.conf.template#L16) |
| 低 | 部署文档与自动化导航 | 已修正沙箱镜像清理默认值及严格模式，补齐同一恢复点的验证要求，并将自动化链接指向现有 IT-07 范围和验收。 | [部署参数](docs/deployment-guide.md#部署命令参数)、[恢复验收](docs/deployment.md#L256)、[IT-07](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 WF-04） |
| 高 | 生产恢复与模型、对象存储验收 | 待现场验证。信息不足，需补充目标模型及对象桶、同一恢复点和隔离恢复环境。按部署文档复核下载、待审批续跑、撤权拒绝，并记录恢复时长和数据丢失窗口。 | [恢复验收](docs/deployment.md#L256) |
| 高 | 独立脚本执行环境 | 受信任单机部署可接受。向不可信多租户开放前，按 IT-13 独立部署执行和回收接口并核验宿主隔离。 | [IT-13](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 PRD-03） |
| 中 | 工作区增量读取与质量评测 | 工作区并发推广前可补增量游标和分页。记忆、Prompt、路由、OCR 与检索负载信息不足，需脱敏样本、固定模型版本、数据量和并发目标。 | [工作区快照](app/api/v1/workspace_chat.py#L279)、[知识库评测目标](docs/m6-knowledge-contract.md#L29) |
| 低 | 平台扩展与容量优化 | SSO、委托 OAuth、Workflow、插件发布、数据库问数、ACP/A2A 和主动调度按业务触发。脚本缓存和追踪扩展待负载数据。 | [平台迭代边界](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 §0.3 D0） |

升级需在目标业务库应用 Alembic `083` 后启动 API 和 Worker。已有 Web 用户需重新登录。已有内网 MCP 要在 API 和 Worker 登记完整端点和 IP。工作区成本额度使用目录价格预留，实际用量与账单另行核对。[浏览器认证配置](docs/authentication-and-models.md)、[保留额度与 MCP 配置](docs/configuration.md#工作区整轮模型额度)

隔离 SQLite 全量回归为 1,205 通过、31 跳过、2 失败。初始迁移用例在基线也因 `yp_run_mcp_resource` 缺少表注释而失败。运行取消与超时用例遇到一次 SQLite 写锁，单独重跑通过。PostgreSQL 全库 `alembic check` 的差异与基线一致。随后增加的知识授权、日志及 SQLite 成本边界用例已定向验证。Web 类型检查、构建、管理员和成员页面、Agent 页面、文件下载和预览及 PDF 引用浏览器验证通过。[初始迁移用例](tests/test_m0.py#L42)、[取消与超时用例](tests/test_run_executor.py#L1436)、[SQLite 额度边界](tests/test_workspace_chat.py#L85)

### 本地开发环境真实模型验收

2026-12-03 在 `127.0.0.1:5173` 的常用开发实例及 SQLite `083` 上运行。使用临时验收账号与虚构资料。Agent 与并行汇总用 `deepseek-flash`（目录 ID 6），语义路由使用现有全局默认 `Qwen3_5`，混合检索用 `embeddinggemma:latest`（768 维）。通过正式 HTTP 和 Worker 运行，并用 Chrome 核对知识引用和并行汇总。耗时用客户端墙钟计量，期间开发库出现一次短暂 SQLite 写锁，连接自行恢复，以下单轮耗时不作为性能基线。模型目录缺价格，费用留待配置或账单核对。

| 验收项 | 实测结果 | 依据及下一步 |
| --- | --- | --- |
| 仅知识库回答 | **3/5 通过。** 原句题返回行政版电子行程单原文，库内无答案题给出固定缺证提示，纯问候正常。改写和冲突题均命中两份文档，仍返回缺证提示。 | 改写 Run `56ae0666-04fe-446a-a286-824fbcd93f7f`，冲突 Run `05d03b70-f038-4c91-9ae2-95cab3ac2518`。需定位候选摘录在生成或校验哪一步丢失，并用同题复测。[答复核验](app/services/knowledge/knowledge_policy.py#L24) |
| 知识引用撤权、MCP 出站 | **本地用例通过。** 同一引用在共享前、共享后、撤权后的 HTTP 状态依次为 404、200、404。未登记 MCP 回环端点保存返回 400。 | 实测知识库 ID 6，MCP 拒绝请求 ID `TpdB2iJgza6zcCxdXEGRxT`。目标网络中获批连接的发现与执行仍待验证。[引用入口](app/api/v1/knowledge.py#L592)、[出站校验](app/services/tools/user_tools.py#L70) |
| 工作区对账 · 单 Agent | **部分通过。** 算出 11 月差额 180 元。答案同时把缺少销售台账的 10 月写成 −9,800 元差额，并据此给出两月合计差，未达到缺项应待核实的标准。2 次模型调用，供应商报告 6,300 Token，墙钟 16.2 秒。 | 主对话 `573ee124-79e0-4bed-ae73-fd03ec5aa1de`。保留为单 Agent 对照样本。 |
| 工作区对账 · 并行 | **部分通过。** 两份成员来源可回查，摘录中出现 180 元。财务成员把结构化行首改成「2026-11 已收收入（财务台账原值）」，复算器只识别以「对账项」开头的六列记录，导致服务端未产出 11 月差额。4 次整轮模型调用，成员合计报告 8,646 Token，墙钟 18.2 秒。 | 主对话 `90ab9509-4b96-43fa-98df-ed29083e4421`。需要稳定、可校验的结构化交付，回归含格式变化和跨月缺项两类样本。[复算规则](app/services/workspace/workspace_coordination.py#L273) |
| 工作区对账 · 补证 | **未通过。** 两次分派请求都返回 HTTP 503。重试返回「语义匹配暂未完成，请重试」，尚未派发成员任务。 | 重试请求 ID `L9GKfLgDEv7tbcMLkHLtu7`。需区分路由超时、返回格式校验及其他路由异常，并在同一台账上跑通实际补证和复核。[语义路由出口](app/services/workspace/workspace_routing.py#L299) |
| 记忆、Prompt 与路由 | **部分验证。** 手录记忆按标题命中，改写未注入，近主题反例未注入。Prompt 双版本对照在同一条题上按预期区分基线与候选版，报告 `d32ea138-25ce-40aa-9ac0-1cf78b091381`。实际协作路由遇到上列 503。 | 后续用固定的标注集记录标题、改写、误注入、首选和误派等指标。[评测要求](y-point-workspace-chat-plan.md#L151)、[Prompt 对照](app/services/agents/prompt_history.py#L31) |
| 检索与 OCR | **小样本通过，发现相关性缺口。** 两份 TXT 上，关键词与真实嵌入混合检索均召回三道有答案题的预期文档，另一个无答案题也返回了两份不含所问事实的资料。单页扫描 PDF 从上传到可检索约 2.04 秒，命中第 1 页「四十二件」。 | 补无答案过滤、真实扫描表格、数据量和目标并发，再测 Recall@K、误命中及延迟。[检索与 OCR 验收目标](docs/m6-knowledge-contract.md#L29) |

下方清单记录同日后续复测。上表保留首次验收结果，供对照。

### 后续开发与验收清单

| 优先级 | 待办 | 状态 | 完成条件 |
| --- | --- | --- | --- |
| 高 | 修复有命中却缺证的严格模式回答 | 已修复，本地真实模型 5/5 | 接受完整 JSON 围栏及原文空白折叠，服务端仍按本轮命中和当前授权查原文。原句、改写、双文档冲突、无答案、问候均通过。改写 Run `1f0191aa-726c-4b0a-9ab7-ff4c3a0e6e85`，冲突 Run `532f41f7-b228-476e-b4f5-c089882e2ce3`。[输出校验](app/services/knowledge/knowledge_policy.py)、[检索与撤权回归](tests/test_knowledge_answer_policy.py) |
| 高 | 稳定成员对账交付和语义路由 | 已实现，本地并行与补证样本通过 | 保留结构化原值、声明的台账名及来源 Run。同一成员复述不同台账时，只有可明确归属的原值参与复算，复核交付保留为证据。工作区选定模型用于语义路由，分工校验失败可在同轮预算内纠正一次。并行 `53e027a4-1216-4c15-85be-6ca43b954dcc` 和补证 `0a7341f2-5e34-4191-9890-2ba24249cf55` 都复算 11 月差额 180 元并将 10 月列为待核实。并行 20.5 秒、3 次调用。补证与复核均完成，整轮 49.9 秒、10 次调用。脱敏业务台账与供应商账单还需补充。[复算](app/services/workspace/workspace_coordination.py)、[路由](app/services/workspace/workspace_routing.py) |
| 高 | 预算耗尽后的 Worker 重启 | 已通过隔离本地验收 | 持久化预算为 2，两次独立启动实际 Worker 入口，第一次接手并汇总，第二次重新加载同一数据库。已完成结果和缺项保持一致，预算始终为 2/2。[进程重启回归](tests/test_workspace_chat.py) |
| 高 | 生产恢复与目标 MCP 网络 | 待现场验收 | 信息不足，需补充目标对象桶、同一恢复点、隔离恢复环境和该网络中获批 MCP 端点。现场验证恢复后的下载、待审批续跑、撤权，以及 MCP 发现、实际调用和未登记拒绝。[恢复验收](docs/deployment.md#L256) |
| 高（按部署范围） | IT-13 独立脚本执行服务 | 待部署条件触发 | 面向不可信多租户或明确要求收回业务进程的 Docker 管理权限时，验证独立主机或引擎的执行、取消、回收、主机失联与租约恢复。[IT-13](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 PRD-03） |
| 中 | 工作区父轮次增量读取与分页 | 已实现，本地浏览器验收通过 | 首屏 20 轮，支持更早页和状态游标，撤权可使同版本游标失效。60 轮、3 个并发观察端、每端 5 次，完整快照、20 轮首屏、未变化游标的响应体中位数分别为 46,279、15,795、139 字节，墙钟 P95 分别为 15.5、24.9、20.4 毫秒。Chrome 验证翻页、断线重连和汇总来源跳转。该样本使用目录轮次，目标环境还需用实际 Run 的长会话测延迟。[分页契约](docs/ag-ui.md#工作区指定-agent-对话)、[轮次投影](app/api/v1/workspace_chat.py) |
| 中 | 代表性质量和容量评测 | 已扩展本地样本，待业务数据 | 真实模型跑完上述知识和财务样本。扫描表格 PDF 加一份 TXT，两文档建索引约 4.07 秒。三条有答案查询各跑三次，并发 3。关键词和真实嵌入混合检索均命中 6/9，无答案查询各三次均返回空，P95 分别为 46.5 和 70.2 毫秒。信息不足，需补充真实扫描表格与规模、标注的记忆/路由/Prompt 样本，固定模型版本和并发目标后复测。[检索与 OCR 验收目标](docs/m6-knowledge-contract.md#L29) |
| 低 | 平台扩展与脚本缓存、跨进程追踪 | 待业务需求或负载测量触发 | SSO、委托 OAuth、Workflow、插件发布、数据库问数、ACP/A2A、IT-07 主动调度按明确需求立项。缓存试点保留，扩大缓存和追踪需目标负载与监控数据。[平台迭代边界](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 §0.3 D0） |

## 项目定位与技术栈

| 维度 | 代码和文档能支持的判断 | 依据 |
| --- | --- | --- |
| 产品与用户 | 管理员维护账号和上游模型。Agent 所有者配置提示词、知识、Skill 和工具，并可向指定成员共享。业务使用者在自己的会话里查资料、做报表或接收文件。部门月报、财务对账是工作区协作的试点。目标用户画像是据这些角色推断的，实际客户行业、活跃人数与负载信息不足，需补充部署和使用数据。 | [架构 · 核心业务](docs/architecture.md#核心业务概览)、[users.py · create_user](app/api/v1/users.py#L51)、[agents.py · grant_agent_share](app/api/v1/agents.py#L255)、[工作区试点范围](y-point-workspace-chat-plan.md#L99) |
| 产品边界 | 工作区是登录用户的对话入口。Agent 共享授权、用户拥有的会话、每轮执行和文件各有归属。默认部署面向本机或单台受控服务器。组织租户、外部不可信脚本托管、通用工作流发布均超出首期定位。 | [workspace_chat.py · owned_thread](app/api/v1/workspace_chat.py#L90)、[agent_access.py · can_use_agent](app/services/agents/agent_access.py#L15)、[README 使用边界](README.md#使用边界)、[迭代设计边界](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 §0.3 D0） |
| 前端 | `web/src` 是 React 18、TypeScript、Vite、Ant Design、React Router 工作台，使用 AG-UI Core、SSE 解析器和 Markdown/GFM。桌面侧栏与移动抽屉共享路由。 | [web/package.json](web/package.json)、[App.tsx · Shell](web/src/App.tsx#L95)、[ag-ui.ts · observeProcess](web/src/ag-ui.ts#L84) |
| API 与执行 | Python 3.12+、FastAPI、Pydantic、异步 SQLAlchemy 和 Alembic。`app/api/v1` 注册业务入口，`app/services` 执行领域逻辑，独立 worker 驱动固定的 DeepAgents 0.7.29 和 LangGraph。AG-UI Python 1.0.0 与前端 Core 1.0.4 在依赖中分别锁定。 | [pyproject.toml](pyproject.toml)、[app/api/v1/__init__.py](app/api/v1/__init__.py)、[runtime_adapter.py · DeepAgentsRuntimeAdapter](app/services/runs/runtime_adapter.py#L224)、[run_worker.py · run_worker](app/cli/run_worker.py#L205)、[web/package.json](web/package.json) |
| 数据与部署 | 业务库保存 Run 队列、消息、事件、资源元数据。开发默认 SQLite，Compose 默认 PostgreSQL，业务库亦有 MySQL 方言。检查点单独使用 SQLite 或 PostgreSQL，正文使用私有本地目录或 S3。Nginx 提供 Web 和同源代理。Redis 提供连接池，并可用于指定脚本结果缓存。`ypoint_cli`、`deploy`、Compose、迁移和 `tests` 分别承担启动、部署和验证。 | [docker-compose.yml](docker-compose.yml)、[run_dispatcher.py · find_next_run](app/services/runs/run_dispatcher.py#L56)、[runtime_checkpoint.py · open_async_checkpointer](app/services/runs/runtime_checkpoint.py#L40)、[private_blob_store.py · store_blob](app/services/artifacts/private_blob_store.py#L66)、[script_result_cache.py · script_result_cache](app/services/tools/script_result_cache.py#L76)、[main.py · main](ypoint_cli/main.py#L35) |

## 对标对象与判断口径

| 对标对象 | 选择理由与可比较的范围 | 一手依据 |
| --- | --- | --- |
| Open WebUI | 与本项目最接近的自托管聊天产品。可比较成员与资源授权、模型预设、会话、知识来源、记忆、文件下载和单机部署。它的组权限及多副本支持提供扩展参照。 | [工作区][OW-work]、[用户与组授权][OW-groups]、[聊天][OW-chat]、[扩容][OW-scale] |
| Dify | 与平台管理面和 RAG 重合。可比较模型接入、知识库摄取与试检索、运行监控，以及进入应用编排阶段之后的触发和版本发布。下表注明的 Cloud 页面用于比较能力，自托管安装单独取证。 | [模型供应商][DF-model]、[检索设置][DF-rag]、[运行监控][DF-obs]、[Compose 部署][DF-deploy] |
| LangGraph / Deep Agents（LangChain 生态） | 项目实际使用的运行时。可比较线程检查点、可恢复中断、工具上下文、技能和多 Agent 路由。LangSmith 的离线评测仅作为同生态的评测方法。 | [持久化][LG-state]、[中断][LG-hitl]、[上下文管理][LG-context]、[多 Agent 路由][LG-router]、[离线评测][LG-eval] |

AG-UI、MCP、OWASP 与 Docker 官方资料只用于判读对应协议或安全约束。MCP 用有明确版本的 2025-11-25 规范，项目在连接时由 SDK 协商协议版本。下文的“符合业界”均限定到该行列出的能力。 [AG-UI 事件][AG]、[MCP 工具][MCP-tool]、[MCP 传输][MCP-trans]、[OWASP 会话管理][SEC-token]、[Docker Engine 安全][DOCKER]

**实现状态**按该行功能验明。正常入口能走到执行结果或持久状态，记“完整实现”。已有入口或主路径，但用户界面、支持范围或关键控制仍有缺口，记“部分实现”。禁用入口、示例、仅有方案和仅在对标中发现的空白，归入“占位/TODO”。其中没有本地立项证据的会注明“对标空白”。效果、容量或目标环境没有足够证据时，在对齐结论写“信息不足”，并列出所缺材料。代码完整度和效果可以有不同结论。

**整体评级**用三条业务链判断。若私有对话与交付、共享工具治理、业务多 Agent 协作都能执行，且关键权限、费用上界、证据质量和目标部署恢复均可核验，评高。主体链路已通、仍有影响交付的控制或验收缺口，评中。对话执行、私有授权、检索与文件交付的主要环节仍大面积停在样例或页面，评低。下列可选企业功能不参与降级，也不按功能行数求平均。

## 功能对比

### 身份、工作台与模型

| 模块 | 功能 | 实现状态 | 业界做法 | 对齐结论 | 依据 |
| --- | --- | --- | --- | --- | --- |
| 身份 | 管理员初始化、密码登录、限流、刷新、注销和会话撤销 | 完整实现 | 自托管团队提供本地身份、权限校验和会话失效。[Open WebUI 身份][OW-auth] | 符合业界 | 按账号和 IP 检查失败次数，刷新时原子替换摘要。Bearer 请求复核数据库中的账号、会话和版本。[create_admin.py · create_first_admin](app/cli/create_admin.py#L18)、[auth.py · refresh](app/api/v1/auth.py#L57)、[identity.py · check_login_limit](app/services/identity/identity.py#L54)、[security.py · _verified_admin](app/core/security.py#L125) |
| 身份 | 浏览器访问及刷新凭据保存 | 完整实现 | OWASP 建议将长期会话秘密隔离于同源脚本，可采用 HttpOnly Cookie 或后端会话代理。[会话管理][SEC-token] | 实现有偏差 | 两种令牌均写入 `sessionStorage`，访问令牌 7 天，刷新会话 30 天。若同源脚本失陷，两种凭据均可能外泄。注销和会话复核缩短实际可用窗口。[api.ts · saveTokens](web/src/api.ts#L143)、[security.py · 凭据期限](app/core/security.py#L24)、[auth.py · logout](app/api/v1/auth.py#L90) |
| 账号管理 | 创建、查询、停用、重置密码、查看审计和个人资料/改密 | 部分实现 | 管理员管理成员，用户通过设置管理个人账号。[Open WebUI 身份][OW-auth] | 缺失 | 管理员与本人 API 都存在。Web 的“用户”和“个人设置”仍禁用，路由里也没有审计页。日常开户、停用和改密需走接口。[users.py · update_user](app/api/v1/users.py#L102)、[users.py · list_audit_events](app/api/v1/users.py#L34)、[auth.py · change_password](app/api/v1/auth.py#L125)、[App.tsx · 禁用菜单](web/src/App.tsx#L54)、[App.tsx · Shell](web/src/App.tsx#L95) |
| 工作台 | 桌面/手机导航、登录恢复与管理页角色限制 | 完整实现 | 聊天和资源管理有独立入口，管理功能受身份限制。[Open WebUI 工作区][OW-work] | 符合业界 | 登录后恢复身份，桌面侧栏和手机抽屉共用导航。模型与监控路由检查角色，后台监控另行鉴权。[App.tsx · App](web/src/App.tsx#L171)、[App.tsx · Navigation](web/src/App.tsx#L78)、[runs.py · read_worker_status](app/api/v1/runs.py#L104) |
| 共享 | 个人资源所有权、指定用户共享与撤权 | 完整实现 | 可按用户或组授予资源访问权，历史对话和个人资料另行授权。[Open WebUI 授权][OW-groups] | 符合业界 | Agent 共享提供安全摘要。接收方拥有独立会话、Run 和文件，使用知识库及借用 MCP 凭据仍需相应授权。撤权会请求取消受影响运行。[agents.py · revoke_agent_share](app/api/v1/agents.py#L280)、[agent_sessions.py · _session](app/api/v1/agent_sessions.py#L79)、[knowledge.py · snapshot_run_knowledge](app/services/knowledge/knowledge.py#L225)、[mcp_access.py · can_borrow_credentials](app/services/mcp/mcp_access.py#L72) |
| 共享 | 组级授权、组织目录与统一登录 | 占位/TODO | 大团队可通过组和 OIDC/SSO 统一入离职授权。[组授权][OW-groups]、[SSO][OW-sso] | 缺失 | 对标空白，未见近期立项。当前共享写入目标用户 ID，管理角色为管理员/普通用户，身份入口使用本地密码。首期明确按账号授权，少量成员可接受。[agents.py · grant_agent_share](app/api/v1/agents.py#L255)、[security.py · require_admin](app/core/security.py#L178)、[auth.py · login](app/api/v1/auth.py#L38)、[首期归属设计](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 §0.3 D0） |
| 模型管理 | 供应商凭据、模型目录、发现/导入、默认模型、启停 | 完整实现 | 管理角色配置上游凭据、验证接入，普通成员选择可用模型。[Dify 模型供应商][DF-model] | 符合业界 | 凭据加密保存，用户获取受限模型列表。发现能力按供应商分支，Azure 部署名支持手填。[provider_credentials.py · encrypt_credentials](app/services/models/provider_credentials.py#L25)、[providers.py · discover_provider_models](app/api/v1/providers.py#L219)、[models.py · import_models](app/api/v1/models.py#L72)、[models.py · list_available_models](app/api/v1/models.py#L128)、[ModelCatalog.tsx · ModelCatalog](web/src/ModelCatalog.tsx#L282) |
| 模型管理 | 运行时适配、逐项能力探测和故障状态 | 完整实现 | 同一模型接口按供应商、模型分别确认流式、工具、结构化等能力。[LangChain 模型][LG-model] | 符合业界 | 有 OpenAI、兼容服务、Ollama、Anthropic、Azure OpenAI、Gemini、Bedrock 的构造分支。能力探测能分别处理文本、流式、工具、结构化、图像及受支持的公开推理摘要，Embedding 有独立入口。[model_adapter.py · build_chat_model](app/services/models/model_adapter.py#L55)、[capability_probe.py · probe_capability](app/services/models/capability_probe.py#L192)、[knowledge.py · test_embedding_model](app/api/v1/knowledge.py#L605)、[model_availability.py · record_model_availability](app/services/models/model_availability.py#L22) |
| 模型管理 | 七类供应商在目标环境能实际使用哪些能力 | 部分实现 | 用具体部署名、授权区域和目标模型执行任务，按返回值确认能力。[Dify 配置与验证][DF-model] | 信息不足 | 信息不足，需补充拟上线供应商、区域、模型 ID 和各能力的真实探测回执。仓库有 HTTP/Bedrock 适配测试，服务端里程碑仍将扩展供应商现场验收列为待办。[test_provider_backends.py · test_http_provider_backends](tests/test_provider_backends.py#L300)、[test_provider_backends.py · test_bedrock_provider_backend](tests/test_provider_backends.py#L306)、M2 验收边界（本地 `y-point-server-todo.md`，已删除） |

### Agent、会话与运行

| 模块 | 功能 | 实现状态 | 业界做法 | 对齐结论 | 依据 |
| --- | --- | --- | --- | --- | --- |
| Agent | 创建、编辑、目录、绑定资源、固定配置和显式升级 | 完整实现 | 将提示词、模型、知识、工具或技能绑定为可复用助手。[Open WebUI 工作区][OW-work] | 符合业界 | 配置有版本，运行时固定实际可用的资源，新发布的 Tool 可预览差异再更新关联。共享视图与所有者编辑入口分开。[Agents.tsx · AgentEditor](web/src/Agents.tsx#L117)、[agents.py · update_agent](app/api/v1/agents.py#L298)、[agents.py · confirm_tool_upgrades](app/api/v1/agents.py#L450)、[agent_sessions.py · create_session_run](app/api/v1/agent_sessions.py#L501) |
| Agent | 系统指令版本、差异、双版本样本评测及人工复核 | 部分实现 | 离线评测使用代表性数据集、参考答案或工具调用，并跨版本比较。[LangSmith 离线评测][LG-eval] | 实现有偏差 | 已保存原文、摘要和 Run 版本，管理页可复核。每次限制 1–2 条样本，自动检查是回答含指定文本。适合核对改词，大范围改动可能在小样本通过后影响其他任务。[prompt_history.py · ComparisonIn](app/api/v1/prompt_history.py#L39)、[prompt_history.py · compare_samples](app/services/agents/prompt_history.py#L31)、[prompt_history.py · run_prompt](app/api/v1/prompt_history.py#L80)、[PromptHistory.tsx · PromptHistory](web/src/components/PromptHistory.tsx#L110) |
| 会话 | 多会话、归档、改名、标题搜索、模型切换与历史交接 | 完整实现 | 多轮对话按线程恢复，用户可保留历史并切换模型。[Open WebUI 聊天][OW-chat]、[线程持久化][LG-state] | 符合业界 | Agent 会话按所有者/Agent 分页检索标题，子会话默认剔除。切模型先核对能力，按边界交接已完成文本。[agent_sessions.py · list_sessions](app/api/v1/agent_sessions.py#L299)、[agent_sessions.py · update_session](app/api/v1/agent_sessions.py#L351)、[session_models.py · handoff_messages](app/services/sessions/session_models.py#L151)、[Sessions.tsx · switchModel](web/src/Sessions.tsx#L577) |
| 会话 | 长上下文预算、摘要与历史原文回读 | 完整实现 | 窗口接近上限时压缩上下文，大结果保留引用，按需回取。[Deep Agents 上下文][LG-context] | 符合业界 | 预算纳入工具 Schema，运行时裁定摘要边界，并提供按页回读历史的工具。[context_budget.py · estimate_context_budget](app/services/runs/context_budget.py#L41)、[runtime_adapter.py · RuntimeSummarizationMiddleware](app/services/runs/runtime_adapter.py#L39)、[conversation_history.py · read_conversation_history](app/services/sessions/conversation_history.py#L32) |
| 运行 | 提交幂等、版本冲突、数据库队列、租约、独立 worker | 完整实现 | 持久化执行要求可识别的线程/任务、可恢复状态及安全重入。[LangGraph 持久化][LG-state]、[中断重入][LG-hitl] | 符合业界 | 可带会话版本只传新消息，也可核对完整公开历史。创建 Run 和输入入库，worker 竞争领取、续租。并发提交同一版本只创建一个 Run。[ag_ui.py · submit_agent_input](app/api/v1/ag_ui.py#L135)、[run_manager.py · claim_run](app/services/runs/run_manager.py#L506)、[run_worker.py · run_worker](app/cli/run_worker.py#L205)、[test_ag_ui_version_history.py · test_competing_version_submissions_create_only_one_run](tests/test_ag_ui_version_history.py#L203) |
| 运行 | 单 Run 次数、Token、费用、超时与连接重试 | 完整实现 | 跟踪模型用量、限定操作范围，区分安全重试和不确定副作用。[Dify 监控][DF-obs]、[LangGraph 中断][LG-hitl] | 符合业界 | 模型和工具调用有预留，Token 和费用按报告及价格记录。供应商冷却和有界退避作用于可重试阶段。费用是配置单价下的估算。[run_manager.py · reserve_model_call](app/services/runs/run_manager.py#L277)、[run_manager.py · record_model_cost](app/services/runs/run_manager.py#L348)、[run_manager.py · reserve_tool_call](app/services/runs/run_manager.py#L366)、[model_connection_retry.py · invoke_model_with_connection_retry](app/services/models/model_connection_retry.py#L109) |
| 对话协议 | AG-UI 提交、分段公开内容、工具/Skill 活动和断线续读 | 完整实现 | AG-UI 使用 Run、文本、活动、工具等事件，客户端按生命周期渲染。[AG-UI Events][AG] | 符合业界 | 标准 POST 返回 SSE，终态历史按 Run 缓存。快照、短期流票据、线序号续读属于 Y-Point 扩展。能力声明同时标明标准 `resumable=false`。[ag_ui.py · capabilities](app/api/v1/ag_ui.py#L49)、[ag_ui_projection.py · RunProjection](app/services/ag_ui/ag_ui_projection.py#L26)、[runs.py · build_run_stream](app/api/v1/runs.py#L273)、[ag_ui_history.py · public_history](app/services/ag_ui/ag_ui_history.py#L51)、[ag-ui.ts · observeProcess](web/src/ag-ui.ts#L84) |
| 运行 | 工具中断、逐项批准/拒绝、审批后恢复、取消及失败续聊 | 完整实现 | 用户按工具决定是否执行，依赖持久化状态恢复，已发生的副作用须防止重复。[Deep Agents 审批][LG-approve]、[LangGraph 中断][LG-hitl] | 符合业界 | 审批绑定具体动作和检查点。支持逐项拒绝后继续、取消及审计可证明安全时的续聊。协议披露不支持编辑参数后批准。[ag_ui.py · resume_agent](app/api/v1/ag_ui.py#L218)、[run_approval_policy.py · bind_actions](app/services/runs/run_approval_policy.py#L46)、[run_manager.py · request_cancel](app/services/runs/run_manager.py#L1106)、[run_recovery.py · can_rewind_failed_run](app/services/runs/run_recovery.py#L34) |
| 运行 | 进程中断后的检查点核对与历史分支 | 部分实现 | 可依据历史检查点分叉、重演。外部 API、工具和中断在重演时可能再次执行。[LangGraph 时间旅行][LG-time] | 符合业界 | 有证据的无工具已完成运行可在租约失效后对账。从已完成纯文本历史可建独立分支。包含工具、文件、审批、摘要不一致或缺失审计时阻断。对有外部写的团队这是合理边界。[run_reconciler.py · reconcile_expired_runs](app/services/runs/run_reconciler.py#L44)、[session_branches.py · verify_checkpoint](app/services/sessions/session_branches.py#L37)、[session_branches.py · branch_history](app/services/sessions/session_branches.py#L72)、[test_session_branches.py · test_branch_rejects_unproven_history_and_revoked_access](tests/test_session_branches.py#L73) |

### 工作区对话与多 Agent 协作

| 模块 | 功能 | 实现状态 | 业界做法 | 对齐结论 | 依据 |
| --- | --- | --- | --- | --- | --- |
| 主对话 | 新建、改名、归档、删除、指定 Agent、无匹配时普通模型回复 | 完整实现 | 路由器可选专门角色，并为没有专门角色的输入定义处理路径。[LangChain Router][LG-router] | 符合业界 | 主线程归当前用户，明确选择绑定 Agent ID。普通模型可选择、切换并用受控工具处理文件。原 Agent 会话入口仍可使用。[WorkspaceChat.tsx · WorkspaceChat](web/src/WorkspaceChat.tsx#L434)、[workspace_chat.py · submit_turn](app/api/v1/workspace_chat.py#L450)、[workspace_chat.py · create_fallback_run](app/api/v1/workspace_chat.py#L842)、[test_workspace_chat.py · test_auto_chat_with_model_switch_history_and_file](tests/test_workspace_chat.py#L336) |
| 分发 | 按授权目录做名称和语义匹配、澄清、分工或同题征询 | 完整实现 | 在候选角色中选一位或多位，保持角色上下文隔离并校验路由结果。[LangChain Router][LG-router] | 符合业界 | 先裁剪到当前可用成员，明确命中走短路径。较大目录分批调用模型，校验候选 ID、重复项、阶段和历史来源，手选范围约束执行。[workspace_chat.py · route_turn](app/api/v1/workspace_chat.py#L650)、[workspace_routing.py · plan_workspace_tasks](app/services/workspace/workspace_routing.py#L144)、[test_workspace_chat.py · test_router_large_catalog_and_unknown_candidates](tests/test_workspace_chat.py#L295) |
| 协作执行 | 顺序依赖、有界并行、子任务审批、整轮取消、部分交付与接续 | 完整实现 | 独立子任务可并行，有依赖按阶段推进。成员只取得当前任务所需历史和工具。[LangGraph 工作流][LG-work]、[Deep Agents 子代理][LG-sub] | 符合业界 | 同轮同时至多运行两个成员任务，审批等待释放执行槽。接续保留已完成成果，重新检查来源可见性和不明外部写。[run_manager.py · reserve_workspace_slot](app/services/runs/run_manager.py#L519)、[workspace_chat.py · approve_workspace_run](app/api/v1/workspace_chat.py#L423)、[workspace_chat.py · cancel_workspace_turn](app/api/v1/workspace_chat.py#L404)、[workspace_continuation.py · ensure_workspace_retry_safe](app/services/workspace/workspace_continuation.py#L40) |
| 协作取证 | 跨轮读取可见交付、一次定向补证与一次依赖复核 | 完整实现 | 工作流可根据证据增加评价/修正步骤，用持久状态和停止条件约束循环。[LangGraph 工作流][LG-work] | 符合业界 | 可见性逐次核对，已完成成员之间生成稳定 ID 的补证、复核 Run，复核等待前一步。限定范围内能重启恢复，有单独开关。[workspace_handoff.py · can_read_workspace_sources](app/services/workspace/workspace_handoff.py#L37)、[workspace_coordination.py · dispatch_followup](app/services/workspace/workspace_coordination.py#L178)、[test_workspace_chat.py · test_workspace_evidence_and_review_are_durable](tests/test_workspace_chat.py#L673) |
| 结果汇总 | 署名来源、失败项、对账结论可核验性 | 部分实现 | 多角色可合成答复。财务结论还应按业务契约逐项关联原始数字、期间、口径与来源。[LangChain Router][LG-router]、[项目对账验收目标](y-point-workspace-chat-plan.md#L155) | 实现有偏差 | 每个成员回答最多取前 3,500 字符，汇总通过条件是包含至少一个有效编号。本次以 10 元和 20 元作为来源，固定模型返回“合计 500 元。[1]”，函数原样接受。关键凭据也可能位于截断处。来源卡和原答可供复核。[workspace_coordination.py · summary_sources](app/services/workspace/workspace_coordination.py#L245)、[workspace_coordination.py · summarize_workspace](app/services/workspace/workspace_coordination.py#L269) |
| 整轮费用 | 路由、所有子 Run、补证和汇总共用额度 | 部分实现 | 将可扇出的各阶段归到同一任务，按任务核算和限制额外模型开销。[Deep Agents 子代理][LG-sub]、[Dify 用量][DF-obs] | 缺失 | 单 Run 有计数，路由及汇总直接调用 `ainvoke`，多子 Run 各有预算。并发 2 只限制同时执行数，不能限制整轮总调用或费用。[workspace_routing.py · plan_workspace_tasks](app/services/workspace/workspace_routing.py#L144)、[workspace_coordination.py · summarize_workspace](app/services/workspace/workspace_coordination.py#L269)、[run_manager.py · reserve_model_call](app/services/runs/run_manager.py#L277)、[C 批余项](y-point-workspace-chat-plan.md#L99) |
| 进度与恢复 | 主轮次快照、子 Run 过程、父轮次增量游标 | 部分实现 | 可按图或子图消费增量事件，把进度归属到任务。项目还要求父轮次断线游标。[LangGraph 流式][LG-stream]、[父轮次契约](y-point-workspace-chat-plan.md#L99) | 实现有偏差 | 主页面可见时约每 5 秒请求快照。后端遍历该线程已发轮次并逐 Run 核验授权，子 Run 有持久流。长历史、多观察端下可能放大查询及载荷，实际延迟待测。[WorkspaceChat.tsx · 快照轮询](web/src/WorkspaceChat.tsx#L124)、[workspace_chat.py · workspace_snapshot](app/api/v1/workspace_chat.py#L279)、[runs.py · build_run_stream](app/api/v1/runs.py#L273) |
| 协作效果 | 跨部门路由准确性、实际月报与对账收益 | 部分实现 | 用有标准答案的代表性样本对照单 Agent、并行、增加跟进后的正确性、延迟和成本。[LangSmith 离线评测][LG-eval] | 信息不足 | 信息不足，需补充真实部门目录、标注请求、账期一致的样本和凭据。已有生成可打开销售表格及百人目录路由测试，使用受控模型。专项还列有业务验收待项。[test_workspace_chat.py · test_workspace_sales_spreadsheet_tool](tests/test_workspace_chat.py#L122)、[test_workspace_chat.py · test_router_large_catalog_and_unknown_candidates](tests/test_workspace_chat.py#L295)、[各批验收范围](y-point-workspace-chat-plan.md#L99) |

### 知识库、个人记忆与文件交付

| 模块 | 功能 | 实现状态 | 业界做法 | 对齐结论 | 依据 |
| --- | --- | --- | --- | --- | --- |
| 知识库 | 独立 CRUD、指定只读共享、文档版本和可取消/重试的索引任务 | 完整实现 | 文档摄取、索引和试检索有各自状态，用户能确认哪份资料已可检索。[Dify 检索试跑][DF-test]、[Open WebUI 知识库][OW-kb] | 符合业界 | 上传入队，worker 按租约处理。新代完整后在事务中切换活动索引，构建失败保留旧代，删除文档先过滤旧结果。[knowledge.py · upload_knowledge_document](app/api/v1/knowledge.py#L410)、[knowledge_jobs.py · _build_knowledge_index](app/services/knowledge/knowledge_jobs.py#L115)、[knowledge.py · remove_knowledge_document](app/services/knowledge/knowledge.py#L187)、[KnowledgeWorkspace.tsx · KnowledgeWorkspace](web/src/knowledge/KnowledgeWorkspace.tsx#L38) |
| 知识解析 | TXT/MD/DOCX、表格、PDF/OCR、HTML、JSON/YAML、PPTX 及独立加工解释 | 完整实现 | 按来源类型解析、切块，保留定位信息，支持回查提取文本。[Open WebUI 知识库][OW-kb] | 符合业界 | 表格保留单元格、PDF 按页取文或本地 OCR，配置保留字段路径，幻灯片区分正文与备注。可选模型解释和提取原文分别保存/展示。[knowledge_parser.py · parse_knowledge](app/services/knowledge/knowledge_parser.py#L50)、[knowledge_pdf.py · parse_pdf_knowledge](app/services/knowledge/knowledge_pdf.py#L228)、[knowledge_enrichment.py · enrich_knowledge_chunks](app/services/knowledge/knowledge_enrichment.py#L184)、[knowledge.py · read_knowledge_pdf_page](app/api/v1/knowledge.py#L453) |
| 知识检索 | 全文、向量、混合排序、试检索、固定引用及撤权 | 完整实现 | 关键词/向量可组合，配置 Top K、阈值或重排，用户能检查命中片段。[Dify 检索配置][DF-rag]、[检索试跑][DF-test] | 符合业界 | 基于授权索引召回，使用 RRF 融合，可选本地词项覆盖重排。去重并限字节，向量返回后再鉴权。引用固定代、版本、片段和原文位置，运行内记录真实检索。[knowledge.py · search_knowledge](app/services/knowledge/knowledge.py#L307)、[knowledge.py · read_knowledge_citation](app/services/knowledge/knowledge.py#L285)、[knowledge.py · search_knowledge_base](app/api/v1/knowledge.py#L569)、[RunKnowledgeEvidence.tsx · RunKnowledgeEvidence](web/src/knowledge/RunKnowledgeEvidence.tsx#L8) |
| 知识回答 | 智能融合、仅知识库模式和证据不足时拒答 | 部分实现 | 知识问答用实际检索片段支撑回答，标注样本验证拒答和来源。[Dify 检索评估][DF-golden] | 实现有偏差 | 已有真实命中记录和授权引用，严格模式主要依靠提示词让模型先检索、没证据时拒答。本次在临时库录入“十五个工作日”，固定模型跳过检索回答“九十九个工作日”，Run 成功且本轮检索记录为 0。[knowledge_policy.py · knowledge_answer_prompt](app/services/knowledge/knowledge_policy.py#L67)、[knowledge_tool.py · knowledge_search_tool](app/services/knowledge/knowledge_tool.py#L21)、[run_executor.py · 完成回答](app/services/runs/run_executor.py#L1507)、[test_knowledge_answer_policy.py · test_knowledge_answer_policy_through_run](tests/test_knowledge_answer_policy.py#L44) |
| 知识容量 | 向量检索的大库容量与延迟 | 部分实现 | 可先用精确召回，达到规模瓶颈后以真实查询对照近似索引的延迟和召回。[pgvector 索引说明][PGV] | 信息不足 | 默认精确路径最多读取 16,000 个授权候选向量，超限拒绝。PostgreSQL 分支将嵌入转换后做距离排序，当前没有 ANN 索引。信息不足，需补充目标片段数、维度、并发、P95 与 Recall@K。[knowledge_backend.py · vector_candidates](app/services/knowledge/knowledge_backend.py#L116)、[精确检索上限与后端](docs/knowledge-base.md#L412)、[test_knowledge_integration.py · test_real_embedding_fixed_set_and_agent_evidence](tests/test_knowledge_integration.py#L83) |
| 个人记忆 | 账号/Agent 作用域、授权开关、手工维护、更正历史和清除 | 完整实现 | 跨会话记忆独立于线程，用户可查看、更正、删除及关闭。[Open WebUI 记忆][OW-memory]、[LangGraph 持久化][LG-state] | 符合业界 | 提炼与使用默认分别关闭。更正带版本，清除推进代次和时间边界。共享 Agent 不共享成员记忆。[memories.py · update_settings](app/api/v1/memories.py#L37)、[personal_memory.py · clear_memories](app/services/memory/personal_memory.py#L321)、[Memories.tsx · Memories](web/src/Memories.tsx#L184)、[test_personal_memory.py · test_shared_agent_does_not_share_memories](tests/test_personal_memory.py#L89) |
| 个人记忆 | 显式检索、混合排序、注入前复核和使用记录 | 完整实现 | 在个人范围检索，用可控上下文和用户开关决定是否交给模型。[Open WebUI 记忆][OW-memory]、[Deep Agents 上下文][LG-context] | 符合业界 | 按当前作用域取最近 256 条候选，可用时组合向量与词项。显式命中固定 ID/版本，组装模型请求时再核权并记录证据。[memory_retrieval.py · _candidate_rows](app/services/memory/memory_retrieval.py#L100)、[memory_retrieval.py · memory_search_tool](app/services/memory/memory_retrieval.py#L206)、[memory_retrieval.py · prepare_memory_request](app/services/memory/memory_retrieval.py#L285)、[runs.py · read_memory_retrievals](app/api/v1/runs.py#L148) |
| 个人记忆 | 异步提炼、自动注入及改写召回质量 | 部分实现 | 长期记忆需处理错记、漏记和更正。用真实任务上的正例、近主题反例独立计分。[Open WebUI 记忆][OW-memory]、[LangSmith 离线评测][LG-eval] | 实现有偏差 | 已有增量任务、原句证据、向量补建与撤销复核。项目 12 月 1 日记录的 3 条改写命中 0/3，直接标题 3/3，近主题误注入 0/3。用户换种说法可能找不到已保存偏好。真实提炼模型效果信息不足，需补充独立样本。[memory_extraction.py · process_next_memory_job](app/services/memory/memory_extraction.py#L272)、[memory_retrieval.py · _prepare_automatic](app/services/memory/memory_retrieval.py#L323)、[test_memory_embeddings.py · test_live_memory_injection_quality](tests/test_memory_embeddings.py#L223)、[IT-06 已记录样本](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 VAL-02） |
| 文件 | 私有上传、附件预检、选择供模型读取、图片/文本输入、预览下载 | 完整实现 | 文件有所有者、类型/大小边界，聊天展示上传和生成文件。[Open WebUI 聊天][OW-chat] | 符合业界 | 校验内容、配额和期限，按用户鉴权，附件与模型输入分别记录。正文可落本地或 S3，有扫描器挂钩。[artifact_store.py · save_upload](app/services/artifacts/artifact_store.py#L244)、[agent_sessions.py · check_attachments](app/api/v1/agent_sessions.py#L476)、[message_attachments.py · load_model_image_context](app/services/artifacts/message_attachments.py#L113)、[artifacts.py · download_artifact](app/api/v1/artifacts.py#L226) |
| 文件 | 生成和交付 TXT/Markdown、HTML、DOCX/PDF、XLSX、PPTX，以及回读历史产物 | 完整实现 | 用户应收到能打开或下载的文件，文件卡保留归属。Open WebUI 启用 Open Terminal 同样支持生成办公文件。[文件生成][OW-files] | 符合业界 | 有实际格式渲染器，生成先暂存，运行完成后发布。支持按需读取已授权的旧产物并留下来源。PPTX 用例从 AG-UI 到可重新打开的文件。[artifact_renderers.py · render_document_artifact](app/services/artifacts/artifact_renderers.py#L126)、[worker_tools.py · make_worker_tool_resolver](app/services/tools/worker_tools.py#L409)、[artifact_store.py · stage_generated_artifact](app/services/artifacts/artifact_store.py#L458)、[test_presentation_artifacts.py · test_ag_ui_upload_pptx_reaches_model_and_generates_previewable_pptx](tests/test_presentation_artifacts.py#L128) |
| 文件 | 过期、孤儿清理、本地迁移 S3 与开发文件盘点 | 完整实现 | 私有存储需有保留方式、迁移校验及维护入口。[Open WebUI 升级与持久化][OW-update] | 符合业界 | 可校验迁移、清理过期与孤儿文件，开发环境额外允许管理员盘点本人文件。S3 生命周期回归使用内存替身，真实对象存储的恢复证据另见运维行。[artifact_store.py · prune_artifacts](app/services/artifacts/artifact_store.py#L688)、[artifact_migration.py · migrate_local_artifacts_to_s3](app/services/artifacts/artifact_migration.py#L37)、[artifact_cleanup.py · require_local_development](app/services/artifacts/artifact_cleanup.py#L34)、[test_private_blob_store.py · test_s3_artifact_lifecycle](tests/test_private_blob_store.py#L96) |

### Skill、脚本工具与 MCP

| 模块 | 功能 | 实现状态 | 业界做法 | 对齐结论 | 依据 |
| --- | --- | --- | --- | --- | --- |
| Skill | 标准技能包、ZIP 导入导出、草稿/校验/发布、资源按需加载与版本固定 | 完整实现 | 技能以说明、参考资料和脚本组成，按需披露内容，执行时受沙箱与工具授权约束。[Deep Agents Skills][LG-skill] | 符合业界 | 编辑草稿后校验再发布。Agent/Run 固定已发布版本，受管脚本单独准备和试运行，文件路径与配额受限。[SkillWorkspace.tsx · SkillWorkspace](web/src/SkillWorkspace.tsx#L29)、[skill_packages.py · publish_draft](app/api/v1/skill_packages.py#L392)、[skills.py · snapshot_run_skills](app/services/skills/skills.py#L153)、[skill_package_runtime.py · package_instructions](app/services/skills/skill_package_runtime.py#L131) |
| 报告模板 | DOCX 字段契约、多模板选择、必交产物校验 | 完整实现 | 将行业模板封装成可复用技能，交付可下载、可打开的文件。[Deep Agents Skills][LG-skill]、[Open WebUI 文件交付][OW-files] | 符合业界 | 逐模板校验字段与 DOCX 内容，运行按固定绑定选择模板，缺指定文件可阻止成功。已有经 HTTP、worker、下载的样例。模板符合本项目报表场景。[skill_reports.py · validate_docx_template](app/services/skills/skill_reports.py#L139)、[skill_reports.py · skill_document_tool](app/services/skills/skill_reports.py#L432)、[skill_reports.py · required_report_delivered](app/services/skills/skill_reports.py#L318)、[test_skill_reports.py · test_template_review_http_worker_download_chain](tests/test_skill_reports.py#L108) |
| 脚本工具 | Python/Bash 定义、编辑、试运行、固定镜像与依赖准备 | 完整实现 | 执行用户代码须使用明确环境，仅开放所需文件、网络与资源。[Deep Agents 沙箱][LG-sand] | 符合业界 | Tool 可独立关联 Agent。版本绑定镜像，依赖由 worker 准备。正式脚本容器禁网、只读根、降权，限制 CPU/内存/进程数并治理并发。[tools.py · test_tool](app/api/v1/tools.py#L407)、[tool_environments.py · prepare_next_tool_environment](app/services/tools/tool_environments.py#L512)、[script_sandbox.py · run_script](app/services/tools/script_sandbox.py#L99)、[tool_execution.py · acquire_tool_slot](app/services/tools/tool_execution.py#L64) |
| 执行隔离 | API/worker 与宿主 Docker 管理权限的隔离 | 部分实现 | Docker 控制接口仅应给可信主体。不可信执行场景应把执行环境、凭据、宿主分别隔离。[Docker 安全][DOCKER]、[Deep Agents 沙箱][LG-sand] | 实现有偏差 | `--sandbox` 会把宿主 Docker socket 挂给 API 和 worker。用户脚本容器自身未挂该 socket，但控制进程失陷的影响可到宿主。受信任单机已有明确部署边界，不可信多租户前必须处理。[沙箱 Compose 权限](docker-compose.sandbox.yml#L3)、[script_sandbox.py · run_script](app/services/tools/script_sandbox.py#L99)、[IT-13 独立执行服务](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 PRD-03） |
| MCP 接入 | Streamable HTTP、受控 stdio、凭据与工具发现 | 完整实现 | MCP 可用标准传输，客户端初始化会话，分页发现工具并验证输入 Schema。[MCP 传输][MCP-trans]、[工具][MCP-tool] | 符合业界 | HTTP 支持 Bearer、API Key 与 Headers。stdio 使用预配置启动参数/固定镜像。发现限制工具数、体积及游标，禁追随重定向，执行重核 Schema。此行评价其已支持的 MCP 工具客户端子集。[mcp_tools.py · _mcp_connection](app/services/mcp/mcp_tools.py#L204)、[mcp_tools.py · _discover_session](app/services/mcp/mcp_tools.py#L259)、[mcp_stdio.py · stdio_connection](app/services/mcp/mcp_stdio.py#L58)、[mcp_auth.py · auth_config](app/services/mcp/mcp_auth.py#L63) |
| MCP 身份 | 需要用户委托 OAuth 的远端服务 | 占位/TODO | MCP 的 HTTP 授权框架是可选的。需要标准委托授权的服务涉及发现与 OAuth 流程。[MCP Authorization][MCP-auth] | 缺失 | 对标空白，未见委托登录立项。鉴权枚举为 none、bearer、api_key，可录入静态密钥/敏感请求头。当前工作台没有交互授权、同意回调和用户令牌刷新路径。只使用静态服务凭据的部署可接受。[enums.py · McpAuthType](app/core/enums.py#L28)、[mcp_auth.py · http_credentials](app/services/mcp/mcp_auth.py#L84)、[mcp_connections.py · create_connection](app/api/v1/mcp_connections.py#L76) |
| MCP 出站 | 自定义 HTTP 目的地址的管理边界 | 部分实现 | 可枚举的企业目标使用显式受信目的地址和网络出口策略，也可批准实际所需的内网服务。[OWASP 服务端出站请求][SEC-egress] | 实现有偏差 | 登录用户可建自己的连接。代码解析并固定 IP、拒绝跳转，但允许内网和回环地址。若普通成员与服务器网络的信任等级不同，平台可能代为访问原本不可达的服务。[mcp_connections.py · create_connection](app/api/v1/mcp_connections.py#L76)、[user_tools.py · validate_mcp_url](app/services/tools/user_tools.py#L64)、[mcp_tools.py · _PinnedMcpTransport](app/services/mcp/mcp_tools.py#L111)、[传输允许范围](docs/configuration.md#mcp-审批部署约束) |
| MCP 治理 | 连接共享、子集选择、凭据借用、同步预览、发布与显式升级 | 完整实现 | 用户只能获授对应资源，服务端工具目录和 Schema 变更需被识别。[Open WebUI 授权][OW-groups]、[MCP 工具][MCP-tool] | 符合业界 | 连接、被选工具、凭据借用各自检查。同步后发布固定版本，Agent 显式升级。轮换/撤销会限制旧的执行快照。[mcp_directory.py · save_connection_share](app/services/mcp/mcp_directory.py#L108)、[mcp_access.py · can_borrow_credentials](app/services/mcp/mcp_access.py#L72)、[mcp_sync.py · apply_connection_sync](app/services/mcp/mcp_sync.py#L243)、[mcp_sync.py · apply_agent_upgrades](app/services/mcp/mcp_sync.py#L351) |
| MCP 审批 | 信任远端 `readOnlyHint` 的条件 | 完整实现 | MCP 要求把未受信服务器的工具 annotations 当作不可信提示。本地策略决定授权与是否自动执行。[MCP ToolAnnotations][MCP-hints] | 实现有偏差 | 远端显式只读可被标为 `REMOTE_READ`。若无更严策略、工具已获使用授权，在默认按写审批下，共享使用者也可能直接调用。错误声明会低估副作用。部署全量审批和所有者显式标写是现有约束。[mcp_policy.py · prepare_mcp_effect](app/services/mcp/mcp_policy.py#L196)、[mcp_policy.py · approval_policy](app/services/mcp/mcp_policy.py#L33)、[test_mcp_policy.py · test_mcp_policy_decision_table](tests/test_mcp_policy.py#L55) |
| MCP 执行 | 分层审批、会话内放行/撤回、外部写幂等验收及交付状态 | 完整实现 | 工具调用可由人介入。恢复须区分已发送、未发送和结果不明，防止重复副作用。[MCP 工具][MCP-tool]、[LangGraph 中断][LG-hitl] | 符合业界 | 已批准动作可按次或会话内固定版本放行。声明幂等写须逐版本验收，普通手工处置写只执行本次，无法确认结果时阻断自动重放。[session_approval.py · save_session_grant](app/services/sessions/session_approval.py#L114)、[tools.py · verify_tool_write_contract](app/api/v1/tools.py#L530)、[tool_delivery.py · request_not_sent](app/services/tools/tool_delivery.py#L22)、[test_mcp_execution_policy.py · test_approved_write_executes_once_and_keeps_delivery_state](tests/test_mcp_execution_policy.py#L38) |
| MCP 执行 | Run 内会话复用、跨审批保活、失联与清理 | 完整实现 | 有状态 MCP 服务需要遵守会话身份、生命周期和丢失处理。[MCP 传输][MCP-trans] | 符合业界 | 以 Run 持有会话，等待审批期间单独维护所有权，结束/闲置清理。丢失会话按状态终止或报告，适用于有远端状态的工具。[mcp_sessions.py · RunMcpSessions](app/services/mcp/mcp_sessions.py#L50)、[mcp_sessions.py · pause_for_approval](app/services/mcp/mcp_sessions.py#L200)、[mcp_sessions.py · fail_lost_session](app/services/mcp/mcp_sessions.py#L397) |
| 上下文 | 静态工具目录/按需 Schema、参数纠错、大工具结果预览与分页回读 | 完整实现 | 多工具环境按需加载描述，长输出离开主上下文并保留可回读引用。[Deep Agents 上下文][LG-context] | 符合业界 | 只从本轮已授权工具集搜索，参数不合法时给有界反馈。脚本/MCP 大结果私有留存，分段读取前后都核权并校验摘要。[mcp_tool_search.py · make_tool_search](app/services/mcp/mcp_tool_search.py#L75)、[tool_arguments.py · validate_tool_arguments](app/services/tools/tool_arguments.py#L31)、[tool_results.py · deliver_large_result](app/services/tools/tool_results.py#L62)、[tool_results.py · read_result_page](app/services/tools/tool_results.py#L162) |
| 脚本缓存 | 私有只读固定版本的 Redis 结果缓存与收益测量 | 完整实现 | 对已知无副作用、可重用的步骤明确输入身份和作用域，外部副作用需独立治理。[LangGraph 持久化与任务结果][LG-state] | 符合业界 | 试点默认关闭，按用户、Agent、版本、参数/环境限定，结果经认证加密和 TTL，Redis 故障回退执行。已有测量入口，目标负载收益信息不足，需补充命中率及整轮延迟。[script_result_cache.py · script_result_cache](app/services/tools/script_result_cache.py#L76)、[script_result_cache.py · read](app/services/tools/script_result_cache.py#L42)、[tool_reuse_probe.py · measure_script_reuse](app/services/tool_reuse_probe.py#L43)、[IT-14 范围与测量](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 SKL-05） |

### 运维与路线图

| 模块 | 功能 | 实现状态 | 业界做法 | 对齐结论 | 依据 |
| --- | --- | --- | --- | --- | --- |
| 可观测性 | 个人 Run 诊断、调用与用量、会话累计、管理员队列和 worker 告警 | 完整实现 | 查看调用耗时、Token、错误与执行量，按角色限定可见内容。[Dify 运行监控][DF-obs] | 符合业界 | Run 提供当前阶段和等待原因，管理员监控包括心跳及 15 分钟窗口，前端可导出 JSON。用户可看本人的调用、文件/检索过程及会话累计。[run_diagnostics.py · read_run_diagnostics](app/services/runs/run_diagnostics.py#L71)、[worker_monitor.py · inspect_worker_status](app/services/runs/worker_monitor.py#L83)、[run_presentation.py · load_session_metrics](app/services/runs/run_presentation.py#L76)、[RunMonitor.tsx · exportStatus](web/src/RunMonitor.tsx#L15) |
| 日志与隐私 | 请求追踪及调试日志对对话正文的保护 | 部分实现 | 跟踪数据应能限制正文采集和可见范围。[Dify 监控][DF-obs] | 实现有偏差 | 请求有 request ID，敏感字段遮蔽，个人记忆路径跳过正文采集。但调试模式会把 AG-UI 用户消息写入 API 日志，本次隔离验证实见模拟问题原文。生产示例关闭 DEBUG。在共享开发或故障排查环境打开时，私有对话可能随日志留存。[main.py · create_app](app/main.py#L23)、[middleware.py · 请求正文采集条件](app/core/middleware.py#L272)、[middleware.py · 正文日志](app/core/middleware.py#L318)、[部署示例 DEBUG](deploy/config/application.env.example#L3) |
| 运维 | Compose、迁移、健康探针、HTTP/HTTPS、CLI 开发/部署与镜像清理 | 完整实现 | 单机自托管通常提供持久卷、健康检查和可重复升级入口。[Dify 自托管][DF-deploy]、[Open WebUI 升级][OW-update] | 符合业界 | CLI 初始化、启动 API/worker/Web，Compose 等待库与迁移，健康后才清理无引用沙箱标签。探针区分 API 与 worker。[dev.py · run_services](ypoint_cli/dev.py#L155)、[deploy.py · main](ypoint_cli/deploy.py#L153)、[verify.py · main](ypoint_cli/verify.py#L28)、[health.py · worker_health](app/api/v1/health.py#L27) |
| 运维 | 目标环境的恢复、容量与持续观测 | 部分实现 | 单机与多副本需要不同的共享存储、监控与恢复安排。[Open WebUI 扩容][OW-scale]、[OpenTelemetry][OW-otel] | 信息不足 | 业务库、检查点、私有文件和密钥存在不同恢复边界。手册已有备份步骤，验证 CLI 检查服务、挂载和迁移，可选验证沙箱。信息不足，需补充同一恢复点的真实还原记录、RPO/RTO、并发负载和失败样例。[runtime_checkpoint.py · open_async_checkpointer](app/services/runs/runtime_checkpoint.py#L40)、[private_blob_store.py · read_blob](app/services/artifacts/private_blob_store.py#L82)、[verify.py · main](ypoint_cli/verify.py#L28)、[更新与恢复说明](docs/deployment-guide.md#7-更新备份与排查) |
| 运维文档 | 默认清理开关与处理失败的说明 | 部分实现 | 自托管升级前要能判断会删除哪些数据/镜像、哪些失败影响退出码。[Open WebUI 升级][OW-update] | 实现有偏差 | 部署手册一处写“仅在显式传入清理参数时移除”，同页后文和 CLI 在 `--sandbox` 下默认清理。运维人员可能错误判断旧标签的保留与退出状态。[手册旧表述](docs/deployment-guide.md#部署命令参数)、[同页当前规则](docs/deployment-guide.md#7-更新备份与排查)、[deploy.py · should_prune](ypoint_cli/deploy.py#L219) |
| 自动化 | 定时触发 Agent、独立作业身份、错过执行策略及结果历史 | 占位/TODO | 工作流产品可按计划/cron 创建独立运行。[Dify Schedule Trigger][DF-cron] | 缺失 | 有 APScheduler 类、定时任务表示例和 Celery 依赖，启动流程注释掉调度器初始化。正式 worker 消费已入队任务。IT-07 仍待实施。[scheduler.py · TriggerHandler](app/tasks/scheduler.py#L30)、[lifespan.py · startup_event](app/core/lifespan.py#L91)、[run_worker.py · run_worker](app/cli/run_worker.py#L205)、[IT-07](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 WF-04） |
| 人工协同 | 用户发起安全暂停、补充指令后继续 | 占位/TODO | 框架支持在选定安全节点等待人补充信息，再凭线程恢复。[LangGraph 中断][LG-hitl] | 缺失 | 可取消 Run、处理已有工具审批。现有恢复入口消费已有审批，迭代计划尚未开放用户任意发起的业务暂停/补充指令。[runs.py · cancel_run](app/api/v1/runs.py#L135)、[ag_ui.py · resume_agent](app/api/v1/ag_ui.py#L218)、[IT-08](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 RT-11） |
| 工作流 | 可复用流程定义、草稿/发布/回退和通用共享状态 | 占位/TODO | 应用构建平台为 Workflow/Chatflow 管理草稿、已发布及历史版本。[Dify 版本控制][DF-versions] | 缺失 | 已有工作区的分工和顺序依赖，也有 Agent 指令版本。运行入口按主对话轮次建子 Run，通用流程资产与发布仍在 IT-11。[workspace_coordination.py · create_workspace_run](app/services/workspace/workspace_coordination.py#L56)、[app/api/v1/__init__.py](app/api/v1/__init__.py)、[IT-11](y-point-workspace-chat-plan.md) |
| 平台扩展 | 安装/升级/回滚插件与面向扩展者的生命周期 hook | 占位/TODO | 应用平台可安装/更新带来源和权限约束的扩展。[Dify 插件管理][DF-plugins] | 缺失 | 注册表装配平台已支持的 Tool，Skill ZIP 已能发布。第三方插件安装器、发布权限和可注册的通用 hook 在 IT-10/M10 中待做。[tool_registry.py · ToolRegistry](app/services/tools/tool_registry.py#L75)、[worker_tools.py · make_worker_tool_resolver](app/services/tools/worker_tools.py#L409)、[IT-10](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 PRD-04）、M10 插件（本地 `y-point-server-todo.md`，已删除） |
| 互操作 | ACP / A2A 远端 Agent 互通 | 占位/TODO | A2A 需验证远端能力发现、任务、消息和产物映射。[A2A 官方规范][A2A] | 缺失 | 注册的协议入口提供 AG-UI 和 MCP 工具接入。IT-15 标为未开始。ACP 的具体协议、版本及对端信息不足，需补充目标产品才能判协议符合性。[app/api/v1/__init__.py](app/api/v1/__init__.py)、[mcp_tools.py · discover_mcp_tools](app/services/mcp/mcp_tools.py#L321)、[IT-15](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 PRD-07） |
| 智能问数 | 专门的数据源/指标语义层、只读 SQL 审阅执行和结果审计 | 占位/TODO | SQL Agent 需要按数据源限制权限，明确允许的查询和审批边界。[LangChain SQL Agent][LG-sql] | 缺失 | 现有工具可产出报表、读取授权知识文档。已注册产品入口中没有专用数据源、指标或审阅查询接口，M10 单列为后续工作。[app/api/v1/__init__.py](app/api/v1/__init__.py)、[worker_tools.py · make_worker_tool_resolver](app/services/tools/worker_tools.py#L409)、M10 智能问数（本地 `y-point-server-todo.md`，已删除） |

## 整体对齐度与改进优先级

**整体对齐度为中。** 按实现状态，61 项中有 37 项完整实现、16 项部分实现、8 项为占位或尚未实现的对标能力。按对齐结论，36 项符合业界、11 项实现有偏差、10 项缺失、4 项信息不足。企业扩展中的缺失项可按需延后。共享工具的信任边界、工作区整轮成本和业务答案的证据校验降低了当前评级。

优先级取决于谁能使用功能以及交付会被用于什么决策。“必须补”在表中注明生效场景。“可延后”和“当前可接受”给出重启评估的条件。

| 优先级 | 差距及适用条件 | 建议及可验收结果 | 处理性质 | 依据 |
| --- | --- | --- | --- | --- |
| 高 | 开放第三方或成员自建 MCP 后，远端“只读”声明能影响共享审批 | 由部署管理员登记受信发行方或固定服务身份。未获信任的声明只用于展示，共享工具须经本地策略确认。验收时分别核对受信、不受信、撤信以及历史固定版本的实际审批决定。已有全量审批配置可用于过渡。 | 对外部或来源不受控的共享工具必须补 | [mcp_policy.py · prepare_mcp_effect](app/services/mcp/mcp_policy.py#L196)、[mcp_policy.py · approval_policy](app/services/mcp/mcp_policy.py#L33)、[test_mcp_policy.py · test_mcp_policy_decision_table](tests/test_mcp_policy.py#L55)、[MCP 注解信任规则][MCP-hints] |
| 高 | 成员自选 MCP 地址时，API/worker 可触达的网络可能大于该成员获准访问的范围 | 将自选端点与管理员批准的内网连接分开管理。发现和正式调用共用目的地址策略，记录连接所有者和拒绝理由。在目标网络验证获批内网集成可用、未获批网段不能建立连接。 | 多人跨信任边界开放前必须补 | [mcp_connections.py · discover_connection](app/api/v1/mcp_connections.py#L205)、[user_tools.py · validate_mcp_url](app/services/tools/user_tools.py#L64)、[mcp_tools.py · _PinnedMcpTransport](app/services/mcp/mcp_tools.py#L111)、[OWASP 出站控制][SEC-egress] |
| 高 | 一份多部门请求会产生路由、任意多个分工及汇总费用，子 Run 上限无法约束全轮 | 为 `thread_id + turn` 持久化模型调用、Token/费用的预算与已用量。路由、子 Run、补证、汇总共用原子预留。两个子任务并发耗尽额度和 worker 重启后，应能交付已完成部分，后续不再新增计费调用。 | 多 Agent 扩大使用或承诺限额前必须补 | [workspace_routing.py · plan_workspace_tasks](app/services/workspace/workspace_routing.py#L144)、[run_manager.py · reserve_model_call](app/services/runs/run_manager.py#L277)、[workspace_coordination.py · coordinate_workspace_turn](app/services/workspace/workspace_coordination.py#L292) |
| 高 | 月报/对账中的数字与结论可能只挂上一条有效引用 | 为待核指标保存来源 Run、期间、单位/币种和原始值。可比较项用程序计算差额，依据不足时明确列为未决。以有标准答案的脱敏月报比较单 Agent、并行及补证三种方式，记录每条金额可追溯性、解释正确率、额外成本和耗时。 | 用于业务核对或决策前必须补 | [workspace_coordination.py · summary_sources](app/services/workspace/workspace_coordination.py#L245)、[workspace_coordination.py · summarize_workspace](app/services/workspace/workspace_coordination.py#L269)、[test_workspace_chat.py · test_workspace_evidence_and_review_are_durable](tests/test_workspace_chat.py#L673)、[对账验收条件](y-point-workspace-chat-plan.md#L155) |
| 高 | 声称“仅知识库”回答可作为内部制度依据，当前只约束模型行为 | 对要求可核实的事实问答，绑定本轮仍可读的片段 ID。没有证据时输出固定缺证状态，问候和澄清可正常回答。用有答案、无答案、检索后撤权和文档冲突四类业务题核对最终回答及引用。 | 宣称严格来源保证前必须补 | [knowledge_policy.py · knowledge_answer_prompt](app/services/knowledge/knowledge_policy.py#L67)、[knowledge.py · read_knowledge_citation](app/services/knowledge/knowledge.py#L285)、[test_knowledge_answer_policy.py · test_knowledge_answer_policy_through_run](tests/test_knowledge_answer_policy.py#L44) |
| 高 | 不受信任的脚本作者与持有宿主 Docker 管理权限的控制进程处于同一部署边界 | 当前受信任单机可维持显式沙箱。向不受信用户开放前，将有限的执行/取消接口放在独立主机或引擎，移除业务 API/worker 的宿主 socket。验证固定镜像、取消回收、主机失联以及跨用户文件隔离。 | 不可信多租户部署前必须补。受信任单机可接受 | [Docker 权限授予对象](docker-compose.sandbox.yml#L3)、[script_sandbox.py · run_script](app/services/tools/script_sandbox.py#L99)、[IT-13](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 PRD-03）、[Docker 安全][DOCKER] |
| 高 | 业务上线需要恢复一套能继续工作的环境，且云模型能力受现场凭据和地区限制 | 对拟上线的模型逐个执行所需能力与完整会话。用同一恢复点还原业务库、检查点、密钥、文件/桶及必要镜像。复核一个历史下载、一个待审批 Run 的恢复、撤权资源的拒绝访问，记录丢失窗口与耗时。 | 生产发布前必须取得现场证据 | [runtime_checkpoint.py · open_async_checkpointer](app/services/runs/runtime_checkpoint.py#L40)、[verify.py · main](ypoint_cli/verify.py#L28)、[test_private_blob_store.py · test_s3_artifact_lifecycle](tests/test_private_blob_store.py#L96)、[配套备份范围](docs/deployment.md#L248) |
| 中 | Web 长期令牌可被同源脚本读取 | 对浏览器端改用 HttpOnly、安全属性适配 HTTPS 的刷新 Cookie，访问令牌短时驻内存，补齐对应 CSRF 与 Origin 校验。保留直接 API 客户端所需的 Bearer 契约。验证并发刷新、跨标签退出、撤权及 SSE 票据续流。 | 团队规模扩大前应补。公网身份入口优先升高 | [api.ts · saveTokens](web/src/api.ts#L143)、[security.py · make_access_token](app/core/security.py#L54)、[runs.py · issue_stream_ticket](app/api/v1/runs.py#L239)、[OWASP 会话管理][SEC-token] |
| 中 | 共享开发环境临时启用调试会把聊天正文带入请求日志 | 对 AG-UI 提交、工作区分发等对话入口只记录请求 ID、状态和耗时。用独有的虚构短句同时走调试和部署配置，确认应用日志和代理日志无该短句，同时能由请求 ID 找到对应 Run。 | 共享调试环境接触真实业务数据前应补 | [create_app](app/main.py#L23)、[请求正文输出点](app/core/middleware.py#L318)、[Dify 监控][DF-obs] |
| 中 | 成员管理、审计与个人设置只有 API，日常操作依赖技术人员 | 首先接入创建/停用/重置、审计列表与本人改密。管理员操作后验证旧会话失效，普通账号直连管理路由应被拒绝。 | 团队日常使用应补 | [users.py · reset_password](app/api/v1/users.py#L136)、[users.py · list_audit_events](app/api/v1/users.py#L34)、[auth.py · change_password](app/api/v1/auth.py#L125)、[禁用的用户菜单](web/src/App.tsx#L54) |
| 中 | 主轮次每次轮询重复读取整段历史，长对话增加客户端和数据库负担 | 给父轮次事件分配单调游标，支持增量读取和初次分页快照，保留子 Run 的逐次鉴权。分别以短/长线程、多观察端、断线再连测查询次数、载荷字节与首个进度延迟。 | 可延后至工作区并发推广前 | [主快照定时读取](web/src/WorkspaceChat.tsx#L124)、[workspace_chat.py · workspace_snapshot](app/api/v1/workspace_chat.py#L279)、[runs.py · stream_events](app/api/v1/runs.py#L261) |
| 中 | 自动记忆漏掉改写，路由与 Prompt 缺代表性质量基线 | 单列三类样本集。记忆区分原题、改写、近主题反例，统计正确注入与误注入。路由统计首选准确率、误派/澄清和用户改派。Prompt 复用相同输入，将证据命中、工具选择纳入评分。固定模型与版本后比较差异。 | 默认关闭的自动记忆可延后。对外宣称质量前必须补 | [test_memory_embeddings.py · test_live_memory_injection_quality](tests/test_memory_embeddings.py#L223)、[test_workspace_chat.py · test_router_large_catalog_and_unknown_candidates](tests/test_workspace_chat.py#L295)、[prompt_history.py · compare_samples](app/services/agents/prompt_history.py#L31)、[离线评测][LG-eval] |
| 中 | 检索规模和 OCR 质量缺少目标数据，直接换向量库也无法证明效果改善 | 先按真实片段数、文档类型和用户并发测 P95、Recall@K、无答案误命中和原页定位。将扫描表格单列。触及 16,000 精确候选或超过延迟目标时，再比较真正有向量索引的方案，报告授权过滤后的召回差异。 | 可延后。已超过精确上限的库需在导入前选定后端 | [knowledge_backend.py · vector_candidates](app/services/knowledge/knowledge_backend.py#L116)、[knowledge_pdf.py · parse_pdf_knowledge](app/services/knowledge/knowledge_pdf.py#L228)、[固定集目标](docs/m6-knowledge-contract.md#L29)、[pgvector 索引][PGV] |
| 低 | 部署手册对清理默认值有两种说法。自动化专项链接在本工作区缺文件 | 按 CLI 的 `should_prune` 分支统一部署手册，并分别写清默认、显式严格清理和禁用。补回计划引用的 `y-point-automation-plan.md`，或将有效方案定位到可访问文档。 | 文档维护可立即处理 | [冲突表述](docs/deployment-guide.md#部署命令参数)、[CLI 默认值](ypoint_cli/deploy.py#L219)、[专项原稿现状](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 §12.10）、本地 TODO 的专项链接（本地 `y-point-server-todo.md`，已删除） |
| 低 | 用户组/SSO、委托 OAuth、通用 Workflow、插件市场、数据库问数、ACP/A2A 均扩大产品范围 | 当有实际身份提供方、受保护 MCP 服务、可重复发布的业务流程、明确的数据源或外部对端时逐项立项。主动调度优先以一个有所有者和运行历史的任务验证。通用插件发布、任意工具重演可继续排后。 | 当前定位可接受，按明确需求启动 | [app/api/v1/__init__.py](app/api/v1/__init__.py)、[session_branches.py · branch_history](app/services/sessions/session_branches.py#L72)、[迭代边界](claude-optimization-plan.md)（原迭代计划已删除，见优化清单 §0.3 D0、§12.8）、后续平台扩展（本地 `y-point-server-todo.md`，已删除） |
| 低 | 脚本缓存、容量优化及跨进程追踪是否值得扩大 | 保留按固定版本启用的缓存及现有队列监控。先对同负载记录实际命中率、少启动几次容器、整轮节省多少时间。跨进程定位已成瓶颈时再接 OTLP。 | 当前定位可接受，扩展可延后 | [script_result_cache.py · script_result_cache](app/services/tools/script_result_cache.py#L76)、[tool_reuse_probe.py · measure_script_reuse](app/services/tool_reuse_probe.py#L43)、[worker_monitor.py · inspect_worker_status](app/services/runs/worker_monitor.py#L83)、[OpenTelemetry][OW-otel] |

**过度设计判断。** 本轮没有将功能判为“过度设计”。文件包版本固定对应历史报告复现，子 Run 提供权限、审批和故障隔离，缓存仅对明确选定的只读版本启用。现有实现均可对应具体任务。是否值得扩大补证和缓存范围，取决于同一批任务上得到的质量增益、时间收益与维护成本。[skills.py · snapshot_run_skills](app/services/skills/skills.py#L153)、[workspace_coordination.py · dispatch_followup](app/services/workspace/workspace_coordination.py#L178)、[script_result_cache.py · script_result_cache](app/services/tools/script_result_cache.py#L76)

## 核验记录与证据边界

| 类型 | 可复核内容 |
| --- | --- |
| 源码与计划 | 从当前开发配置生成 OpenAPI，`/api/v1/` 下共有 133 个不同路径、176 个 HTTP 操作。再核对 Web 注册路由、服务调用、worker 任务、测试断言与部署文件。前端 TODO 早期曾将记忆列为待接入，当前路由和管理 API 均已实现。IT-11 的工作区执行同样有正式子 Run。登记的目标环境验收单独保留。[App.tsx · Shell](web/src/App.tsx#L95)、[memories.py · list_memories](app/api/v1/memories.py#L45)、[workspace_chat.py · route_turn](app/api/v1/workspace_chat.py#L650)、较新的记忆交付记录（本地 `y-point-web-todo.md`，已删除）、早期里程碑（本地 `y-point-web-todo.md`，已删除） |
| 本次本地验证 | 两组后端定向回归合计 **151 通过、1 跳过**。第一组 62 通过、1 跳过，覆盖登录、AG-UI 版本冲突、Run 生命周期、记忆隔离、工作区、会话分支、知识回答策略和 Prompt。第二组 89 通过，覆盖 MCP 策略、文档产物、S3 替身、知识格式、Skill 发布、运行指标和记忆注入等。Web 的 `npm --prefix web run typecheck` 通过。跳过项是 Prompt 对比的 HTTP 模拟参数，未启动其本地模拟服务。[test_prompt_history.py · test_saved_versions_and_private_comparison](tests/test_prompt_history.py#L23)、[test_workspace_chat.py · test_workspace_sales_spreadsheet_tool](tests/test_workspace_chat.py#L122)、[test_private_blob_store.py · test_s3_artifact_lifecycle](tests/test_private_blob_store.py#L96) |
| 本次定向核验 | 两项额外观察均使用固定模型输出。第一项给汇总函数两条数字来源，错误合计仍通过编号检查。第二项通过正式 AG-UI 提交和运行执行器，临时 SQLite、真实关键词索引和授权工具已就绪，固定模型跳过工具后，严格知识模式仍保存答案。两项验证了服务端对错误输出能否拦截。真实供应商的错误频率仍需单独测量。[workspace_coordination.py · summarize_workspace](app/services/workspace/workspace_coordination.py#L269)、[run_executor.py · execute_text_run](app/services/runs/run_executor.py#L979)、[knowledge_policy.py · knowledge_answer_prompt](app/services/knowledge/knowledge_policy.py#L67) |
| 现场材料 | 本次结果来自代码核对、隔离测试及仓库内标明日期的记录。企业真实输入上的路由/回答质量、目标云账号、真实对象桶还原、目标数据库负载和不可信多租户运行信息不足，需补充相应的回执、脱敏样本与测量。MCP 审批的判定来自实现与决策表回归。[现场依赖说明](docs/testing.md#按变更范围验证)、[工作区现场待验](y-point-workspace-chat-plan.md#L99)、[部署就绪边界](docs/deployment-guide.md#7-更新备份与排查) |


<details>
<summary>展开本次两组后端回归与 Web 类型检查命令</summary>

在项目根目录使用已安装依赖的环境运行。

```bash
.venv/bin/python -m pytest -q -p no:cacheprovider \
  tests/test_auth.py::test_auth_workflow \
  tests/test_auth.py::test_login_rate_limit \
  tests/test_ag_ui_version_history.py \
  tests/test_run_manager.py \
  tests/test_personal_memory.py \
  tests/test_workspace_chat.py \
  tests/test_session_branches.py \
  tests/test_knowledge_answer_policy.py \
  tests/test_prompt_history.py

.venv/bin/python -m pytest -q -rs -p no:cacheprovider \
  tests/test_mcp_policy.py::test_mcp_policy_decision_table \
  tests/test_artifact_renderers.py \
  tests/test_private_blob_store.py \
  tests/test_knowledge_formats.py \
  tests/test_skill_packages.py::test_workspace_publish_isolation_and_zip_roundtrip \
  tests/test_run_diagnostics.py \
  tests/test_presentation_artifacts.py::test_ag_ui_upload_pptx_reaches_model_and_generates_previewable_pptx \
  tests/test_memory_embeddings.py::test_hybrid_auto_injection_threshold_and_revocation \
  tests/test_ag_ui.py::test_segmented_projection_and_official_schema

npm --prefix web run typecheck
```

</details>

[OW-work]: https://docs.openwebui.com/features/workspace/
[OW-groups]: https://docs.openwebui.com/features/authentication-access/rbac/groups/
[OW-auth]: https://docs.openwebui.com/features/authentication-access/
[OW-chat]: https://docs.openwebui.com/features/chat-conversations/chat-features/
[OW-kb]: https://docs.openwebui.com/features/workspace/knowledge/
[OW-memory]: https://docs.openwebui.com/features/chat-conversations/memory/
[OW-files]: https://docs.openwebui.com/features/open-terminal/use-cases/creating-files/
[OW-update]: https://docs.openwebui.com/getting-started/updating/
[OW-scale]: https://docs.openwebui.com/getting-started/advanced-topics/scaling/
[OW-sso]: https://docs.openwebui.com/features/authentication-access/auth/sso/
[OW-otel]: https://docs.openwebui.com/reference/monitoring/otel/
[DF-model]: https://docs.dify.ai/en/cloud/use-dify/workspace/model-providers
[DF-rag]: https://docs.dify.ai/en/cloud/use-dify/knowledge/create-knowledge/setting-indexing-methods
[DF-test]: https://docs.dify.ai/en/cloud/use-dify/knowledge/test-retrieval
[DF-golden]: https://docs.dify.ai/en/cloud/use-dify/knowledge-base/test-and-tune
[DF-deploy]: https://docs.dify.ai/en/self-host/deploy/quick-start/docker-compose
[DF-obs]: https://docs.dify.ai/en/cloud/use-dify/monitor/analysis
[DF-cron]: https://docs.dify.ai/en/cloud/use-dify/nodes/trigger/schedule-trigger
[DF-versions]: https://docs.dify.ai/en/cloud/use-dify/build/version-control
[DF-plugins]: https://docs.dify.ai/en/cloud/use-dify/workspace/plugins
[LG-state]: https://docs.langchain.com/oss/python/langgraph/persistence
[LG-model]: https://docs.langchain.com/oss/python/langchain/models
[LG-hitl]: https://docs.langchain.com/oss/python/langgraph/interrupts
[LG-context]: https://docs.langchain.com/oss/python/deepagents/context-engineering
[LG-approve]: https://docs.langchain.com/oss/python/deepagents/human-in-the-loop
[LG-time]: https://docs.langchain.com/oss/python/langgraph/use-time-travel
[LG-stream]: https://docs.langchain.com/oss/python/langgraph/streaming
[LG-router]: https://docs.langchain.com/oss/python/langchain/multi-agent/router
[LG-work]: https://docs.langchain.com/oss/python/langgraph/workflows-agents
[LG-sub]: https://docs.langchain.com/oss/python/deepagents/subagents
[LG-eval]: https://docs.langchain.com/langsmith/evaluation-types
[LG-skill]: https://docs.langchain.com/oss/python/deepagents/skills
[LG-sand]: https://docs.langchain.com/oss/python/deepagents/sandboxes
[LG-sql]: https://docs.langchain.com/oss/python/langchain/sql-agent
[MCP-tool]: https://modelcontextprotocol.io/specification/2025-11-25/server/tools
[MCP-trans]: https://modelcontextprotocol.io/specification/2025-11-25/basic/transports
[MCP-hints]: https://modelcontextprotocol.io/specification/2025-11-25/schema#toolannotations
[MCP-auth]: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization
[SEC-token]: https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html#the-localstorage-api
[SEC-egress]: https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html
[AG]: https://docs.ag-ui.com/concepts/events
[PGV]: https://github.com/pgvector/pgvector#indexing
[A2A]: https://a2a-protocol.org/latest/specification/
[DOCKER]: https://docs.docker.com/engine/security/
