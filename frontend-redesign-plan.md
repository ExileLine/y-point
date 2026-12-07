# Y-Point 前端重设计计划

**M1 工程审查 · M2 产品设计 · M3 至 M6 实施与验收记录**

审查日期 2026-12-03，仓库基线 `main@013acc7`。第 2 至 4 节记录审查基线，第 16 节记录实施结果和待现场验收的项目。

开发者从自己的 Agent 进入 Studio，保存配置后在 Playground 调试。从一条回复打开对应 Run 的追踪，查看调用与结果后可以回到原会话。共享使用者从 Playground 开始这条路径。工作区主对话继续承载模型直答和多 Agent 协作。概览按数据来源展示个人、会话和管理员窗口，各自注明范围。

## 1. Existing Architecture

| 层次 | 当前实现 | 设计时要保留的行为 |
| --- | --- | --- |
| 构建与运行 | 前端位于 `web/`。锁文件解析为 React / React DOM 18.3.1、TypeScript 5.8.3、Ant Design 5.29.3、Vite 6.4.5、React Router DOM 7.18.5、Lucide React 0.562.0。`build` 依次运行 `tsc -b`、`vite build`。TS 启用 strict、未使用符号检查。 | 沿用 npm 锁文件、Vite 分包和现有依赖。开发代理将同源 `/api/v1` 转至 `API_PROXY_TARGET`，默认 `127.0.0.1:8000`。 |
| 启动、身份与路由 | `main.tsx` 挂载 StrictMode。`App.tsx` 调 `getMe()` 恢复会话，在恢复中、登录表单和已登录 `BrowserRouter` 之间切换。`Shell` 以 `lazy`、`Suspense` 装载 12 个路由页面模块。 | 页面进入、刷新、会话过期、跨标签退出走同一生命周期。管理菜单和直达地址均检查 `user.role`。 |
| 状态 | 路由参数保存对象身份。页面用 `useState`、`useRef`、`useEffect` 和 AntD Form 管理交互。`useResourceQuery` 用请求序号隔离迟到结果并保留上次成功数据。 | 沿用 React 本地状态和现有 hooks。选择对象、当前页签、返回位置适合进 URL，表单、文件与正在恢复的请求留在对应业务上下文。 |
| 数据边界 | `api.ts` 处理同源请求、信封、文件及流式提交。`knowledge-api.ts`、`memory-api.ts`、`runtime-limits.ts` 复用 `request`。`WorkspaceChat`、`PromptHistory`、`RunMetrics` 等也直接使用该封装。 | 访问令牌驻内存，浏览器刷新依赖 Cookie。401 的合并刷新、单次重试、会话代次检查、`BroadcastChannel` 和 `yp:session-expired` 均属已有机制。 |
| 运行与内容 | `@ag-ui/core@1.0.4`、`eventsource-parser@3.0.6`、Zod 支撑协议。`ag-ui.ts` 消费 POST SSE、按游标回放并恢复订阅。`run-diagnostics.ts` 合并状态和安排可见时轮询。消息通过 React Markdown、GFM、语法高亮和引用解析渲染。 | 同一业务 Run 可以经历多个协议 attempt。历史、部分输出、审批恢复、引用、工具结果和最终交付分别有自己的来源。 |
| 视觉与回归 | 现有 `ConfigProvider` 读 CSS 变量，组件级仅单独配了 Tag。`design-tokens.css` 是亮色基线，其余样式按页和业务域组织。已有品牌 PNG、Lucide、移动导航、跳过导航链接、减少动态效果和桌面/手机布局。`web/package.json` 有 35 个 `verify:*` 命令。 | 延伸现有 tokens 和 Playwright 场景。回归脚本里的拦截样例只用于测试，产品统计从授权接口取得。 |

工程入口见 [依赖声明](web/package.json) · [锁文件](web/package-lock.json) · [Vite 配置](web/vite.config.ts) · [TS 配置](web/tsconfig.app.json) · [入口](web/src/main.tsx) · [路由与主题](web/src/App.tsx) · [请求封装](web/src/api.ts) · [资源查询](web/src/hooks/useResourceQuery.ts) · [现有组件约定](docs/web-component-guidelines.md)。

## 2. Existing Page Inventory

`Shell` 声明 14 条业务路由，另有 `*` 回退。`/chat/:threadId?` 是一条可选参数声明。下表最后一列对应第 4 节接口分组。登录由身份状态显示，没有单独的 `/login` 声明。

| 当前入口 | 页面、权限 | 用户现有的主要操作 | API 分组 |
| --- | --- | --- | --- |
| 任意路径，未登录 | `Login` | 用户名或邮箱登录、字段校验、失败重试，成功后回原 URL | 身份 |
| `/agents` | `Agents`，成员和管理员 | 我的／共享给我、筛当前页、卡片／表格、分页。新建、详情、编辑、启停、删除、共享与撤销、工具升级、进入会话 | Agent、配置目录、指令 |
| `/agents/:agentId/sessions` | `Sessions`，本人或获共享 Agent | 搜索、分页、进行中／已归档、新建、改名、归档、恢复、删除当前用户的会话 | Agent、会话 |
| `/agents/:agentId/sessions/:sessionId` | `Sessions`，有权使用的个人会话 | 历史、分支、消息、模型切换、附件、流式执行、审批、取消、统计与证据 | 会话、Run、产物、指令 |
| `/chat/:threadId?` | `WorkspaceChat`，当前账号 | 无 ID 时为主对话目录，有 ID 时为线程。新建、翻页、改名、归档／恢复、删除、三种协作模式、按轮次查看与继续 | 工作区、会话、Run、产物 |
| `/knowledge-bases` | `Knowledge`，本人及只读共享 | 分页、筛当前页名称／权限、新建库、打开工作区 | 知识库、模型 |
| `/knowledge-bases/:knowledgeId` | `KnowledgeWorkspace`，按 owner 分权 | 文档与处理预览、检索／引用。所有者管理版本、索引任务、配置、共享和删除 | 知识库、模型、授权目标 |
| `/skills` | `Skills`，成员和管理员 | 我的／他人可见、搜索／分组、新建私有草稿、ZIP 导入、模板下载、发布版导出、所有者删除 | Skill |
| `/skills/:skillId` | `SkillWorkspace`，由服务端 `readonly` 控制 | 文件工作区、概览设置、执行配置、脚本试运行、版本历史和恢复草稿 | Skill、产物预览组件 |
| `/tools` | `Tools`，成员和管理员 | 用户／内置工具目录、脚本和 MCP 工具编辑／发布／试运行。另有「MCP 连接」页签、发现、同步、共享 | Tool、MCP |
| `/models` | `ModelCatalog`，管理员 | 供应商和模型两个目录、配置、发现导入、可用性和能力验证、设置默认模型 | 模型 |
| `/run-monitor` | `RunMonitor`，管理员 | 队列、执行器心跳、租约、排队告警、15 分钟样本、刷新、导出 JSON | Worker |
| `/memories` | `Memories`，仅个人 | 个人事实／偏好、版本和更正、提炼来源、允许使用、删除或清空 | 记忆、配置目录 |
| `/users` | `Users`，管理员 | 用户分页、创建、启停、重置密码和操作审计。当前账号有操作保护 | 用户 |
| `/settings` | `AccountSettings`，已登录 | 修改密码、确认新密码，成功后重新登录 | 身份 |
| `/` 和其他未匹配地址 | 由 `*` 接管 | 已登录时 `replace` 到 `/agents`。直达三个管理员页面的普通成员也回到 `/agents` | 身份，无独立页面请求 |

当前没有独立的 Overview、Studio、Playground 总入口、全局执行历史、单 Run Trace、MCP Servers 路由或 Workflow 画布。其可复用能力分别在 Agent 编辑、两类对话、工具连接页签和运行投影中。完整路由依据见 [App.tsx](web/src/App.tsx)。

## 3. Existing Feature Inventory

| 业务关系 | 实际交付与需要保真的细节 |
| --- | --- |
| 供应商 → 模型 → Agent → 会话 | 管理员录入或发现模型，分别声明与验证能力，管理价格、币种、上下文窗口和可用性。创建者从 `/models/available` 选 Agent 默认模型。已有会话保有自己的模型，切换时校验会话版本。 |
| Agent → 配置与可用资源 | 名称、描述、工作区别名、欢迎语、指令、知识回答模式、思考模式、温度、输出与调用预算、两类超时、启用状态。可关联已发布 Skill、用户工具、MCP 连接中明确选择的工具版本、可访问的知识库。持有 Agent 共享权限不会扩展资源权限。 |
| 指令 → 质量比较 | `PromptHistory` 可选基准／候选版本、查看正文和差异，运行样本评测，分页查看报告及模型、耗时与用量、人工判读并发版本。拥有者还可从历史回复查看该轮指令快照。保存 Agent 与运行评测是两次独立的操作。 |
| 主对话 → 轮次 → 交付 | 自动匹配、指定 Agent、多方协作、限定参与者、同题征询。支持目录查询、补问、前序等待、停止、继续、来源跳转、部分完成和未取得结果。成员任务走嵌入式 `Sessions`。普通模型直答走 `WorkspaceModelReply`，允许无 Agent 与无 Agent Session。 |
| Agent 会话 → Run | 输入法组合键、Enter 发送、Shift+Enter 换行、相同载荷重试。可中断/批准/逐项决定、管理会话放行策略、分支与来源回跳、显示归档状态、部分回答和失败原因。继承的历史只有安全文本，禁用该段的再次分支等原轮次操作。 |
| Run → 公开事件与证据 | 运行和单次调用各有状态。可见阶段包括排队、等待模型、输出、工具执行、等待审批和终态。会话／单轮用量、上下文预算、知识引用与 PDF 原页、个人记忆检索证据、附件与产物、脚本／MCP 结果快照各自有授权和完整度。 |
| Tool／MCP → 发布版本 → Agent 固定引用 | 内置工具目录只读。脚本区分 Python/Bash、依赖、镜像环境、创建版本、准备与试运行。MCP 支持 Streamable HTTP、stdio 配置档、连接发现、旧直接 URL 工具的处理、指定工具授权及凭据使用范围。同步和 Agent 升级均有预览、选择、确认、逐项结果。连接变更会影响已绑定资源。 |
| Skill／知识库 → 可追溯资源 | Skill 编辑草稿文件、文件夹上传、二进制预览、配置、试运行、校验、发布及历史比较／恢复。知识库区分上传版本、索引代和已发布证据。支持去重、格式选项、处理预览、检索测试、失败重试和任务取消。 |
| 记忆与身份 | 记忆属于账号，可适用于全部或某个 Agent。手工与历史提炼分别标识，提炼来源和允许检索／注入分别配置。共享 Agent 接收方仍使用自己的会话和记忆。用户管理、审计、改密和跨标签失效是平台完整体验的一部分。 |

业务实现见 [Agent](web/src/Agents.tsx) · [指令评测](web/src/components/PromptHistory.tsx) · [主对话](web/src/WorkspaceChat.tsx) · [会话](web/src/Sessions.tsx) · [知识库工作区](web/src/knowledge/KnowledgeWorkspace.tsx) · [Skill 工作区](web/src/SkillWorkspace.tsx) · [MCP 同步与升级](web/src/McpToolSync.tsx) · [个人记忆](web/src/Memories.tsx)。

## 4. Existing API Mapping

路径均相对 `/api/v1`。为便于核对长路径，表内以 **A** 表示 `/agents/{agentId}`，**S** 表示 `A/sessions/{sessionId}`，**W** 表示 `/workspace/threads/{threadId}`，**R** 表示 `/runs/{runId}`，**K** 表示 `/knowledge-bases/{knowledgeId}`。大括号为实参。这些写法只用于阅读本表。

| 消费页面／动作 | 现有 HTTP 调用 | 兼容要点 |
| --- | --- | --- |
| 身份 · Login、App、Settings | `POST /auth/login`，`GET /auth/me`，`POST /auth/browser/refresh`、`/auth/browser/logout`、`/auth/password` | 浏览器认证头、刷新 Cookie、内存 token、改密失效与多标签通知。 |
| 用户 · 列表与审计 | `GET/POST /users`，`PUT /users/{id}`，`POST /users/{id}/reset-password`，`GET /users/audit/events` | 分页、角色、启停撤销会话、重置不在 UI 回显旧口令。 |
| Agent · 目录、详情、共享、启停 | `GET/POST /agents`，`GET /agents/shared`、`/agents/shared/{id}`，`GET/PUT/DELETE A`，`GET /agents/share-targets?query=…`，`GET/POST A/shares`，`DELETE A/shares/{userId}` | 自有列表有 `items/total/page/page_size`。共享为精简数组。启停走 `PUT`，编辑只提交脏字段和 `expected_version`。 |
| 配置目录 · Studio、附件、模型设置 | `GET /models/available`、`/agents/runtime-limits`、`/skills`、`/tools/catalog`、`/mcp-connections/catalog`、`/knowledge-bases?page=…&page_size=100` | 区分管理员模型目录、Agent 可用模型和会话模型。知识库选择器按页加载至完整。 |
| 指令 · Studio 和历史 Run | `GET A/prompts/versions/{v}?base=…`，`GET/POST A/prompts/evaluations`，`PUT A/prompts/evaluations/{reportId}/review`，`GET A/prompts/runs/{runId}` | 版本对比、评测与审核独立。报告审核用 `expected_revision`，快照仅对有权的拥有者显示。 |
| 会话 · 目录、编辑、分支、模型与统计 | `GET/POST A/sessions`，`GET/PUT/DELETE S`，`GET S/models`、`S/metrics`、`S/runs`，`POST S/runs/{runId}/branches`，`GET/DELETE S/approval-policy`，`POST S/attachments/check` | 搜索／归档／分页由服务端执行。更新用会话版本，建分支重用 `branch_id`，撤销放行携版本及可选 `tool_id`。现有 `listSessionRuns` 固定第一页 20 条。 |
| 会话 · 历史、提交、审批续跑 | `GET A/ag-ui/threads/{sessionId}`，`POST A/ag-ui` | 历史包含 `messages/messageDetails/inheritedMessageCount`。新消息用 `expected_session_version`，审批读取完整公开历史并用 `resume`。POST 回应为 SSE。 |
| 工作区 · 主对话及协作 | `GET /workspace/agents`、`/workspace/models`，`GET/POST /workspace/threads`，`GET/PUT/DELETE W`，`POST W/dispatch`、`W/ag-ui`、`W/turns/{turn}/cancel`、`W/runs/{runId}/approval` | 线程目录按 `offset/archived` 分页。详情用 `before_turn` 选择历史页，同页刷新再携带该页的 `cursor`。指定成员走 AG-UI，自动／多方走 dispatch，普通模型审批走线程接口。 |
| Run · 观察、历史、审批、取消 | `GET R`、`R/messages`、`R/approval`、`R/ag-ui/snapshot`，`POST R/stream-ticket`，`GET R/stream`，`POST R/cancel`。已有 `getRunCalls` 接 `GET R/calls` | active 会话当前以 AG-UI 活动绘制调用行。`ActiveRunCalls` 可独立读取脱敏调用明细，当前页面没有挂载该导出。Trace 可复用其读取逻辑，由页面协调运行订阅。 |
| 产物／证据 · 两类对话、Trace | `POST /artifacts/uploads`，`GET /artifacts?run_id=…`，`GET /artifacts/{id}/preview`、`/download`、`/result-page`（均在该产物下）。`GET R/knowledge-retrievals`、`R/memory-retrievals`，`GET K/citations/{chunkId}`、`K/citations/{chunkId}/page-image` | multipart 上传。`artifact_ids` 和 `context_artifact_ids` 含义不同。结果分页绑定 `expected_sha256/offset`。PDF 图片、原件走带授权的 Blob 读取。 |
| 模型 · ModelCatalog、知识库编辑 | `GET /providers/kinds`，`GET/POST /providers`，`PUT/DELETE /providers/{p}`，`POST /providers/{p}/test`，`GET /providers/{p}/available-models`。`GET/POST /models`，`PUT/DELETE /models/{m}`，`POST /models/import`、`/models/{m}/default`、`/models/{m}/test`、`/models/{m}/capabilities/test`、`/models/{m}/embedding-test` | 区分连接探测、声明能力、逐项或批量验证、嵌入验证、可用和默认。导入逐项区分创建与跳过。 |
| Tool · 目录、编辑器 | `GET /tools/catalog`，`POST /tools`，`GET/PUT/DELETE /tools/{id}`，`POST /tools/{id}/test`、`/tools/{id}/environment/retry`、`/tools/mcp/discover`。已保存连接的发现走下一行 | 工具 `current_version` 用作 `expected_version`。试运行、准备镜像、发布启用各有条件。`model_name` 是稳定标识。 |
| MCP · 连接、共享、同步和绑定 | `GET/POST /mcp-connections`，`GET /mcp-connections/stdio-profiles`、`/mcp-connections/catalog`，`PUT/DELETE /mcp-connections/{c}`，`POST …/{c}/discover`、`/mcp-connections/{c}/sync-preview`、`/mcp-connections/{c}/sync`，`GET …/{c}/shares`，`PUT/DELETE …/{c}/shares/{userId}`，`GET/POST A/tool-upgrades` | 连接目录描述可绑定范围。连接配置、特定用户共享版本、Agent 固定版本各自校验。同步／升级保留 `request_id`、`expected_version`、`preview_hash`、逐项选择。 |
| Skill · 列表、文件、草稿与发布 | `GET /skills`、`/skills/template`、`/skills/{s}/export`，`POST /skills/packages`、`/skills/packages/import`，`DELETE /skills/{s}`。在 `/skills/{s}` 下有 `GET /workspace`、`/files`、`/files/preview`、`/versions/{v}/export`，`POST/PUT /draft`，`POST /draft/files`、`/draft/import`、`/draft/validate`、`/draft/publish`、`/draft/scripts/prepare`、`/draft/scripts/test` | 保留草稿 revision、发布内容哈希、只读历史版本、文件路径和二进制下载。旧 `createSkill/importSkill/publishSkillTemplates` 等导出不等于当前 UI 的创建／导入入口。 |
| 知识库 · 目录、文档、检索、索引、共享 | `GET/POST /knowledge-bases`，`GET/PUT/DELETE K`，`GET/POST K/documents`，`PUT/DELETE K/documents/{d}`，`GET K/documents/{d}/processing-preview`，`POST K/search`、`K/rebuild`，`GET K/jobs`，`POST /knowledge-bases/jobs/{j}/cancel`、`/knowledge-bases/jobs/{j}/retry`，`GET/POST K/shares`，`DELETE K/shares/{userId}`。引用、授权目标、嵌入验证见前列 | 变更以具体操作要求的 `expected_revision` 为准。任务重试携 `expected_attempts`。上传可带表头、工作表、PDF 和处理选项。界面区分已上传与可检索。 |
| 记忆 · 个人设置、内容、版本 | `GET/PUT /memories/settings`，`GET/POST/DELETE /memories`，`GET/PUT/DELETE /memories/{id}`，`GET /memories/{id}/versions`。Agent 范围选择用本人和共享目录 | 设置／清空用 revision，单条更正／删除用 version。区分全账号、指定 Agent、范围失效、来源和清除代次。 |
| Worker · 管理员运行监控 | `GET /runs/workers/status` | 只读管理端窗口。导出使用当前成功响应生成 JSON，不发送导出请求。 |

请求实现见 [公共 API](web/src/api.ts) · [知识库 API](web/src/knowledge-api.ts) · [记忆 API](web/src/memory-api.ts) · [工作区调用](web/src/WorkspaceChat.tsx) · [服务端路由](app/api/v1) · [公开事件契约](docs/ag-ui.md)。本机 Vite 代理返回的 OpenAPI 有 136 个 path（含根路径）。其中还含管理、兼容或内部使用场景，第 4 节按当前 Web 消费方列出。

## 5. Existing Component Inventory

| 现有模块 | 可复用的组件、逻辑和当前边界 |
| --- | --- |
| `App.tsx` 与 `components/ResourcePage.tsx` | `Shell`、`Navigation`、`PageHeader`、`ResourceCollection`、`ResourceCard`。桌面表格／手机列表已经共享列数据和业务操作。`PageHeader` 目前要求必填说明，`ResourceCollection` 的分页基于传入数组长度。 |
| `Agents.tsx`、`McpConnectionAccess.tsx` | `AgentCard`、`AgentEditor`、`AgentShares`、`McpConnectionPicker`。从原始对象建立草稿、计算脏字段、回填暂不可用的模型／工具／知识库是 Studio 的基础。 |
| `ModelCatalog.tsx` 与模型能力组件 | `ProviderEditor`、`ModelEditor`、能力标签、`ModelCapabilityVerification`。按提供方类型显示字段，能力验证有单项和批量流程。可为多个选择器提取显示模型名称、供应商、可用性提示的行样式。 |
| `Sessions.tsx`、`WorkspaceChat.tsx` | `MessageHistory`、`RunStateLabel`、`Conversation`、会话目录及 composer。`Sessions` 也接收 `task` 渲染嵌入式成员任务。这个调用入口与普通会话共用历史和运行状态。 |
| `components` 的消息与文件 | `MessageContent`、`CopyButton`、`StreamingMessage`、`useStreamingText`、`remarkLegacyCitation`、`MessageActions`、`ChatAttachments`、`MessageFiles`、`ArtifactPreview/PreviewContent`、`ToolResultPreview`。保留流式增量、引用跳转、受限 HTML iframe、表格预览、原件下载和固定快照分页。 |
| `components` 的运行与审批 | `RunActivity/HistoricalRunActivity`、`ReasoningPanel`、`RunCalls/ActiveRunCalls`、`RunDiagnosticStatus`、`RunMetrics`、`SessionMetrics`、`ContextBudgetNotice`、`RunApproval`、`SessionApprovalOptions/Policy`、`RunToolResults`、`RunMemoryEvidence`、`WorkspaceModelReply`。运行状态、调用结果、审批和记忆证据的权限不同。 |
| Tool、Skill、MCP | `ToolCallabilityTag/Notice`、`McpConnections`、`McpConnectionShares`、`McpConnectionSync`、`AgentToolUpgrades` 已能呈现权限预检、版本与差异。`SkillWorkspace` 已有文件树、编辑与预览、校验报告、版本比较。 |
| `knowledge/` | `KnowledgeEditor`、`KnowledgeWorkspace`、`KnowledgeSearch`、`KnowledgeShares`、`KnowledgeDocumentPreview`、`KnowledgeEvidence/KnowledgeSource`、`KnowledgePdfPage`、`RunKnowledgeEvidence`。知识库和消息内引用已共享证据视图。 |
| 账号与公共机制 | `MemoryEditor/MemoryDetail/AgentPicker`、`Login`、`AccountSettings`、`Users`。`useResourceQuery`、`useRuntimeLimits`、`pollVisible`、`mergeRunSnapshot`、`chat-format`、`browser-compat`、`model-failures` 可跨视图复用。 |

组件入口见 [资源外壳](web/src/components/ResourcePage.tsx) · [运行组件目录](web/src/components) · [知识库组件](web/src/knowledge) · [工具目录](web/src/Tools.tsx) · [模型目录](web/src/ModelCatalog.tsx) · [工作区普通模型回复](web/src/components/WorkspaceModelReply.tsx)。

## 6. Current UI/UX Problems

| 优先级 | 可复现的现状 | 对用户的影响与处理方向 |
| --- | --- | --- |
| 高 | 1280×800 的 Agent 编辑抽屉使用 `--yp-detail-width`（480 px）。首屏到系统指令／Skill 附近，MCP、知识库和预算在后面。指令评测再打开一个抽屉。 | 用户很难同时核对模型、工具和运行约束。把编辑提升到有章节导航的整页，保留一个表单和一次版本化保存。 |
| 高 | `MessageActions.pendingActions` 中的重新生成、喜欢、不喜欢、分享均可点击，处理函数仅显示「功能待接入」。复制和符合条件的会话分支有真实逻辑。 | 调试时容易把提示当成已执行动作。移除四个占位入口，保留复制和建分支，新增的「查看追踪」必须打开真实 Run。 |
| 高 | `Sessions.attachStream` 收到 POST 流后查询 Run。若已终态会取消该流并重读历史。当前回归构造了终态先到、历史尚无最终答复的窗口，两次都在 `verify-sessions.mjs:155` 等待部分正文时超时。 | 在这段窗口，提交者可能看不到已有片段。先核对投影、历史与交付屏障的时序，恢复有证据的部分输出，最终交付出现后按同一 Run 替换。此为复现的测试场景，生产发生率未知。 |
| 高 | `RunMonitor` 展示的是执行器和时间窗。逐轮调用、预算、审批、证据、产物分散在消息折叠区和单独浮层。`ReasoningPanel` 标题为「思考过程」，活动行的来源标签为「模型公开思考」。 | 无法由 Run ID 系统地复核一轮。通过可链接的追踪页集中公开活动、时间和授权结果，严格区分提供方明确公开的摘要与不可展示的内部思维链。 |
| 中 | `/tools` 需要先切外层「MCP 连接」，工具列表内部还有用户／内置两个页签。`/chat` 与 Agent 会话都有目录和输入区，但入口、返回地址、任务模型不同。 | 相同对象难以定位，返回时容易丢失筛选。为连接提供可寻址入口，用对象名区分主对话和单 Agent 调试，并保存浏览历史。 |
| 中 | 本人 Agent 与知识库分页后只对当前页做客户端筛选。Agent 同时请求自有列表／共享列表，任一失败走共同错误态。Studio 的 `listSkills()` 失败默认为空数组。 | 搜索范围不清或加载失败时呈现出「没有资源」的效果。显式标「筛选本页」，共享目录和编辑选项独立渲染失败／重试，保留已绑定值。 |
| 中 | 多处使用独立标题、卡片和状态颜色。Agents 在大面积外框内再套卡片，Users 使用强制横滚表格，Settings 复用 `memory-page` 样式。主题目前只有亮色，静态 `message`、`Modal.confirm` 还有弹层主题一致性问题待验证。 | 目录、配置、调试需要不同密度。复用同一标题与状态规则，收拢容器边界，覆盖 portal、代码高亮、品牌字标和移动表单。 |
| 中 | `HistoricalRunActivity` 挂载即回放快照，一页多条历史回复可产生多次回放。每个独立的 Inspector 再订阅一遍会进一步放大请求。390×664 的现有聊天测试测得消息区 264 px、输入区 220 px。 | 历史详查按需展开，实时区只保有一个观察者。手机保持审批和取消可达，给正文保留独立可滚动区域。 |

**本轮浏览器基线。** 复用本仓库 Vite（127.0.0.1:5173）和 Playwright 驱动实际 Chrome。真实未登录访问 `/agents`，1440×900、768×1024、375×812 均回到登录表单，必填校验正常，文档无水平溢出。网络记录为开发模式两次 `GET /auth/me` 和一次 `POST /auth/browser/refresh` 返回 401。控制台记录相应 HTTP 错误，未捕获 JS 异常为 0。模拟系统暗色后页面背景仍为 `#f5f7fa`。

业务页使用拦截的接口场景。`verify:agents`、`verify:ag-ui-submit`、`verify:run-diagnostics`、`verify:chat` 通过，聊天脚本报告 157 项断言。另在 1280 和 375 px 切换主对话归档目录、桌面折叠导航、手机打开导航抽屉，核对对应 GET 请求，两档均无整页横溢或控制台错误。已检视 Agent 列表、编辑抽屉和移动聊天截图。`verify:sessions` 两次停在上表所列场景，后续断言本轮未获验证。截图和运行日志使用系统临时目录。本轮证据覆盖当前体验和前端契约，带真实账号、模型、工具的联调列入后续验收。

工程基线在临时副本执行 `npm run build` 通过，已包含 TypeScript 编译。Vite 报告入口 JS 为 697.52 kB，gzip 后为 224.74 kB，超过其默认 500 kB 分块提示值。后续可用同一命令对照引入 Studio、Trace 后的首屏下载成本。

复现入口见 [消息操作](web/src/components/MessageActions.tsx) · [活动与历史订阅](web/src/components/RunActivity.tsx) · [会话竞态复现场景](web/scripts/verify-sessions.mjs#L150) · [Agent 浏览器脚本](web/scripts/verify-agents.mjs) · [聊天尺寸检查](web/scripts/verify-chat.mjs) · [运行诊断脚本](web/scripts/verify-run-diagnostics.mjs)。

## 7. New Design Direction

**让开发者始终看得到正在操作哪个对象，以及这次操作影响哪个范围。** 目录以名称、状态、模型／版本作为扫描线索。编辑区固定显示草稿、保存态、版本和运行入口。执行区围绕真实 Run ID 组织，时间、状态、调用和证据共享同一选中项。中文界面沿用 Agent、Run ID、Token、MCP 等领域名称。

| 参考方向 | 在 Y-Point 的具体应用 |
| --- | --- |
| Linear 的视图与信息密度 | 同一资源只有一个目录工具栏。当前范围、排序／分页和选中行可被一眼识别，表格和卡片复用同一操作。参考 [Linear · Display options](https://linear.app/docs/display-options)。 |
| Vercel 的项目上下文 | 页头持续显示资源名、所属范围、版本和主操作。进入页内详情后可以按原上下文返回。参考 [Vercel · Projects overview](https://vercel.com/docs/projects)。 |
| Open WebUI 的对话阅读体验 | 把正文、输入和消息操作安排在同一条阅读线上。分支有来源回跳，实时追加保留用户的阅读位置。参考 [Open WebUI · Chat & Conversations](https://docs.openwebui.com/features/chat-conversations/)。 |
| Dify 的分段配置与调试 | Studio 每次只编辑一个主题，右侧摘要可核对当前草稿。真正的试运行进入有运行记录的 Playground。参考 [Dify · Single Node](https://docs.dify.ai/en/cloud/use-dify/debug/step-run)。 |
| LangSmith 的运行检查 | 一侧选运行／调用，另一侧显示该项的输入输出、时间和错误。层级必须有线程、轮次或调用标识支撑。参考 [LangSmith · View traces](https://docs.langchain.com/langsmith/view-traces)。 |

保留 Y-Point 蓝色 Y 标与橙色圆点。蓝色聚焦主操作、当前选择和键盘焦点，橙色只用于品牌标记或需处理的警告。目录通过列对齐和细分隔线组织，主要工作面保持平整，只有菜单和浮层使用阴影。对话留足阅读宽度，Trace 和资源目录提高行密度。不使用装饰性图表或指标占位。

## 8. Navigation Architecture

| 导航分组 | 建议入口 | 路由、权限和回退 |
| --- | --- | --- |
| 工作区 | 概览、Agents、Playground、工作区对话 | 拟增 `/overview`、`/playground`。后者选可用 Agent 后导航至现有 `/agents/:agentId/sessions[/:sessionId]`。`/chat/:threadId?` 保持主对话语义。已有 `/agents`、根路径及未知路径回退继续可用。 |
| Agent 对象内 | 详情、Studio、会话 | 拟增 `/agents/new`、`/agents/:agentId/studio`，由目前创建／编辑入口进入。目录的短详情可保留 Drawer。共享对象显示获授权的详情与会话，直达 Studio 也需验证拥有者。 |
| 资源 | 知识库、Tools、MCP 连接、Skills | 复用现有知识库、Skill 深链。拟增 `/mcp-connections`，`/tools` 里的旧页签可到达同一视图。发现函数后可返回关联的工具和连接。 |
| 观测 | 执行历史、执行器监控 | 拟增 `/history`，选择 Agent 和会话后查运行。主对话的历史以轮次进入。拟增 `/runs/:runId` 只读追踪，源自已授权消息或轮次。`/run-monitor` 限管理员。 |
| 管理与账号 | 模型与供应商、用户与审计。账号菜单含个人记忆、个人设置、退出 | 管理项仅对管理员出现。保持 `/models`、`/users`、`/memories`、`/settings` 旧地址。账号菜单提供主题设置入口。 |
| 工作流 | 工作区内「Workflow」及主对话内「协作执行」 | 从 `/workflows` 创建、编辑和发布 1 至 20 个串行 Agent 步骤。运行发布版后进入对应主对话轮次，查看步骤状态、交付及 Trace。已有协作轮次继续展示成员、依赖、补问和汇总来源。 |

URL 负责可复现的选择，拟用查询参数保存目录页签、筛选、页码、Studio 章节和 Trace 的选中节点。会话消息、上传文件、口令、指令草稿不进 URL。返回 Playground 恢复原 Agent、会话、滚动位置与尚在前台会话内的草稿。不同账号／会话使用独立状态。手机一次展示目录、工作面或检查器中的一个，可用浏览器返回键逐级返回。Shell 的高亮和面包屑从同一份前端路由描述生成，复用 AntD `Layout/Menu/Drawer` 与现有权限判断。

## 9. Design System Specification

以下是拟实施的初始值，最终取值以真实页面的双主题对比度和密度验收为准。以 `styles/design-tokens.css` 为语义来源，在根节点切换主题。`ConfigProvider` 按当前模式选用 AntD 的 `defaultAlgorithm` 或 `darkAlgorithm`，同步全局 token 和组件级配置。提供「跟随系统／浅色／深色」，本机只持久化外观选择。通知和确认弹层从 AntD `App` 上下文调用，与当前页面同步切换。

| 语义 | 浅色 | 深色 | 使用位置 |
| --- | --- | --- | --- |
| 画布／工作面／次级面 | `#F7F8FA` / `#FFFFFF` / `#F0F2F5` | `#15171B` / `#1C1F24` / `#252930` | 目录、编辑器、代码和嵌入面板。PDF 原页保留文件本身颜色 |
| 正文／次要文字 | `#19212C` / `#515D6C` | `#E9EDF3` / `#AFB8C6` | 名称、帮助文字，弱化文字仍可读 |
| 边界／控件边界 | `#DCE1E7` / `#788493` | `#353A43` / `#778392` | 分隔线、输入边缘、选区 |
| 主色／选中底 | `#175DCD` / `#EAF1FF` | `#93B7FF` / `#23334D` | 主要操作、选中行、链接。主按钮文字分别为白／深墨色 |
| 成功／警告／错误 | `#187346` / `#875800` / `#B42335` | `#80D5A6` / `#F0C477` / `#FF9CA5` | 背景与边框另设同语义色。状态同时有图形或文字，未知用中性样式 |
| 代码与焦点 | 沿用 `--yp-color-code-*` 的语义，焦点 `#175DCD` | 逐项提供暗色语法色，焦点 `#93B7FF` | 代码、差异、选中单元使用各自背景。键盘焦点 2 px 并留偏移 |

- **排版与尺寸。** 复用现有 Inter、系统中文字体回退及本机等宽字体，无新增字体请求。页标题 22/30 px，区标题 16/24，正文 14/22，对话 15–16/24，元数据 12/18。仅 ID、时间、Token、代码和 diff 使用等宽或表格数字。间距按 4、8、12、16、24、32 px，桌面目录行约 44 px，紧凑 Trace 行 32 px。手机交互目标至少 44×44 px。
- **形状、层级与动效。** 输入和按钮 6 px 圆角，面板 8 px，普通列表无阴影，浮层一档轻阴影。滚动面、吸顶栏、浮层分别设语义层级 0、10、1000 起，保留跳主内容入口 2000。Select、Tooltip 等由 AntD 浮层层级管理。动效 120–180 ms，尊重 `prefers-reduced-motion`，流式文本保留已有减少动画路径。
- **布局。** 建议展开导航 208 px、折叠 56 px、页头 48 px。普通目录内容最大 1440 px。≥1280 px 按可用宽度开放三栏。768–1279 px 检查器按需抽屉，空间紧时目录折叠。<768 px 沿用移动导航，一次显示一个工作面。正文阅读列上限约 760 px，第三栏不得挤压代码或输入区至无法使用。
- **图标。** 产品图标统一用已有 `lucide-react`，导航 18 px、密集操作 16 px。图标与文字共享语义色，为纯图标操作提供可访问名称。沿用品牌原图。

| 基础组件 | AntD 定制与交互规则 |
| --- | --- |
| Button、Input、Select、Form | 全局 control height 36 px，触控 44 px。主操作每个任务区一个。区分 hover、按下、聚焦、busy 和禁用原因。必填、输入范围与服务器上限在字段旁提示，提交后定位首个错误。跨章节错误带跳转。Select 保留不可用但已选的旧值。 |
| Table、Menu、Tabs | 调 `Table.rowHoverBg/cellPaddingBlock`、`Menu.itemSelectedBg/itemHoverBg`、`Tabs.inkBarColor` 等组件 tokens。支持点击和键盘定位。表格标题与状态列固定语义。窄屏改用摘要行，长内容只在局部横滚。 |
| Modal、Drawer、Dropdown、Tooltip | Modal 做确认或短任务，Drawer 做详情和窄屏检查器。打开时聚焦，Esc/取消后回触发点。有修改离开需处理草稿。Dropdown 显示真实操作及禁用原因。Tooltip 提供图标名称，触屏也能获得关键信息。 |
| Tag、Badge 与提示 | `Tag.defaultBg/defaultColor`、语义边框与文字统一。Badge 配文案。Agent 启停、Run 状态、工具可调用性和权限各用自己的枚举。`Alert` 保留错误上下文，成功保存同时更新对象版本。 |
| Empty、Loading、Error | 区分首次空、筛选无结果、加载中、刷新失败和撤权。首次空提供可执行入口，筛空提供清除筛选，首载用 Skeleton，后台刷新保留内容并标时间。权限失效先清理敏感内容，网络失败局部重试。 |

主题与基础布局见 [现有 tokens](web/src/styles/design-tokens.css) · [全局布局与焦点](web/src/styles/app.css) · [主题映射](web/src/App.tsx) · [浏览器兼容工具](web/src/browser-compat.ts)。

## 10. Page Redesign Specifications

以下桌面布局共用左侧全局导航。工作面页头左侧显示对象身份，右侧保留当前任务的主操作。目录名与正文左对齐，耗时、用量和金额列右对齐。

```text
Studio       配置章节 │ 选中章节的字段、校验与版本差异 │ 当前草稿摘要
Playground   会话目录 │ 消息、审批与底部输入区         │ 本轮状态、调用与证据
Run Trace    事件树   │ 公开事件与耗时                 │ 选中事件的输入、输出与错误
```

### Shell、登录与 Agent 目录

桌面 Shell 保留全局导航，顶部面包屑显示对象名、当前章节或会话名。手机沿用菜单抽屉，次级导航在内容区打开。登录沿用单列表单，把标识、必填提示、服务器错误和提交按钮放在同一视线内。会话恢复时显示独立加载态，改密或会话失效后给出重新登录原因。深链登录成功后仍到原对象，若已失去访问权限，给出可返回的目录。

Agent 目录默认显示可扫描的列表，保留卡片切换。「我的 Agent」「共享给我」分别显示数量和加载状态。列表列出名称、启停、默认模型（本人可见）、更新时间及可执行操作。详情为轻量抽屉，保留共享授权／撤销及工具版本预览／升级。创建、编辑都进入 Studio。删除确认明确显示 Agent 名称。保存或删除后返回原页签、页码与筛选，末页被删空时回到有效页。只读共享详情沿用共享 DTO，不预取系统指令。

### Overview 的数据口径

拟增 `/overview`。顶部显示「我的工作区」，把「最近创建的 Agent」和「最近执行」作为两段紧凑列表。运行信息区始终显示所选范围，管理员的执行器窗口单独呈现。

表中的会话统计适用于工作区视图。管理员另可查看最近 24 小时或 7 天的全平台执行次数、成功率、已报告 Token 和最近执行，口径与执行历史的「平台」页签一致。[实施契约和验收记录](#兼容新增接口的实施契约)

| 需求 | 首版可交付的来源与呈现 | 缺失时的表现 |
| --- | --- | --- |
| Agent 数量 | `/agents` 的 `total` 显示「我创建的 Agent」，`/agents/shared` 的长度单列「共享给我」。 | 其中一路失败时只在该项重试。平台全体用户的 Agent 总数缺少聚合契约。 |
| 最近创建的 Agent | `list_agents` 以自有 Agent ID 降序返回首页，取前几项。后端 `AgentOut` 已有 `create_time`，当前前端 `Agent` 只声明 `update_time`，实施时对齐已有字段后展示创建时间。 | 历史返回缺字段时仅显示名称和链接，创建时间标为未知。 |
| 执行次数和 Token | 读取选定会话 `S/metrics` 的 `run_count` 和 `total_tokens`。用量标明「已报告」，保留 `null`、0 和部分缺失的区别。 | 首次未选会话时给选择器。 |
| 成功率 | 成员可看「所选会话最近 20 轮」的样本成功率。复用最近执行列表，按业务 Run 去重，以完成数除以完成、失败和超时数之和，同时显示分子与分母。管理员另有「全平台最近 15 分钟」窗口，用 `1 − run_failure_rate`、`run_sample_count` 和窗口起止时间。两处均排除取消和进行中。 | 分母为 0 显示「暂无可计算样本」，请求失败显示局部重试。会话的样本和管理员的时间窗单独标注范围。 |
| 最近执行 | 明确标为「此会话最近执行」，使用 `S/runs` 首页面按创建时间倒序的记录，条目进入 Trace。在主对话中则呈现选定线程已授权的最近轮次。 | 未选会话时显示选择入口。 |

统计定义见 [Agent 查询排序](app/api/v1/agents.py#L169) · [Agent 响应](app/schemas/agents/agent.py#L143) · [会话 Run 列表](app/api/v1/agent_sessions.py#L638) · [会话统计](app/schemas/sessions/agent_session.py#L118) · [窗口样本定义](app/services/runs/worker_monitor.py#L113)。

### Agent Studio

拟增 `/agents/new` 和 `/agents/:agentId/studio`。宽屏使用「配置导航约 176 px｜弹性编辑区｜配置摘要约 256 px」，中屏收起摘要，手机用章节选择器。页头固定对象、版本、草稿状态、「保存」和「到 Playground 调试」。右侧预览即时反映名称、欢迎语、模型和资源选择，仅表示本地配置。真正执行使用已保存的版本，新建对象先完成创建。

| 章节 | 字段与交互 |
| --- | --- |
| 基本信息 | 名称、描述、欢迎语、工作区别名、启用状态。别名保留格式校验、去空和数量限制，并说明用于工作区匹配。 |
| 模型 | 从可用模型目录选择默认模型，标出不可选择原因、窗口、温度、输出预留及思考模式。区分使用平台／供应商默认与显式数值。保留输出上限和至少 1024 Token 输入余量等现有校验。 |
| 系统指令 | 独立宽文本编辑区，展示当前版本、已改动状态。将 `PromptHistory` 嵌入版本视图，保留版本差异、样本、自动结果、人工评审和历史分页。运行评测须由用户触发。 |
| Tools | 显示选中工具、固定版本、目录当前版本、可调用性及原因。保留阻断或已不可访问的既有关联，允许移除。批准后升级仅作用于明确选择的条目。 |
| MCP Servers | 复用 `McpConnectionPicker`，按连接列出获授权的已发布工具和明确勾选的版本，保留与直接绑定重复项的处理。远端发现新函数后由用户显式发布、选择。 |
| Skills | 只提供可选择的已发布版本，已有项继续可辨认。目录失败有独立重试，切换章节不会清空选择。 |
| 知识库 | 可访问库、未发布索引提示、失权旧绑定、最多 8 个、智能融合／仅知识库。共享关系在资源侧管理。 |
| Memory | 解释账号记忆的提炼、使用和范围，链接到当前用户的 `/memories`。如展示设置摘要，只读取当前账号 `GET /memories/settings`。这里没有 Agent 级记忆开关或可提交的 Agent 字段。 |
| Runtime | 按运行限制接口呈现每次模型／工具超时、模型／工具调用次数、总 Token、估算费用预算。显示部署约束、空值含义及对新提交 Run 的作用。 |

表单只有一个草稿和初始 `version`，跨章节整体校验并跳至首个错误。目录异步返回或重试只更新选项。409 保留输入，允许查看最新版本、核对变化后重新提交。已有模型缺失、连接撤权、工具无法调用时显式标识，编辑无关字段不能静默解除绑定。具有未保存修改时，调试入口让用户选择保存后运行或使用上次保存的版本。新建草稿没有可运行版本时解释条件。

### Playground 与工作区协作

`/playground` 是选 Agent 的入口。在现有会话深链上承载单 Agent 调试。宽屏采用「Agent／会话目录约 216 px｜消息与固定输入区｜按需打开的运行检查器约 320 px」。手机选中会话后显示正文和输入，通过「会话」「本轮执行」切换面板。切换检查器时保留正在输入的内容、上传状态和阅读位置。

1. **会话与模型。** 列出本人／可用共享 Agent、启停状态、进行中／归档目录，保留服务器搜索、分页、改名、恢复、删除确认及成功轮次派生分支。顶部展示当前会话模型、归档态和授权范围，变更模型仍走带 `expected_version` 的会话更新。
2. **输入与流式回复。** 保留附件及「提供给模型」选择、上传／预检／失败重试，以及每轮要求 MCP 审批的选项（`require_mcp_approval`）。发送中锁定重复提交，重试使用原始请求身份和载荷。正在生成、等待审批、取消中、超时、失败和部分回答均有可区分的文本。用户滚动阅读旧消息时提供「回到最新」。
3. **调试侧栏。** 按业务 Run 展示状态、阶段、工具活动、预算、用量、知识／记忆证据、产物和 Trace 入口。实时内容与最终回答按 Run 归并。折叠历史时按需读取。审批仍就近展示，保留逐项决定、拒绝并继续、停止整个任务、一次／工具／会话放行及撤销，以服务端 `allowed_scopes` 为准。
4. **可解释过程。** 可呈现公开的运行阶段、耗时、调用名、审批、受控错误、检索命中、交付结果。已证实为提供方公开摘要的内容可在标明来源的独立折叠区展示。仅有 reasoning 协议角色而无法判断来源时，呈现「模型处理中」等阶段。隐藏思维链、原始推理增量和内部提示不作为调试数据展示，复制和导出沿用同一可见边界。
5. **工作区 `/chat/:threadId?`。** 保留自动匹配、指定 Agent、多方协作三种选择，按模式加载成员／模型。归档、恢复、继续、同题征询、补问以及来源回跳保持原语义。折叠每轮后可扫描结果与状态，展开再加载成员任务。模型直答走原有普通模型组件，成员任务沿用 `Sessions(task)`，两者保留各自审批提交契约。
6. **Workflow。** 在 `/workflows` 创建串行流程、调整步骤顺序、保存草稿和发布。运行时使用指定的发布版本。主对话按 `step`、成员和 `waiting_for_predecessor` 展示进度，沿用现有轮次的停止、继续和交付入口。有补问、恢复或汇总来源时，根据 `followup`、`resumed_from` 或 `summary.sources` 展示对应关系。

### 执行历史、Execution Trace 与 Worker

拟增的 `/history` 先选会话，再显示状态、创建时间、模型和 Run ID。保留 `listSessionRuns` 默认首页的老调用行为。历史列表翻页使用同一服务端接口支持的 `page/page_size`。主对话线程使用 `before_turn/cursor` 浏览轮次，普通模型 Run 也可进入追踪。管理员 Worker 监控继续独立显示的平台窗口、告警和导出。

`/runs/:runId` 直接按当前账号验证业务 Run。宽屏采用「事件树｜按时间排序的事件／耗时｜选中项的详情」，中屏合并树与时间线，手机以 Run 摘要进入事件详情。两个视图选中同一稳定 ID。孤立深链也能显示本人有权查看的 Run。从线程进入时再补充获授权的轮次关系。

| Trace 项 | 来源、呈现与缺省 |
| --- | --- |
| 身份、状态、开始与结束 | 根为业务 Run ID，显示 `model_id`、可空 `agent_id/session_id`、`state/failure_code`。单列 `create_time` 为提交时间。仅当可追溯到首次进入 running 的时间才标执行开始。终态匹配的 `diagnostics.phase_started_at` 可标结束。缺少事件时间显示「未记录」，`update_time` 只标最后更新。协议 `RUN_FINISHED(outcome=interrupt)` 表示待审批，不能作为业务完成时间。 |
| 模型调用 | Run 响应有 `model_call_count` 和当前模型阶段，按实显示次数与状态。逐次模型耗时／父子 span 缺少 Run 级完整列表。管理员另有按模型分页的 `GET /models/{modelId}/calls`，含可空 `run_id`、延迟与可能缺失的用量。从当前页关联时标明范围。普通成员不请求该管理接口。 |
| 工具与 MCP | `R/calls` 和 `y-point.call` 按 `call_id/toolCallId` 对齐，区分 tool、MCP、Skill、知识、记忆以及 running/succeeded/failed/interrupted。使用公开的开始、结束、耗时与受控原因。有时长才画比例条，未知用离散事件。`TOOL_CALL_END` 仅代表调用描述结束。 |
| Sub Agent | 工作区线程快照提供「线程 → 轮次 → 已授权成员任务／Run」和来源链接，仅有明确成员关系时展示。普通模型直答的 `agent_id/session_id` 可以为空。审批恢复的协议 attempt 单列，通用 Run 缺失父级时使用单层结构。 |
| 输入、输出、用量和异常 | `R/messages` 提供用户输入与可见回复。审批仅展示服务端提供的摘要或哈希。工具参数如标记 redacted，保留脱敏标记。工具输出从有权访问的 artifact 打开。Token 标「已报告」，上下文估算、预留、估算费用／币种分别注明。错误显示受控码、可见说明和可执行的重试路径，禁止以浏览器重新执行工具作为刷新。 |
| 长任务与历史 | `event_seq` 及快照游标负责排序和去重，复用已有观察者。孤立历史 Run 可按需回放。等待审批、断线恢复、权限撤销、结果未确认都有独立状态。页面离开只释放订阅，服务端取消须明确触发。 |

追踪字段见 [Run DTO 与调用字段](app/schemas/runs/run.py) · [阶段时间来源](app/services/runs/run_diagnostics.py#L71) · [公开事件及脱敏参数](app/services/ag_ui/ag_ui_projection.py) · [按模型查询的管理员接口](app/api/v1/models.py#L256) · [工作区关联](app/api/v1/workspace_chat.py#L316)。

### 资源、管理与个人页面

| 页面 | 重设计后的布局与主流程 | 关键状态与保留项 |
| --- | --- | --- |
| 知识库目录与详情 | 目录用名称、归属、检索方式、索引状态的紧凑行。详情保留文档、索引任务、检索测试、共享设置。文档行并列当前上传版和已索引版，任务侧栏串起解析、分块、加工、嵌入、发布阶段。 | 创建／编辑保留关键词或混合检索、分块、加工／嵌入模型及预算。管理员可选模型和验证嵌入能力，普通成员可填管理员提供的模型 ID。支持 TXT、Markdown、DOCX、PDF/OCR、XLSX/CSV、HTML、JSON/YAML、PPTX 的现有选项、上传／更新／去重、原文定位和检索证据。保留重建、重试、取消及删除确认。读者只见获授权的文档和检索。 |
| MCP Servers | 独立连接目录，行内见名称、传输、状态、配置版本。侧面查看连接、已发现函数、已发布版本、共享范围及同步差异。原工具页签仍能进入。 | 复用 HTTP／stdio、凭据保留／显式清除、默认审批、指定用户及工具授权、是否借用凭据。保留旧直连工具查看、发现后发布、单项／批量预览同步、撤权、删除确认和部分失败结果。 |
| Tools | 用户工具和内置工具分视图，沿用名称搜索、类型及归属筛选。工具详情把基本资料、Schema／脚本、执行环境、审批策略和试运行按任务分区。 | 保留 Python/Bash、requirements 导入、镜像与准备状态／重试、运行参数与结果、私有验证后启用发布。MCP 工具保留只读确认、写入恢复策略、审批继承、版本和可调用性解释。内置工具只读。 |
| Skills 目录与工作区 | 目录并列归属、分组、版本、启停和真实操作。工作区沿用文件树、编辑／预览主区，版本、校验、保存和发布在顶部。手机使用章节选择器。 | 模板／版本 ZIP 下载、整包导入、文件与目录上传、新建／重命名／删除、`SKILL.md`、执行与模板配置、依赖准备和试运行、内容哈希、版本比较与恢复。保留只读发布版、离开草稿确认和发布前验证。 |
| Model Providers | `/models` 仍含供应商／模型两类对象，连接行可筛出对应模型。表格对齐供应商 ID、可用性、能力、窗口和价格。验证过程用逐项清单，允许停止后续项。 | 保留类型驱动表单、凭据留空保留、连接测试、模型发现／选择导入、手工录入、文本／结构化等能力独立验证、嵌入验证、默认模型约束、删除确认和费用提示。管理员探测由用户显式启动。 |
| 个人记忆 | 内容列表以标题、来源、范围和版本为主，详情并列当前内容／更正历史，提炼与注入设置置于独立区域。 | 保留手工创建、纠正、指定／全部 Agent、已失效范围、提炼来源列表、删除与清空确认、冲突后查看最新版。历史 Run 的检索证据只显示当前仍获授权的引用。 |
| 运行监控 | `/run-monitor` 依次显示可处理的告警、队列与执行器、15 分钟采样，再附刷新与导出。 | 保留 10 秒可见时轮询、60 秒排队告警、无样本与无窗口、历史结果过时及其时间、撤权移除结果。导出授权成功的当前响应。 |
| 用户与审计 | 用户表和审计表两个视图。手机用对象摘要行进入操作。创建和密码重置使用短表单，审计列表只读。 | 用户分页、角色、本人操作限制、启／停用二次确认、重置密码后的反馈和最近登录时间。用字段内校验对齐已有服务端规则。 |
| 个人设置 | 账户下分外观和安全。外观以本机偏好保存。改密显示当前密码、新密码、确认、重新登录的影响。 | 保留最小长度、复杂度要求、两次输入一致性及失败反馈。成功后通过已有失效机制回登录，账号头像菜单保留退出。 |

## 11. Component Refactoring Plan

| 处理 | 组件或模块 | 责任与接入位置 |
| --- | --- | --- |
| 保留 | `api.ts`、`knowledge-api.ts`、`memory-api.ts`、`runtime-limits.ts`、`ag-ui.ts`、`run-diagnostics.ts` | 各自继续拥有 HTTP、协议解析、游标恢复、诊断合并与轮询。只有实际接入历史分页或补齐响应类型时才扩展相应导出。 |
| 保留 | `MessageContent`、`StreamingMessage`、`ChatAttachments`、`MessageFiles`、`ArtifactPreview`、`ToolResultPreview`、知识引用与记忆证据组件 | Playground、工作区和 Trace 共用消息、预览、下载和证据定位。主题通过样式变量传入，授权读取仍在原组件边界。 |
| 保留并优化入口 | `PromptHistory`、`AgentShares`、`McpConnectionPicker`、`AgentToolUpgrades`、`McpConnectionSync`、`RunApproval` | Studio 直接承载历史比较面板，详情继续承载共享和绑定升级。审批选择、快照比对、版本提交仍由各业务组件负责。 |
| 优化 | `Shell`、`Navigation`、`PageHeader`、`ResourceCollection`、`ResourceCard` | 统一主题、路由高亮和焦点管理。页头说明按需显示。集合支持本地数组及受控的服务端分页，总量与当前行数各自传入。手机摘要和桌面列复用同一权限及操作配置。 |
| 优化 | Agent 状态、`RunStateLabel`、`RunDiagnosticStatus`、`ToolCallabilityTag` | Agent 显示启停和归属，Run 用业务状态与诊断阶段，工具用服务端可调用性及原因。状态的文字、图标、颜色供目录、页头和详情复用。 |
| 新增展示组件 | 模型选择器 | Studio 传入 `AgentModelOption`，会话切换传入 `SessionModelOption`，工作区采用线程可用选项。选择器只渲染受控值、禁用原因和缺失旧值，父级保有查询、校验和提交版本。 |
| 优化并新增章节容器 | `AgentEditor` → Studio 配置面板 | 将当前的初值、校验与脏字段提交逻辑从 Drawer 布局中移出。章节导航只改变可见字段，摘要只读同一份草稿。跨章节错误可定位到具体表单控件。 |
| 优化 | `Sessions`、`Conversation`、`WorkspaceModelReply`、`MessageActions` | 独立会话由路由挂载 `Sessions`，工作区成员任务向同一组件传入 `task`，普通模型使用 `WorkspaceModelReply`。复用消息列表、输入区外观、附件和运行侧栏。发送、轮次调度和审批恢复保留在各自页面。复制、分支和追踪动作按数据可用性出现。 |
| 优化并复用 | 工具调用详情、Token 用量 | 从 `RunCalls` 与 `RunActivity` 复用一次调用的身份、类型、状态和耗时呈现，用 `RunToolResults` 打开结果。由 `RunMetrics`、`SessionMetrics`、`ContextBudgetNotice` 复用数值格式，同时标明本轮／全会话、报告值／估算值、缺失值和币种。 |
| 新增展示组件 | 执行时间线、Trace 树及详情 | 页面把公开事件、调用和明确的工作区成员关系映射成带来源和稳定 ID 的条目。树、时间线与详情共享选中项。仅详情展开后加载获授权的调用、证据或产物，空详情明确显示缺少哪项记录。 |

**订阅归属。** 代码中的 `observeProcess` 被 `Sessions`、`WorkspaceModelReply` 和 `HistoricalRunActivity` 调用。嵌入式调试侧栏消费所属会话已经归并的结果。直接访问 Trace 时，由 Trace 页面为该业务 Run 接管观察，离开后清理。历史回放在展开时启动。同一个 Run 的树节点、调用行、Token 和预览均从上层读状态。组件卸载仅清理请求、订阅和计时器。

**重复实现。** `Sessions` 和 `WorkspaceChat.Conversation` 各自维护输入法提交、滚动跟随和发送中状态，可共用输入控件及滚动判定，再由页面注入提交动作。`Agents` 自行组合筛选、桌面表格和手机卡片，Tools／Skills 已有 `ResourceCollection`。先让这个集合接收服务端 total 和页码，再迁入 Agent 目录，避免对服务端分页结果二次切页。

实现依据见 [Agent 保存逻辑](web/src/Agents.tsx#L209)、[会话与成员任务](web/src/Sessions.tsx#L116)、[模型直答](web/src/components/WorkspaceModelReply.tsx)、[共享观察函数](web/src/ag-ui.ts#L84)、[调用明细](web/src/components/RunCalls.tsx) 和 [用量与指令快照](web/src/components/RunMetrics.tsx)。

## 12. API Compatibility Strategy

| 契约 | 实施约束与核查方法 |
| --- | --- |
| 请求、登录、撤权 | 通过原有 `request`、`authorizedFetch` 及上传／下载函数处理 JSON 信封、状态码、multipart、Blob 和 SSE。尊重单次合并刷新、会话代次、401 退出。403 或表示对象不可访问的 404 清除对应对象、快照和预览。网络中断可保留同一用户最后一次成功读取的内容，并标记时间。 |
| 自有、共享与管理员 | 本人 Agent 使用 `Agent`。共享使用 `SharedAgent` 的 id、owner、名称、描述、图标、欢迎语和启停，使用权由共享详情验证。系统指令、配置版本与资源绑定仅在获授权视图读取。知识库 owner、Skill 的 `readonly`、MCP 的 `can_edit/allow_credentials`、三个管理页的角色均分别判断。直接输入新 URL 和页内跳转执行相同检查。 |
| 更新与冲突 | 对已有 Agent 只提交变化字段和 `expected_version`。区分省略字段、显式清空、空数组与零值。会话、线程和 MCP 的版本，知识库／文档与记忆的 revision 或 version，Skill 草稿和评审报告的版本均沿用各自接口。409 刷新该对象、保留用户输入，并提示核对冲突字段。 |
| 操作身份与重试 | 重试同一次消息保留原 `RunAgentInput`、消息 ID 和协议 runId，工作区 dispatch 保留 `request_id`。分支复用 `branch_id`。MCP 同步与绑定升级沿用 `request_id + expected_version + preview_hash` 和逐项选择，条件变化时重做预览。对于缺少幂等标识的创建／删除，响应不确定时先重读对象或列表，再决定下一步。 |
| 新消息、审批和回放 | 新 Agent 消息携 `expected_session_version`，只发送该次所需消息。按 `X-Y-Point-Run-ID` 关联业务 Run，按 `X-Y-Point-After` 恢复，直接消费 POST SSE。断线由 `observeProcess` 按 `after/through` 分页读快照、取得 stream ticket 后续订，重复帧去重、缺帧重新同步。业务 Run 的 `event_seq` 用于状态新旧判定，与投影帧游标各自比较。 |
| 审批恢复与工作区 | Agent 审批携带该会话完整协议历史及 `resume` 数组。每项按 `interruptId` 对应审批，提交 `status`、`payload`。相同决定重试复用同一次协议输入。业务 Run 延续，新协议 attempt 单列。工作区指定成员走线程 AG-UI，自动／协作走 dispatch，普通模型的审批用 `W/runs/{runId}/approval`。切页、轮询或查看 Trace 只能读取状态。 |
| 旧记录与分页 | 服务端 `RunOut.agent_id/session_id` 可空，而当前 TS `SessionRun` 将它们声明为必填非空。通用 Trace 对齐服务端读取类型，单 Agent 路径先收窄再构造链接。缺少诊断、指令版本、时间或 Token 的旧记录保留未知态。为历史翻页可向 `listSessionRuns` 追加可选参数，原有两参调用继续发出 `page=1&page_size=20`。保留现有页码、工作区 offset 与轮次游标的不同语义。 |
| 文件与证据 | 保留 `artifact_ids`、`context_artifact_ids` 和会话附件预检。每次预览／下载重新授权，工具结果同时校验 `expected_sha256`、响应摘要和 offset。Skill 使用校验返回的 revision 调用发布，内容哈希用于识别草稿和发布版本。知识库引用沿用原分块与索引版本。文件替换或撤权时清空旧预览。 |
| 入口与隔离 | 旧会话、主对话、Skill、知识库等地址仍由原路由方案解析。旧页面的按钮逐项改到新视图，URL 参数只携对象身份和视图选择。返回恢复原分页、归档筛选和所选 Run，切换账号时清理前一账号的会话状态。 |

实现时用浏览器网络记录比对路由切换前后的 HTTP 方法、路径、请求体、版本、授权结果和请求次数。会话统计读取第 10 节列出的接口。Workflow、平台历史和逐次模型调用的兼容接口已实现，契约与验证结果见第 16 节。[兼容新增接口的实施契约](#兼容新增接口的实施契约)

核对入口见 [请求、类型与流响应头](web/src/api.ts)、[提交与审批恢复](web/src/Sessions.tsx#L644)、[线程分发](web/src/WorkspaceChat.tsx#L241)、[快照合并](web/src/run-diagnostics.ts#L6)、[文件结果分页](web/src/components/ToolResultPreview.tsx) 和 [服务端 Run 类型](app/schemas/runs/run.py#L39)。

## 13. Implementation Roadmap

| 顺序 | 可独立验收的交付 | 进入下一步前验证 |
| --- | --- | --- |
| M1 工程审查 | 第 1 至 6 节的工程、功能、页面、API、组件和浏览器基线。 | 以当前路由表、源码和现有测试复核范围，保留已复现的会话测试失败记录。 |
| M2 设计确认 | 第 7 至 15 节的视觉、导航、组件责任、逐页方案和验收方法。 | 请确认 Studio 整页、两类对话入口、按来源显示统计，以及工作区轮次内的只读协作视图。确认后开始 M3。 |
| M3 主题与公共布局组件 | 语义 tokens、AntD 主题、外观偏好、浮层、页头、资源列表与状态组件。用登录与一个已有资源目录验证。 | 切换两种主题、刷新恢复偏好、键盘操作、提交失败和窄屏抽屉均可用。 |
| M4.1 Main Layout → Navigation | 先调整 Shell 尺寸和滚动区域，再替换分组、位置高亮、面包屑、移动导航与返回上下文。新入口随对应页面交付。 | 从全部旧深链登录、刷新和返回。成员／管理员菜单及直达守卫一致。 |
| M4.2 Agent Studio | 目录、轻量详情与 Studio 串通。先迁入原创建／编辑逻辑，再逐节接入模型、指令历史、资源目录、预算和本地摘要。 | 新建、编辑、409、共享只读、启停、撤权旧绑定、工具升级、保存后调试。 |
| M4.3 Playground 与工作区 | 优先解决第 6 节的终态与流片段竞态，再接入会话目录、输入、消息、审批和调试侧栏。用同一批场景覆盖独立会话和嵌入任务。 | 原会话测试通过，流、断线续接、部分输出、模型直答、多 Agent、附件、分支与回跳各有浏览器证据。 |
| M4.4 Execution Trace 与历史 | 先以已知 Run 打通详情，再接事件树、调用与证据、会话翻页和工作区轮次入口。 | 从消息进入并返回、刷新深链、空 Agent 的直答、审批续跑、缺时间／Token 和撤权均符合第 10 节。 |
| M5 其余业务页面 | 先接 Overview 与已有会话统计，再迁移 Tools／MCP、Skills、知识库、模型供应商和个人记忆，最后迁移用户审计、账号设置及 Worker 监控。工作区协作视图复用 M4 的轮次与 Trace。 | 每个资源按第 2、4、10 节核对原操作、权限和接口，对发布、共享、删除等动作逐个验收。 |
| M6 全局验收 | 完成跨页开发者流程、全路由回归、双主题和辅助功能复核，交付按页面归档的截图、问题及复测结果。 | 第 15 节的页面、网络、真实联调和构建条件均有对应记录。 |

每一步围绕一个可交付页面限制改动。发生回归时可恢复该入口与视图，继续使用原来的业务请求和对象地址。保留每一步的截图、网络断言和已知异常，便于定位由哪一步引入变化。

## 14. Risk Assessment

| 风险与影响 | 触发条件 | 控制措施与判定依据 |
| --- | --- | --- |
| 高 · 部分回答丢失 | POST 建立后 `getRun` 先返回终态，线程历史还没有最终正文。现有脚本两次复现。 | 保留同一 Run 已获授权的片段或回放，按最终交付替换。用已有失败用例验证有且仅有一份正文，并在切换会话后隔离迟到结果。 |
| 高 · 重复运行或错误审批 | 重复点击、刷新、审批续跑或切到侧栏时重新生成 ID，或把 attempt 当子 Agent。 | 核对一项用户操作只发生一次业务提交、重试 ID 一致、拒绝／逐项放行范围正确。树中的父子关系必须能追到线程／轮次来源。 |
| 高 · 共享只读信息泄露 | 复用 owner DTO、跨账号保留缓存、撤权后仍能打开已选详情。 | 分别验证成员、拥有者、共享接收方、管理员和撤权。检查网络上未向共享用户读取配置／指令，并清空受限内容、附件预览和导出。 |
| 高 · 保存覆盖旧绑定或并发变更 | 目录报错、已下架模型、旧工具版本、有两个窗口编辑同一对象。 | 保留原值、脏字段提交和版本冲突提示。共享凭据留空与显式清除分别验收，MCP 预览变化后要求重选。 |
| 高 · 调试暴露受限内容 | 将 reasoning 增量、脱敏工具参数或受控错误当普通正文渲染。 | 调试面板仅使用公开阶段、调用记录和已授权结果。逐一检查折叠区、复制、导出与历史回放。历史指令继续走拥有者专用入口。 |
| 中 · 总数或耗时误导 | 将首页当总量，将排队时间记作首次模型调用，将未报告 Token 当 0。 | 指标旁显示范围、窗口、样本或时间来源。未知字段允许为空，缺少父级关系时以单列事件展示。 |
| 中 · 重复请求及页面卡顿 | 同一 Run 同时挂载多个观察者，或为全局概览遍历所有会话。 | 对比打开／关闭检查器时同一 Run 的订阅数，后台页停止可见性轮询。重模块继续按路由加载，对照已有 697.52 kB 主块构建基线检查变化原因。 |
| 中 · 窄屏及暗色操作不可达 | 吸底输入框遮住审批、长 ID 撑破页面、嵌套弹层失焦或使用默认亮色。 | 手机短视口、长字段和软键盘场景实测，检查弹层主题、焦点回到触发按钮及各区域独立滚动。 |

## 15. Acceptance Criteria

**每完成一个核心页面即在真实浏览器验收。** 在 `web/` 运行 `npm run dev` 或复用已启动的 Vite 服务，用仓库已有的 Playwright 脚本和 Chrome 从实际路由进入。桌面 1440×900 与 1280×720、平板 768×1024、手机 375×812，并用 390×664 复核短屏。覆盖浅色／深色、键盘、悬停、按下、禁用、弹层焦点和关闭返回。检查布局、表单、控制台、网络顺序和重复请求，留存含路由、尺寸、主题与场景的截图，修复后重复该场景。

| 页面 | 必须当场跑通的操作 | 通过条件／已有回归入口 |
| --- | --- | --- |
| Main Layout、导航与登录 | 登录前打开详情，完成校验和登录，切换用户角色、收起导航、手机打开与关闭 Drawer，使用前进／后退，改密后重新登录。 | URL、焦点和对象一致，成员直达管理地址受控，失效内容清理。复用 `verify:agents`、`verify:http`，补测新入口、主题持久化和登录错误。 |
| Agent Studio | 创建并保存，跨章节修改指令和预算，制造版本冲突，保留失权资源，再由已保存版本进入调试。用共享账号打开只读详情和 Studio 深链。 | 只有一次有效提交，载荷只含改动和规定版本，保存得到的新版本可见，错误能定位，未授权用户看不到配置。复用 `verify:agents`、`verify:callability`、`verify:mcp-sharing`、`verify:mcp-sync`。 |
| Playground 与工作区 | 选择 Agent／会话，输入法组合、换行、Enter、上传与上下文选择、切模型、流式工具调用、逐项审批、取消、刷新与断线恢复。滚动旧消息、派生分支、归档／恢复，工作区运行模型直答和多成员轮次。 | 一次提交，一段可追溯最终回复。打开侧栏不额外订阅。终态先到时仍保留已交付的部分输出，最终历史到达时合并。复用 `verify:sessions`、`verify:ag-ui-submit`、`verify:approvals`、`verify:tool-approvals`、`verify:session-branches`、`verify:partial-output`、`verify:uploads`、`verify:session-models`、`verify:chat`。 |
| 执行历史与 Trace | 选择会话翻页，从消息进入 Run。切换工具、MCP、检索、模型和成员记录。检查脱敏输入、分页产物、未知时间、审批续跑、取消、失败和无权 Run。刷新后回原会话。 | 每个可见节点均有数据来源，缺字段有说明。进入或查看节点的网络记录只有必要读取和流授权，业务执行次数不变。复用 `verify:ag-ui`、`verify:chat-activity`、`verify:calls`、`verify:run-diagnostics`、`verify:session-metrics`、`verify:mcp-results`、`verify:citations`。 |
| Overview 与其余目录 | 验证空、单页和多页会话的统计范围，切换管理员窗口。按第 10 节逐项运行知识库上传／检索／索引、Skill 草稿／发布／恢复、Tool 试运行、MCP 共享／同步、模型验证、记忆更正／清空、用户启停、审计及改密。 | 同一对象在列表、详情和选择器的状态一致。删除前二次确认，失败可重试，长任务可看到阶段或最后更新时间。使用 `verify:knowledge*`、`verify:skills`、`verify:resources`、`verify:mcp*`、`verify:models`、`verify:memories` 等对应脚本，并人工走查账号与管理动作。 |

- **交互和无障碍。** 首载、正常、空、筛空、错误、成功和禁用均可识别。有数据时刷新能持续阅读，撤权后不再显示旧内容。图标有可访问名称，表单错误能通过键盘定位，正常正文对比度目标至少 4.5∶1，关键控件与焦点目标至少 3∶1。移动端可完整操作审批和确认，长表格、代码块只在自身容器内滚动。
- **测试与数据。** 拦截响应适合复现失败、竞态、稀有协议状态。同步修订 `verify-chat` 对四个「待接入」按钮的旧断言，改查复制、真实分支和 Trace。对 `verify-ag-ui`、`verify-chat-activity` 中公开活动与正文分别验收。最终还需在真实测试环境用有权限的账号完成「创建 Agent → 配置资源 → 保存 → 运行 → 授权调用 → 查看结果与追踪 → 返回会话」，以及共享撤销。记录测试方式、观察到的 Run 和实际请求，对照真实数据核算统计。
- **工程与发布。** 在 `web/` 执行 `npm run typecheck`、`npm run build` 和锁定版本的现有 `verify:*` 脚本。每条按名称运行，记录测试失败、修复和复测，新路由添加原有套件覆盖不到的场景。逐条打开第 2 节的旧地址及第 8 节的新地址。核对浏览器的未捕获异常、预期授权／校验错误及各页面的请求次数。

验收入口见 [npm 脚本清单](web/package.json)、[浏览器回归脚本](web/scripts)、[AG-UI 提交回归](web/scripts/verify-ag-ui-submit.mjs)、[消息操作断言](web/scripts/verify-chat.mjs#L83) 和 [部分输出时序用例](web/scripts/verify-sessions.mjs#L150)。

## 16. Implementation and Verification Record

2026 年 12 月 4 日完成 M5 页面改造与 M6 本地回归。M3 的浅色／深色主题、公共页头和集合组件已用于 M4 的核心工作台与 M5 的资源和管理页。Workflow 编辑器与工作区轮次衔接，按发布版本、成员步骤和前序交付呈现执行过程。

| 页面 | 验收记录 |
| --- | --- |
| Shell、登录与外观 | `verify:navigation` 覆盖 19 条路由、旧深链、管理员守卫、目录回跳、键盘和手机导航。`verify:appearance` 覆盖主题偏好、错误恢复和浮层。 |
| Agent Studio、Playground 与 Trace | 跨章节保存、版本冲突、共享只读、流式恢复、审批、分支和追踪由现有浏览器套件覆盖。本地真实数据库验证了从 Studio 保存到 Playground 运行、打开 Trace 和返回会话。 |
| Overview 与资源目录 | Overview 按有权访问的范围显示统计。Tools／MCP、Skills、知识库、模型和个人记忆对应的浏览器回归通过。文档上传版本显示在目录中，已索引版本在加工预览中读取，避免为每行追加请求。 |
| 用户、个人设置与监控 | `verify:accounts` 覆盖用户分页、审计页签、启停确认、创建、重置、字段校验和改密退出。`verify:run-diagnostics` 补测撤权时移除旧数据、结束加载并禁用导出。 |

**真实联调。** Chrome 连接独立 SQLite、真实 API 和 Worker。使用本机 Ollama 的 `llama3.2:1b` 完成 Run `d10d797a-4a0b-453d-ad19-adec999cea06`。另以管理员创建关键词知识库并在 Studio 保存绑定，再以独立成员账号确认共享详情只读，验证 Studio 深链拒绝和共享撤销。连接本地 MCP 服务后，Run `d58a7d4e-8f6e-41d4-b63c-6c5cbf4f49ff` 在浏览器审批前调用 0 次，审批后沿用同一 Run 并执行 1 次。Trace 显示 MCP 调用成功并可返回会话。该次模型正文未逐字复述工具返回值。另一轮同模型回复时未发起工具调用，因此审批验收以实际调用记录为准。

**M6 构建与回归。** `npm run typecheck`、`npm run build` 和 40 个 `verify:*` 入口均通过。HTTP 兼容性检查通过非 localhost 的 HTTP 来源执行。知识库迟到响应测试等待实际请求发出后切换页签，允许请求被中止。Skills 复测等待弹窗关闭和脏状态出现，并核对冲突请求的版本和正文。并行批次出现的 MCP、个人记忆和产物预览超时均在单独复跑通过。该轮构建的入口约 750 kB，触发 Vite 的 500 kB 提示。

**首屏加载优化。** 登录页和已认证工作区按会话状态分别加载，`BrowserRouter` 随工作区加载。入口 JS 降至 435.56 kB，gzip 体积由约 240 kB 降至 141.99 kB，Vite 不再报告超限。Chrome 冷启动登录页共请求 7 个 JS 文件，各文件按 gzip 压缩后合计约 194 kB。浏览器验证了登录及会话恢复后仍能打开原会话深链。分别中断登录页和工作区的模块加载后，均可用 Tab 和 Enter 触发重新加载。浅色登录页和深色工作区的失败截图保存在 `/tmp/yp-bundle-qa-final`。相关实现见 [启动与加载恢复](web/src/App.tsx) 和 [工作区入口](web/src/layout/AppShell.tsx)。

**生产构建回归修复。** Agent Studio 在渲染新章节时同步聚焦标题，避免延迟聚焦让已经打开的知识回答模式下拉框失焦。浏览器覆盖桌面及手机切换章节、选择回答模式并保存。模型目录回归等待发现状态进入加载后检查模型 ID 禁用，并继续验证旧供应商的迟到响应无法覆盖当前候选项。

**优化后的全量复测。** TypeScript 类型检查、生产构建及 40 个 `verify:*` 入口全部通过。34 个脚本运行于 Vite 生产预览，6 个直接导入源码或依赖临时组件测试页的脚本运行于 Vite 开发服务器。此次使用浏览器接口拦截覆盖请求及失败时序，上一轮真实服务联调记录见上文。

**Studio 章节和 Trace 事件定位。** Studio 使用 `section` 恢复章节，表单草稿继续保存在页面中，同页前进和后退可保留未保存输入。校验失败会打开对应章节并聚焦首个错误字段。Trace 使用 `node` 恢复选中事件，并提供复制追踪链接的操作。工作区链接同时保留线程和轮次。手机通过浏览器后退关闭从时间线打开的检查器，直接打开链接时也可关闭检查器并停留在当前 Run。两页沿用既有权限和请求。TypeScript 类型检查、生产构建及 7 组 Chrome 回归通过，覆盖 `agents`、`run-trace`、`navigation`、`mcp-sharing`、`sessions`、`overview` 和 `chat`。本轮回归使用拦截响应，浅色及深色截图保存在 `/tmp/yp-deep-links-preview`。

**资源目录分页与回跳。** Tool 和 Skill 从 URL 恢复筛选和页码，修改筛选后回到第一页。Tool 还记录用户或内置页签，并在从 MCP 连接切回工具列表时恢复原目录。Skill 从工作区返回时恢复原页。知识库沿用服务端分页，翻页保留当前搜索词和权限筛选，并在请求页超出服务器报告的范围时返回最后一页。搜索和权限筛选作用于当前页，目录请求沿用 `page` 和 `page_size`。Skill 桌面表格将描述列设为弹性宽度，以便同时显示状态标签与操作列。

TypeScript 类型检查及生产构建通过。Chrome 生产预览通过 `verify:resources`（101 项断言）、`verify:knowledge`（44 个场景）、`verify:navigation`、`verify:skills`、`verify:mcp`、`verify:mcp-sharing`、`verify:mcp-sync` 和 `verify:callability`。分页验收使用受控响应，覆盖 1280 像素和 375 像素宽的视口、刷新、浏览器前进与后退、详情返回和越界恢复。截图保存在 `/tmp/yp-directory-qa`。

**Playground 与会话目录恢复。** Playground 的 URL 保存 Agent 范围、页码和筛选词。会话目录的 URL 保存归档状态、页码和标题搜索。标题搜索继续使用 300 ms 防抖及现有分页接口。会话列表、详情、面包屑和 Trace 返回入口会恢复目录状态，Trace 返回时还可定位原 Run。直接打开旧的归档会话地址会自动选择「已归档」。新建会话或派生分支会打开未筛选的进行中目录首页。快速切换页签并立即输入时，连续的查询参数更新会依次合并。

TypeScript 类型检查及生产构建通过。Chrome 生产预览通过 `verify:sessions`、`verify:navigation`、`verify:run-trace`、`verify:session-branches`、`verify:approvals`、`verify:chat`、`verify:resources` 和 `verify:knowledge`。受控响应覆盖桌面、平板及手机，验证了归档第二页的刷新与返回、旧深链、越界回退及 Trace 往返。截图保存在 `/tmp/yp-playground-return-qa`。

独立会话按登录账号、Agent 和会话分别保存未发送文本及历史滚动位置。切换会话或返回 Playground 后，页面在会话详情授权通过时恢复文本，在历史就绪后恢复阅读位置。从 Trace 返回时优先定位对应 Run，并恢复草稿。发送成功后清除已提交的草稿。删除会话或观察到撤权时清除草稿和阅读位置。两项状态均保存在当前工作区的内存中，刷新页面或退出账号会清空。浏览器回归覆盖会话之间的隔离、历史请求失败后的重试、视口高度变化、空会话、退出后重新登录及 Trace 定位。

独立会话和工作区复用输入框的 Enter、Shift+Enter、输入法组合和重复按键处理，以及滚动跟随判定。Studio、会话和工作区复用模型选择器的搜索和不可用旧值回显。各入口沿用原有提交、审批及权限校验。Agent 目录使用公共集合组件渲染表格与卡片，继续使用服务端分页。

知识库文档行提供「上传版本」和「已索引版本」。文档列表接口提供当前上传版本。点选「查看版本」或「加工结果」时，前端通过现有加工预览接口核实索引版本，关闭抽屉后在文档行并列显示两者。索引代或上传版本变化时旧版本标签失效，预览返回访问拒绝时清除缓存。首屏请求数量不随文档行数增长。桌面和手机回归覆盖上传 v2 与索引 v1 并列、已索引版本更新、撤权和横向溢出检查。

此轮 `npm run typecheck`、`npm run build` 和 40 个 `verify:*` 入口均通过。Chrome 生产预览覆盖 33 个入口，6 个源码测试使用 Vite 开发服务，HTTP 兼容性测试使用非 localhost 的 HTTP 来源。业务回归使用拦截响应，真实服务联调见本节前文。截图和批量回归日志保存在 `/tmp/yp-final-qa`。

**截图。** 本地截图目录为 `/tmp/yp-m5-qa`。真实联调包括 `web-live-studio-1440.png`、`web-live-playground-390.png`、`web-live-trace-1440.png`、`web-live-approval-1280.png` 和 `web-live-mcp-trace-1280.png`。目标部署中的供应商、MCP 网络和数据规模仍需现场验收。

目标环境验收还包括物理手机上的软键盘。自定义 Workflow、平台级执行历史与聚合、Run 逐次模型追踪的实现及验收记录见本节下方。

### 本地数据库规模与真实运行复测

2026 年 12 月 4 日，Chrome 连接迁移到 083 的独立 SQLite、真实 API 和 Vite 生产构建。隔离数据库写入 1,000 个 Agent、236 个会话和 1,250 条历史 Run。总览与数据库记录核对一致，显示 1,250 次会话运行、125,000 个已报告 Token、最近 20 次执行成功率 80%。执行历史第 63 页返回 10 条，打开最早一条 Run 后返回时保留页码。手机尺寸下，会话目录的 211 条进行中会话分为 11 页，末页返回 11 条。

对旧链接 `page=999` 的复测发现页面显示空列表而分页器已高亮第 63 页。执行历史现根据服务端返回总量替换越界页码，保留 Agent 和会话参数。本地真实请求复测自动回到第 63 页并显示 10 条记录。TypeScript 类型检查、生产构建及 `verify:run-trace`、`verify:overview`、`verify:navigation` 通过。

390×664 的 Chrome 视口通过真实 Worker 和 Ollama 完成 Run `98a7a2cc-9548-420e-9307-08a6a49e1877`，验证提交、Trace 终态和返回会话。共享成员可查看 Agent，访问所有者的 Run 时收到了 404。截图和浏览器日志保存在 `/tmp/yp-real-scale-J1bGJw`。目标部署的网络、供应商和数据规模验收仍待执行。

### 兼容新增接口的实施契约

- `GET /runs/{id}/model-calls` 复核运行归属、Agent 授权及工作区来源权限，按尝试起始事件序号分页。每次平台发起的模型请求单独记录，包含摘要和重试。响应仅含模型标识、操作类型、时间、耗时、状态、脱敏错误码及已报告用量。旧运行能读取已有尝试时间，缺失的结果或用量显示未知。已有按模型查询的诊断接口继续返回原口径记录。
- `GET /runs/platform` 仅管理员可读。按创建时间统计最近 24 小时或 7 天，分页按创建时间和 Run ID 倒序，支持状态筛选。各页沿用首次查询的时间上界 `through`，以 Unix 毫秒表示。分页筛选应用于列表，聚合统计覆盖整个时间窗口。成功率以成功、失败及超时作为分母，Token 为已报告用量总和。列表仅提供运维字段，详情入口复用原 Run 所有者权限。
- `/workflows` 提供私有流程目录、草稿保存、发布和执行。流程由 1 至 20 个有序 Agent 步骤组成，每步含成员与任务指令。草稿保存及发布校验预期编辑版本，运行指定当前发布版本。每次运行按请求 UUID 去重，在事务内保存发布快照与工作区轮次，使用正式 Run 派发、权限、预算、审批及前序交付机制。


### Workflow、平台历史及逐次模型追踪验收

- **Workflow。** 工作区新增 `/workflows`、`/workflows/new` 和 `/workflows/:workflowId`。可以选择本人或获共享的 Agent，调整步骤顺序，保存草稿，发布后按固定版本运行。当前实现覆盖 1 至 20 个串行步骤。前序未成功时跳过依赖步骤，工作区显示发布版本、进度、结果及 Trace。发布后编辑草稿不会影响已发布版本。提交时复核 Agent 及模型可用性，创建失败回滚整轮。同一个请求 ID 和载荷返回同一个工作区轮次。
- **平台观测。** 管理员从概览查看最近 24 小时或 7 天的执行次数、成功率、已报告 Token 和最近执行。执行历史的「平台」页签提供状态筛选和服务端分页。成功率分母是窗口内成功、失败及超时的 Run。其他账号的记录只展示 Run ID、状态和时间，详细 Trace 仍按运行所有者和资源权限校验。
- **模型追踪。** 运行所有者可在 Trace 的「模型调用」中分页查看对话与摘要请求。连接重试有独立的状态和时间，已报告用量随对应请求返回。历史尝试缺少的结果和用量显示未知。按模型查询的管理员诊断继续使用原接口和统计口径。
- **迁移与接口。** 独立 SQLite 已用 083 数据升级到 084。迁移创建 Workflow 草稿表，并为平台时间排序添加索引。后端 44 项定向回归通过，另跑了 28 项涉及模型连接重试和运行诊断的定向用例，两批存在交集。已保存的 Postman 集合在同一真实本地 API 上通过 5 个请求及 5 项断言。集合需要管理员兼 Run 所有者的短期令牌、普通成员短期令牌、Workflow ID 和有逐次模型记录的 Run ID。[定向回归](tests/test_workflow_observability.py) · [Postman 集合](postman/collections/frontend-runtime)
- **实际浏览器。** Chrome 连接隔离 SQLite、真实 API、Worker 和 Ollama `llama3.2:1b`。平台历史实测第 63 页，聚合结果与数据库记录核对一致。Workflow 运行复用了发布 v1，草稿 v2 的改动未进入执行。主对话 `abec0e29-514b-5c4a-b451-2cc0a5e0d288` 的两个步骤均完成，第二步按要求复用了第一步的输出。第二个 Run `dab766e8-23a1-46a8-bd9b-aecdb2562a9a` 显示单次成功请求，耗时 97 毫秒，输入 397、输出 4，总计 401 Token。普通成员访问管理员平台接口返回 403，访问他人 Workflow 及 Run 返回 404。
- **构建与截图。** TypeScript 类型检查、Vite 生产构建和 Chrome 的 `verify:navigation`、`verify:overview`、`verify:run-trace`、`verify:chat` 通过。导航覆盖 22 条地址。新增流程在桌面浅色及 390×664 深色视口通过实际浏览器操作，没有页面横向溢出。截图和请求日志保存在 `/tmp/yp-workflow-redesign-cRkUJt`。

### PostgreSQL 部署前复测

独立 PostgreSQL 16 实例从 083 升级至 084，迁移保留 1,250 条既有 Run 并创建平台历史排序索引。经真实 API 和 Vite 生产预览，Chrome 验证概览显示 1,250 次执行、125,000 个已报告 Token 及 80% 成功率，执行历史第 63 页显示最后 10 条记录，失败筛选显示 250 条。

使用同一 PostgreSQL 实例作为业务库及检查点存储，由真实 Worker 和本地 Ollama 执行两步 Workflow。草稿修改未进入已发布 v1，第二步复用了第一步输出，Trace 显示该请求成功、耗时 79 毫秒及 398 Token。普通成员看不到平台历史页签，直达他人的 Workflow 和 Run 返回 404。截图及日志保存在 `/tmp/yp-postgres-redesign-m2V1WP`，临时服务和测试凭据已清理。

### 待现场验收

本机 Docker 部署可在 Chrome 打开登录页，数据库仍在 083。当前尚缺运行改版的目标部署入口和物理手机实测条件。

| 项目 | 所需条件 | 通过标准 |
| --- | --- | --- |
| 模型供应商 | 目标部署已配置的测试模型和可运行的测试账号 | 从 Studio 保存到 Playground 提交并收到流式回复，核对最终状态、逐次模型调用及已报告的 Token。 |
| MCP 网络 | 目标部署内可调用的测试连接及只读工具 | 同步工具目录，按既有权限发起调用并完成审批，在 Trace 核对工具结果与终态。 |
| 实际数据规模 | 可读取目标规模历史的测试账号及可核对的聚合口径 | 核对总量、成功率和 Token，验证历史末页、状态筛选、Trace 往返及实际请求耗时。 |
| 手机软键盘 | 可打开待验收版本的物理手机和浏览器 | 在 Playground 聚焦、多行输入、提交和收起软键盘，确认输入区及发送控件可达，历史阅读位置和未发送草稿按预期恢复。 |
