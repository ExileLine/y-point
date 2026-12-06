# Y-Point 业界对标分析

> 基线：`main@d6defe8`（2026-12-04，工作区干净）。分析对象为工程代码、README 及其链接文档、四份计划/TODO 文档、依赖与目录结构。
> 方法：按模块做只读盘点（运行时、身份与模型、Tool/MCP/Skill、知识库与记忆、工作区/Workflow/前端、计划文档），对每条“偏差/风险”结论回到源码抽查（抽查清单见附录 A）。
> 行号允许 ±2 行误差；“业界做法”只写有把握的公开能力，不确定的数值不写。
> `codex-analyze.md` 的功能表基线是 `b7b64dd`（12-03），其中 Workflow 等结论已过期；本文不沿用其结论，只在附录 C 列出差异。
>
> **状态：已冻结的基线快照（2026-12-05）。** 本文只记录 `main@d6defe8` 时的对标结论，不随后续实施更新。执行依据、优先级和进度统一以 [`claude-optimization-plan.md`](claude-optimization-plan.md) 为准：§6.2 的差距项见清单 §12.6，§6.3 的可接受偏差见清单 §12.8，§7 的信息不足见清单 §12.7。需要重新评估对齐度时，另外生成新的快照。

---

## 1. 项目判断

### 1.1 是什么

**可自托管的 AI Agent 运行平台**（README.md:7-9）：Agent 配置（Studio）→ 调试（Playground）→ 多 Agent 协作（工作区对话）→ 串行 Workflow → 执行追踪（Execution Trace）。核心闭环是“浏览器经 AG-UI 1.0 提交 → API 写库排队 → 独立 Worker 领取并驱动 DeepAgents/LangGraph → 事件入库 → SSE/快照回放”（docs/architecture.md:11-13）。

### 1.2 技术栈（依据 `pyproject.toml`、`web/package.json`、`docker-compose.yml`）

| 层 | 选型 |
| --- | --- |
| 后端 | Python 3.12、FastAPI、SQLAlchemy 2 async、Alembic（85 个迁移，`migrations/versions`）、Pydantic Settings |
| Agent 运行时 | `deepagents==0.7.29`、LangGraph（检查点 SQLite / PostgreSQL）、LangChain 各供应商集成（OpenAI、Anthropic、Google GenAI、AWS） |
| 协议 | `ag-ui-protocol==1.0.0`（服务端）、`@ag-ui/core 1.0.4`（前端）、`mcp>=1.30`（Streamable HTTP + 受控 stdio） |
| 数据 | 业务库 SQLite / PostgreSQL / MySQL 三选一；文件本地目录或 S3；Redis 仅可选缓存 |
| 文档处理 | pdfplumber、pypdfium2、python-docx/pptx、openpyxl、docxtpl、bleach；OCR 用系统 Tesseract（Dockerfile:31-39，不在 Python 依赖中） |
| 前端 | React 18、TypeScript 5.8、Ant Design 5、Vite 6、react-markdown、zod；无全局状态库，无单测框架，43 个 Playwright `verify:*` 脚本 |
| 部署 | Docker Compose（postgres:16、redis、migrate、api、worker、nginx），可选沙箱 overlay 挂载宿主 Docker socket；自研 `yp` CLI（`ypoint_cli/`） |

### 1.3 定位与目标用户

- **定位**：可信单机或小团队的自托管 Agent 工作台，“自行部署不等于离线”（README.md:147-151）。
- **用户**：管理员（账号、供应商、模型）；Agent 所有者（提示词、知识、Skill、Tool，并按人共享）；业务用户（对话、报表、取文件）。试点场景是部门销售报表与财务对账（y-point-workspace-chat-plan.md:5-13）。
- **明确非目标**（y-point-agent-platform-iteration-plan.md:19-28）：
  - 首期不做组织/租户模型；
  - 不自动重排失败的 Run；
  - 保持单机脚本执行；
  - 队列先用数据库，有容量证据再上 Redis/Celery；
  - IT-07 首期不做 cron/webhook（:258）。
- **成熟度**：
  - 首个提交 2026-10-19，共 96 个提交（约 6.5 周）；
  - 117 个后端测试文件，43 个前端 E2E 脚本；
  - 计划文档反复写明“目标环境/现场验收未做”，例如 frontend-redesign-plan.md:432-441 和 iteration-plan 各 IT 行。

### 1.4 文档可信度提示

- **私有 TODO 被 Git 忽略**：`y-point-server-todo.md`、`y-point-web-todo.md`、`y-point-dev.txt` 被 `.gitignore:233-236` 忽略，只存在于本机。公开文档里指向它们的链接（如 iteration-plan:6）对外是死链。
- **两份计划早于最近两个提交**：
  - iteration-plan:47/292-293 仍把“整轮共享预算”“通用 Workflow”列为待办，但它们已在 `99c8a7b`（迁移 083）和 `725b478`（迁移 084）落地；
  - y-point-server-todo.md:819-834 的里程碑表（11-13 复核）与同文件顶部的状态矛盾。
- **引用文件不存在**：`agent-os-gap.md`（iteration-plan:5）和 IT-07 “自动化方案 A～E”所引的文件在仓库中都找不到。
- **README 存在状态拔高风险**：README 把工作区整轮预算和 Workflow 写成已交付能力，但按计划文档自己的规则（iteration-plan:13/15），目标环境验收前不应勾选。

---

## 2. 已实现功能清单（按模块）

状态取值：**完整**＝主路径代码、校验和测试齐全；**部分**＝主路径可用，但有明显未覆盖的分支或规模/能力上限；**占位**＝依赖、骨架或文档存在，但没有可用的业务路径。

### 2.1 身份、授权与审计

| 功能 | 位置 | 状态 |
| --- | --- | --- |
| bcrypt 密码哈希；12–72 字节，须含大写、小写和数字 | app/core/password.py:9-18；app/core/security.py:37-46 | 完整 |
| 登录与失败锁定（按账号和 IP，15 分钟内 5 次） | app/api/v1/auth.py:77-110；app/services/identity.py:54-91 | 完整 |
| HS256 访问令牌（API 7 天，浏览器 15 分钟）；每次请求查库校验会话和 token_version | security.py:24-25, 55-70, 97-144 | 完整 |
| API 刷新令牌原子轮换（CAS） | auth.py:140-170 | 完整 |
| 浏览器 HttpOnly、SameSite=Strict 刷新 Cookie，同源校验 | auth.py:41-50, 113-137 | 部分（Cookie 不轮换） |
| SSE 短期票据（5 分钟，绑定单个 Run 路径） | security.py:73-176；app/api/v1/runs.py:275-294 | 完整 |
| 改密、重置、角色或状态变更时吊销全部会话 | auth.py:213-214；app/api/v1/users.py:123-140 | 完整 |
| admin/user 两级角色，禁止移除最后一名管理员 | app/core/enums.py:278-282；users.py:117-122 | 部分 |
| Agent 按用户只读共享，撤权时取消运行中的 Run | app/api/v1/agents.py:185-295；app/services/agent_access.py:15-24 | 完整 |
| 审计事件（65 类动作） | identity.py:25-34；users.py:33-38 | 部分（字段少、无过滤） |
| 管理员用户管理，个人改密 | users.py:50-143；web/src/Users.tsx、AccountSettings.tsx | 完整 |

### 2.2 模型与供应商

| 功能 | 位置 | 状态 |
| --- | --- | --- |
| 7 类供应商：OpenAI、兼容 OpenAI 协议的服务、Ollama、Azure、Anthropic、Gemini、Bedrock | app/api/v1/providers.py:27-74；app/services/model_adapter.py:55-172 | 完整 |
| 凭据 Fernet 加密，响应只返回布尔标志 | app/services/provider_credentials.py:14-54；app/schemas/provider.py:76-90 | 完整（单密钥） |
| 实测能力探测：文本、嵌入、视觉、工具、流式、结构化输出、推理摘要 | app/services/capability_probe.py:192 起 | 完整 |
| 上游 401/403/404 时自动下架模型 | app/services/model_availability.py:22-43 | 完整 |
| 每次调用记录 tokens、延迟和估算成本 | app/models/model_call_record.py:22-35 | 完整 |
| 嵌入模型（OpenAI、兼容协议、Azure、Ollama） | app/services/embedding_adapter.py:50-195 | 部分 |
| 首数据前连接重试、供应商冷却熔断 | app/services/model_connection_retry.py:59-136；provider_retry_cooldown.py:31-65 | 部分（只识别 OpenAI/Anthropic 异常） |
| 提示词版本、diff、两样本 A/B | app/services/prompt_history.py:18-56；app/api/v1/prompt_history.py:55-181 | 部分 |

### 2.3 Run 运行时、协议与审批

| 功能 | 位置 | 状态 |
| --- | --- | --- |
| 数据库队列，CAS 领取，30 s 租约，5 s 续租 | app/services/run_dispatcher.py:56-123；run_manager.py:434-584；run_executor.py:899 | 完整 |
| 幂等提交（`owner_id + request_key` 唯一，配置比对）；每个线程同时只有一个活动 Run | run_manager.py:164-196；app/models/agent_run.py:22 | 完整 |
| 状态机、取消、级联取消后继步骤 | run_manager.py:79-85, 506-513, 1136-1157 | 完整 |
| 单次工具超时、排队超时、步数上限、调用/Token/成本预算 | run_executor.py:376, 641；call_timeouts.py:9；run_manager.py:280-377 | 完整（默认值见 §5.1） |
| LangGraph 检查点（SQLite/PG），失败轮次按条件回退 | app/services/runtime_checkpoint.py:30-40；run_executor.py:1277-1337；run_recovery.py:34 | 完整 |
| 租约过期后终结；纯文本检查点可补完 | run_manager.py:1165；app/services/run_reconciler.py:44 | 完整 |
| 外部写保护：执行前落库、UNKNOWN 阻止重放、幂等键 | run_executor.py:600-662；user_tools.py:155-164；tool_delivery.py | 完整 |
| HITL 审批：interrupt_on，动作哈希绑定，会话级放行 | run_executor.py:1231-1245；run_manager.py:931-1117；session_approval.py:55-164 | 完整（不支持修改后批准） |
| 长会话摘要、历史卸载与分页回读 | runtime_adapter.py:39-193；conversation_history.py | 完整 |
| AG-UI 1.0 投影；SSE 支持 Last-Event-ID 续传；快照分页 | ag_ui_projection.py:156-312；runs.py:236-417；ag_ui.py:46-207 | 完整 |
| 会话分支，切换模型时文本交接 | session_branches.py:37-72；session_models.py:151 | 完整 |
| 逐次模型尝试事件；平台 24h/7d 统计；Worker 心跳 | run_model_calls.py:17；platform_runs.py:19；worker_monitor.py:25-113 | 完整 |
| Celery 应用 | app/tasks/celery_app.py（`include=[]`，没有任何引用） | **占位（遗留）** |
| APScheduler 定时任务 | app/tasks/scheduler.py；tasks.py 只有演示任务；app/core/lifespan.py:107 初始化被注释 | **占位（遗留）** |

### 2.4 Tool、沙箱、MCP、Skill、文件

| 功能 | 位置 | 状态 |
| --- | --- | --- |
| Docker 脚本沙箱：`--network=none --read-only --cap-drop=ALL`、nobody 用户、pids/内存/CPU/tmpfs 限制、双重超时 | app/services/script_sandbox.py:99-238 | 完整 |
| 依赖准备：白名单代理下载 → sha256 锁定 → 离线安装；镜像按 ID 固定 | tool_environments.py:74-509；sandbox/package_proxy.py | 完整 |
| Tool 定义校验（JSON Schema 2020-12）、版本快照、Run 固定版本 | user_tools.py:107-376；tool_arguments.py:31-56 | 完整 |
| 跨进程工具并发名额（全局、按用户、按 Run） | tool_execution.py:64-129 | 完整 |
| 大结果落私有文件，分页回读 | tool_results.py:62-203 | 完整 |
| MCP Streamable HTTP（官方 SDK）、受控 stdio 容器 | mcp_tools.py:75-257；mcp_stdio.py:58-222 | 完整 |
| MCP 鉴权：none、bearer、api_key、自定义头 | enums.py:28-33；mcp_auth.py:63-141 | 部分（无 OAuth） |
| MCP 出站防 SSRF：私网须登记，解析后固定 IP，禁止重定向 | user_tools.py:70-104；mcp_tools.py:112-186 | 完整 |
| MCP 注解策略、可信只读白名单、审批分层 | mcp_policy.py:33-261 | 完整 |
| MCP 同步差异预览与发布，调用时比对 schema/注解 | mcp_sync.py:72-243；mcp_tools.py:350-365 | 完整 |
| MCP 工具搜索与延迟加载 schema（默认关闭） | mcp_tool_search.py:75-139；config.py:225 | 完整 |
| MCP resources、prompts、sampling、elicitation | — | 未实现 |
| Skill 文本包（SKILL.md frontmatter）、二进制包、草稿/校验/发布、Run 固定版本 | skills.py:32-207；skill_packages.py:42-417；api/v1/skill_packages.py:223-566 | 完整 |
| DOCX 报告模板（沙箱化 Jinja，拒绝宏/OLE） | skill_reports.py:85-432 | 完整 |
| 上传校验、配额（1 GiB/1000 个文件）、30 天保留、可选 ClamAV | artifact_store.py:129-244, 688；config.py:150-154 | 完整 |
| 本地/S3 存储，逐次授权下载，bleach 净化 + iframe 沙箱预览 | private_blob_store.py:19-147；api/v1/artifacts.py:53-254；artifact_preview.py:198-252 | 完整 |
| 生成 md/html/csv/json/docx/xlsx/pptx 等产物，随最终答复发布 | artifact_renderers.py；presentation_artifacts.py；artifact_store.py:458-631 | 完整 |

### 2.5 知识库与个人记忆

| 功能 | 位置 | 状态 |
| --- | --- | --- |
| 10 种格式解析，子进程资源限制 | knowledge_parser.py:50-354；knowledge_pdf.py；knowledge_tables.py；knowledge_html.py；knowledge_slides.py；knowledge_config.py | 完整 |
| PDF 原生版面 + Tesseract OCR 置信度门槛 | knowledge_pdf.py:109-349 | 完整 |
| 字符分块（默认 800/100），结构感知，表格整块 | knowledge_parser.py:124-242 | 完整 |
| 可选的 LLM 检索解释（contextual retrieval） | knowledge_enrichment.py:184-270 | 完整 |
| 向量存 JSON 列，Python 精确点积（≤16000 条）；pgvector 走运行时 cast | knowledge_backend.py:115-166；models/knowledge.py:146 | 部分 |
| 关键词检索（FTS5/tsvector/FULLTEXT + 中文 bigram） | knowledge_backend.py:19-113 | 完整 |
| RRF 混合融合；coverage 轻量重排 | knowledge.py:312-424 | 部分（无模型重排） |
| 索引代际 CAS、原子发布、任务租约/取消/重试 | knowledge.py:109-177；knowledge_jobs.py:64-534 | 完整 |
| 旧 READY 代清理 | knowledge_backend.py:63-72（注释写明不自动淘汰） | **未实现** |
| 检索前后多次复核权限，撤权时取消 Run | knowledge.py:45-68, 233-261, 327-370 | 完整 |
| 固定引用 ID；仅知识库模式下服务端校验引用并用原文重建答案 | knowledge.py:264-309；knowledge_policy.py:25-164 | 完整 |
| 检索审计（只存哈希和引用） | models/knowledge.py:239-256；knowledge.py:400-418 | 完整 |
| 记忆：开关默认关、作用域、编辑历史、TTL、彻底清除 | personal_memory.py:87-353；api/v1/memories.py:30-118 | 完整 |
| 记忆异步提炼（只看单条用户消息，≤3 条，原句证据） | memory_extraction.py:154-307 | 部分 |
| 记忆检索工具 + 自动注入（≤2 条，标注为不可执行的用户资料） | memory_retrieval.py:178-478 | 完整 |
| 检索评测 | tests/fixtures/m6_retrieval.json（6 题）、m64_format_retrieval.json（8 例） | 部分 |

### 2.6 工作区多 Agent 与 Workflow

| 功能 | 位置 | 状态 |
| --- | --- | --- |
| 目录查询（正则 + LLM 标志，不建 Run） | workspace_routing.py:31-109；workspace_chat.py:628-647 | 完整 |
| `@名称` 精确指派 | workspace_routing.py:112-128 | 完整 |
| LLM 结构化路由：每批 24 个候选，最多 3 批并行，阶段拆分 + 淘汰赛，校验后纠正一次 | workspace_routing.py:38-342 | 完整 |
| 无匹配时回退到普通模型对话 | workspace_chat.py:888-892, 947-970 | 完整 |
| 分工执行：全并行或单链；同轮并行上限 2（硬编码） | workspace_chat.py:864-936；run_manager.py:51, 517-560 | 部分（无 DAG） |
| 前序交付交接，传递式权限复核 | workspace_handoff.py:36-188；run_executor.py:1038-1046 | 完整 |
| 汇总：LLM 挑选 ≤8 条原文摘录 + 程序对账 | workspace_coordination.py:41-47, 289-496 | 部分 |
| 补证试点：仅两名成员时，每轮补证和复核各一次 | workspace_coordination.py:137-254 | 部分（试点） |
| 整轮预算（原子预留，无结算） | workspace_budget.py:22-96 | 部分 |
| 继续执行（复用已完成步骤，有未知写入时阻断） | workspace_continuation.py:21-61；workspace_chat.py:650-790 | 完整 |
| 线程增删改、20 轮分页快照、`unchanged` 短路 | workspace_chat.py:178-490 | 完整 |
| Workflow：1–20 个串行 Agent 步骤，草稿乐观锁，发布，按请求 ID 幂等执行 | app/api/v1/workflows.py:37-299；models/workflow.py:16-32 | 部分 |
| Workflow 删除、版本历史、运行列表、触发器、条件/循环/变量节点 | — | 未实现 |

### 2.7 前端与部署

| 功能 | 位置 | 状态 |
| --- | --- | --- |
| 路由配置驱动导航，全部页面懒加载 | web/src/layout/app-routes.tsx:8-148；App.tsx | 完整 |
| 访问令牌只放内存，刷新令牌在 HttpOnly Cookie，并发刷新去重 | web/src/api.ts:132-232 | 完整 |
| AG-UI POST 流 + 快照/EventSource 恢复，zod 校验，序号缺口时重同步 | web/src/ag-ui.ts:27-206；api.ts:633-647 | 完整 |
| 各工作页：Agent 目录、Studio、Playground、会话、工作区、Workflow、Trace、概览、知识库、Tools/MCP、Skills、模型、记忆、用户 | web/src/*.tsx | 完整（工作区和 Trace 靠轮询） |
| Markdown 安全（不开 rehype-raw，没有 dangerouslySetInnerHTML） | components/MessageContent.tsx:42-71 | 完整 |
| 主题：跟随系统、浅色、深色 | ThemeProvider.tsx:8-159 | 完整 |
| 国际化 | —（中文硬编码，AntD 未设 locale） | 未实现 |
| Compose 加固：只读根文件系统、cap_drop、非 root、健康检查、DB 只绑定 127.0.0.1 | docker-compose.yml；Dockerfile | 完整 |
| 迁移 job；启动时结构检查 | migrations/env.py；app/db/session.py:38-49 | 完整 |
| `yp` CLI：dev、deploy、init、compose、sandbox-images、verify-deployment | ypoint_cli/main.py:35-93 | 完整 |
| 备份与恢复 | 仅文档 docs/deployment.md:248-257 | 占位（文档） |

---

## 3. 对标对象与选择理由

| 对标对象 | 选它的理由 | 主要对比维度 |
| --- | --- | --- |
| **Dify**（开源自托管 LLM 应用平台） | 定位最接近：自托管，覆盖 Agent、知识库、Workflow、工具/插件/MCP、多模型。同时是国内企业自建平台最常见的参照 | 知识库、Workflow 编排、团队与权限、工具生态、观测集成 |
| **LangGraph Platform + LangSmith** | Y-Point 运行时直接基于 DeepAgents/LangGraph。官方平台在同一抽象上提供任务队列、检查点、interrupt、流式和 tracing/eval，是运行时层最直接的基准 | 队列与并发策略、HITL、流式恢复、Assistant 版本、cron、观测与评测 |
| **Open WebUI**（开源自托管对话工作台） | 目标用户都是“团队自建、多模型、带 RAG 和记忆的对话工作台”，在身份集成、按组授权、i18n 上是常见基线 | SSO/LDAP、用户组与模型访问控制、RAG 重排、记忆、多语言 |
| **通用规范与最佳实践** | 安全与协议层没有单一竞品可比 | MCP 规范（Streamable HTTP、OAuth 2.1 授权、工具注解只作提示）、OWASP ASVS/会话管理/安全响应头、OWASP LLM Top 10（LLM01 提示注入、LLM06 过度授权）、容器沙箱实践（gVisor/microVM、独立执行服务） |

不选 n8n/Coze 作主对标：它们以通用自动化或低代码编排为主，Workflow 维度与 Dify 结论一致，不再单列。

---

## 4. 逐项对比（主表）

对齐结论取值：**符合业界**／**缺失**／**实现有偏差**／**过度设计**／**信息不足**。“定位下可接受”写在依据列，不改变结论本身。

| 模块 | 功能 | 实现状态 | 业界做法 | 对齐结论 | 依据 |
| --- | --- | --- | --- | --- | --- |
| 身份 | 密码存储与策略 | 完整 | bcrypt/argon2id；ASVS 建议最短 12 位、校验泄露密码库、不强制组合规则 | 符合业界 | password.py:9-18 用 bcrypt；security.py:37-46 要求 12–72 字节并强制大小写和数字，属于轻微偏差（组合规则），没有泄露密码校验 |
| 身份 | 登录限流与锁定 | 完整 | 按账号和来源限速，渐进延迟；防定向锁定；未知用户也执行等时哈希 | 实现有偏差 | identity.py:54-91 按账号锁 15 分钟，任何人都能锁定已知账号；identity.py:122 用户不存在时直接返回、不跑 bcrypt，存在计时枚举 |
| 身份 | 访问/刷新令牌 | 部分 | 短期访问令牌；刷新令牌每次轮换，检测重放并吊销整个令牌族（OAuth 2.0 安全 BCP / OWASP 会话管理） | 实现有偏差 | auth.py:140-170 的 CAS 轮换失败只回 401，不吊销会话；auth.py:113-123 浏览器 Cookie 的密钥 30 天不变；security.py:24 API 访问令牌有效期 7 天 |
| 身份 | CSRF 与同源 | 完整 | SameSite + Origin/Fetch Metadata 校验 | 符合业界 | auth.py:41-50 校验 `X-YP-Browser`、Origin、Sec-Fetch-Site；缺少 Sec-Fetch-Site 时按同源放行（:48），属已知折中 |
| 身份 | 角色与细粒度授权 | 部分 | Dify：工作空间成员分 owner/admin/editor/member；Open WebUI：用户组 + 按组控制模型、知识、工具 | 缺失 | enums.py:278-282 只有 admin/user；agent_access.py:15-24 只能逐人共享；models.py:127-154 所有用户可用全部已启用模型 |
| 身份 | 多租户/工作空间 | 无 | Dify 以 workspace 为租户边界 | 缺失 | 全局用户池，grep `tenant\|organization\|org_id` 无业务命中；iteration-plan:19-28 明确首期不做，定位下可接受 |
| 身份 | SSO/OIDC/LDAP、MFA | 无 | Open WebUI 原生支持 OIDC/LDAP；企业自托管普遍要求 SSO | 缺失 | grep `oidc\|saml\|ldap\|totp\|mfa` 无命中 |
| 身份 | 程序化访问（API Key/PAT） | 无 | Dify 每个应用一个 API Key；LangGraph Platform 用 API Key | 缺失 | 只能用账号密码换 7 天 Bearer 令牌（security.py:24）；grep `api_token\|personal.access` 无命中 |
| 身份 | 审计日志 | 部分 | 记录 who/what/when/where：IP、请求 ID、资源类型、变更前后；支持查询与留存 | 实现有偏差 | identity.py:25-34 不存 IP/request_id/资源类型；users.py:33-38 只能取最近 ≤200 条，没有过滤；Workflow 写操作没有审计事件（workflows.py 中无 `audit(` 调用） |
| 安全 | 凭据加密 | 完整（单密钥） | 信封加密或 KMS，支持主密钥轮换（如 MultiFernet） | 实现有偏差 | provider_credentials.py:14-54 只用一把 `CREDENTIAL_ENCRYPTION_KEY`；grep `MultiFernet\|rotate_key` 无命中；密钥丢失后全部凭据不可解密 |
| 安全 | HTTP 安全响应头 | 部分 | CSP、HSTS、frame-ancestors、nosniff、Referrer-Policy | 实现有偏差 | deploy/nginx/locations.conf:4-5 在 server 级设置 nosniff/Referrer-Policy，但 `location /assets/`（:30-33）和 `location /`（:34-37）各自有 `add_header`，按 Nginx 继承规则 SPA 页面和静态资源**拿不到**这两个头；全仓 grep 不到 CSP/HSTS/X-Frame-Options |
| 安全 | 安全默认值 | 部分 | 默认安全，生产差异显式开启 | 实现有偏差 | config.py:102-117 默认 `DEBUG=True`、`DOCS_ENABLE=True`、`ALLOW_ORIGINS=["*"]`，只靠容器 preflight（deploy/preflight.py:32-39）纠正；lifespan.py:98 只检查 SECRET_KEY |
| 安全 | 被跟踪的环境文件 | — | 仓库只放 `.env.example` | 实现有偏差 | `.env.development` 被 Git 跟踪，其中 SECRET_KEY 为 44 字符非占位值（本文未输出值）；lifespan.py:98 只拦截长度 <32 和两个示例值，所以这把密钥能通过启动校验 |
| 模型 | 多供应商接入 | 完整 | Dify/LiteLLM 覆盖数十家；主流至少含 OpenAI、Anthropic、Gemini、Bedrock、Azure、Ollama | 符合业界 | providers.py:27-74；model_adapter.py:55-172 |
| 模型 | 能力探测 | 完整 | 多数平台依赖供应商声明的能力表 | 符合业界 | capability_probe.py:192 起实测 tools/vision/structured_output 等，连接变更后重置（providers.py:180-185），比常规做法更严格 |
| 模型 | 嵌入供应商 | 部分 | Dify/Open WebUI 支持 Cohere、Jina、Bedrock、Gemini 等嵌入 | 缺失 | embedding_adapter.py:61 只支持 OpenAI、兼容协议、Azure、Ollama；Gemini/Bedrock 能做聊天但不能做嵌入 |
| 模型 | 用量与成本记录 | 完整 | 按调用记录 tokens、成本；可按用户/应用汇总 | 符合业界 | model_call_record.py:22-35；成本按管理员录入的单价估算 |
| 模型 | 按用户/模型的配额与限速 | 无 | LiteLLM 虚拟 Key 预算与 RPM/TPM；Open WebUI 按组限定可用模型 | 缺失 | grep `rate_limit\|slowapi` 只命中上游 429 分类；限制只在 Run/轮次预算层（agent_config.py:68-71） |
| 模型 | 重试、熔断与降级 | 部分 | 指数退避 + 熔断 + 跨模型 fallback（LangChain `with_fallbacks`、LiteLLM router） | 实现有偏差 | model_connection_retry.py:59-77 只识别 OpenAI/Anthropic SDK 异常，Gemini/Bedrock/Ollama 的瞬时错误不会重试；grep `with_fallbacks\|fallback_model` 无命中 |
| 模型 | 提示词版本 | 完整 | LangSmith Prompt Hub、Dify 应用版本 | 符合业界 | prompt_history.py:18-56 不可变版本 + sha256 + diff |
| 模型 | 提示词/Agent 评测 | 部分 | LangSmith 数据集 + 评估器 + 在线评估 | 缺失 | api/v1/prompt_history.py 只支持 ≤2 个样本、`expected_contains` 子串检查，没有数据集或指标 |
| Agent | 配置版本与发布 | 部分 | LangGraph Assistants 版本化；Dify 应用有发布与历史回滚 | 实现有偏差 | agents.py:297-405 只有乐观锁 `version`，没有草稿/发布/历史；Run 提交时有配置快照（run_manager.py:164-196），这一点是对齐的 |
| 运行时 | 任务队列与领取 | 完整 | PG 队列惯例是 `FOR UPDATE SKIP LOCKED` + 状态索引；LangGraph Platform 用 PG + Redis 通知 | 实现有偏差 | run_dispatcher.py:56-123 先扫队首再 CAS，多 Worker 会争抢同一行；agent_run.py:24-36 没有 `state`/`lease_expires_at` 索引；每 2 s 轮询。单 Worker 规模下可接受 |
| 运行时 | 提交幂等与同线程并发 | 完整 | LangGraph 提供 reject/enqueue/interrupt/rollback 四种 double-texting 策略 | 符合业界 | agent_run.py:22 唯一键 + run_manager.py:164-196 比对配置；`active_thread_id` 唯一，相当于固定为 reject 策略 |
| 运行时 | 状态机与取消 | 完整 | 明确终态，取消可传播 | 符合业界 | run_manager.py:79-85, 1136-1157；取消最多延迟 5 s（watcher 轮询周期） |
| 运行时 | 默认运行上限 | 完整（默认很宽） | OpenAI Agents SDK 默认 `max_turns=10`；LangGraph 用 `recursion_limit` 限步；平台通常有整轮超时 | 实现有偏差 | config.py:147 `RUNTIME_RECURSION_LIMIT=9999`；config.py:178 模型超时默认 None；调度器不设整轮超时；agent_config.py:68-71 预算默认 NULL；run_manager.py:939 审批默认不过期，会一直占用 `active_thread_id` |
| 运行时 | 检查点 | 完整 | LangGraph 官方 Saver，生产用 PG | 符合业界 | runtime_checkpoint.py:30-40；默认 SQLite，每个并发 Run 一个连接（:30），多 Worker 时需要改用 PG |
| 运行时 | 崩溃恢复 | 完整 | 持久执行框架按检查点重试；有副作用的步骤需要幂等 | 符合业界 | run_manager.py:1165 租约过期即终结、不自动重放；run_reconciler.py:44 只补完无工具的检查点。这是副作用安全优先的有意选择（iteration-plan:19-28）；缺口在 SIGTERM 不排空（run_worker.py:177-180） |
| 运行时 | 外部写副作用保护 | 完整 | 幂等键（Stripe 式）；结果未知时禁止盲目重放 | 符合业界 | run_executor.py:600-662 执行前落库、UNKNOWN 阻断；user_tools.py:155-164 幂等键由平台注入；tool_delivery.py 区分“未发出”和“结果未知”。同类开源平台少有做到这一层 |
| 运行时 | 人工审批（HITL） | 完整 | LangGraph HITL 中间件支持批准、修改后批准、拒绝；OpenAI Agents SDK 支持 `needs_approval` | 符合业界 | run_executor.py:1231-1245 只允许 approve/reject；ag_ui.py:46-66 声明 `approveWithEdits:false`；有动作哈希绑定和会话级放行（session_approval.py:55-164） |
| 运行时 | 上下文管理 | 完整 | 摘要中间件 + 供应商 tokenizer 计数 | 符合业界 | runtime_adapter.py:39-193 在 3/4 窗口触发摘要；context_budget.py:22-39 用启发式计数（中文系数 0.55），不是精确 tokenizer |
| 运行时 | 流式与断线续传 | 完整 | AG-UI/SSE 支持游标续传；高并发时用 pub/sub 扇出 | 实现有偏差 | 续传本身对齐（runs.py:298-417）。偏差：run_executor.py:818-858 每个文本块单独一个事务；runs.py 每个订阅者每 0.2 s 查库、逐帧复核权限；runs.py:414 60 s 没有新事件就断开，长工具调用期间客户端只能重连 |
| 运行时 | AG-UI 协议覆盖 | 完整 | AG-UI 1.0 支持共享 state、前端工具、CUSTOM 事件 | 符合业界 | ag_ui.py:136-137 拒绝客户端 tools/state/context，是“服务端权威”的有意收窄；自定义 `y-point.*` 事件走标准 CUSTOM/ACTIVITY；工具参数一律脱敏（ag_ui_projection.py:248） |
| 运行时 | 会话分支与模型切换 | 完整 | ChatGPT/Open WebUI 支持分支、编辑后重新生成 | 符合业界 | session_branches.py:37-72；session_models.py:151 只交接文字（有意设计） |
| 观测 | Run Trace 与逐次模型调用 | 完整 | LangSmith/Langfuse 的调用树、TTFT、成本 | 符合业界 | run_model_calls.py:17；model_connection_retry.py:136 记录 MODEL_ATTEMPT_*；没有 TTFT 字段（grep `ttft\|first_token` 无命中），可从 RESPONDING 事件推导 |
| 观测 | 外部观测导出 | 无 | Dify 可接 Langfuse/LangSmith/Opik；OTel GenAI 语义约定 | 缺失 | grep `opentelemetry\|otel\|prometheus\|langsmith\|sentry` 在 app 和 pyproject 中均无命中 |
| 观测 | 日志与关联 | 部分 | 结构化 JSON 日志；trace/request id 贯穿 API 和 Worker | 实现有偏差 | worker_logging.py 输出纯文本；middleware.py:268 的 request_id 只在 API 访问日志里，不写入 Run，也不进 Worker 日志 |
| 观测 | 平台统计 | 完整 | 小规模可直接实时聚合 | 符合业界 | platform_runs.py:19；worker_monitor.py:113 |
| 沙箱 | 脚本隔离 | 完整 | E2B/Daytona 用 microVM；Dify sandbox 用 seccomp；gVisor | 符合业界 | script_sandbox.py:160-192 容器级加固完整（无网络、只读、去全部 cap、nobody、资源上限）；没有 gVisor 或自定义 seccomp（grep `runsc\|seccomp` 无命中），单机可信定位下足够 |
| 沙箱 | 宿主 Docker socket | 完整（按设计） | 执行面与控制面分离：独立执行服务或远程沙箱 API | 实现有偏差 | docker-compose.sandbox.yml:4-14 把 socket 同时挂进 **api 和 worker**，等同宿主 root；文件内注释和 README.md:150 已承认，iteration-plan IT-13 待办；定位下可接受 |
| 沙箱 | 依赖供应链 | 完整 | 私有镜像源或预构建；锁定哈希；隔离网络安装 | 符合业界 | tool_environments.py:293-509 白名单代理 + sha256 锁定 + `--network=none` 离线安装；哈希为首次下载时记录（TOFU）；config.py:197 默认允许访问公网 PyPI |
| Tool | 定义、参数校验、版本固定 | 完整 | 函数 schema 严格校验，调用前验证 | 符合业界 | user_tools.py:107-376；tool_arguments.py:31-56 用 Draft 2020-12，错误可在同轮纠正 |
| Tool | 大结果处理 | 完整 | 截断 + 引用 + 分页回读 | 符合业界 | tool_results.py:62-203（预览 8 KiB，超出部分落私有文件） |
| Tool | 工具输出的注入防护 | 部分 | OWASP LLM01：标记外部内容为不可信，写操作人工确认 | 实现有偏差 | 知识检索（knowledge_tool.py 的 `untrusted_data`）、附件、错误路径有标注；**成功的 MCP/脚本结果以原始 JSON 交给模型**（mcp_results.py:69-70；mcp_tools.py:418）。写操作审批（mcp_policy.py）是主要兜底 |
| MCP | 传输 | 完整 | 规范以 Streamable HTTP 为标准，旧 HTTP+SSE 已弃用；stdio 本地运行 | 符合业界 | enums.py:21-25；mcp_tools.py:205-257 用官方 SDK；stdio 只允许管理员登记的镜像（mcp_stdio.py:58-222） |
| MCP | 授权 | 部分 | MCP 规范：HTTP 传输的授权（可选）基于 OAuth 2.1 + PKCE + Protected Resource Metadata（RFC 9728）；托管 MCP 服务普遍要求 OAuth | 缺失 | enums.py:28-33 只有 none/bearer/api_key；grep `oauth\|pkce\|well-known` 无命中 |
| MCP | 出站与 SSRF | 完整 | 禁私网/元数据地址，固定解析 IP，禁止跨域重定向 | 符合业界 | user_tools.py:70-104；mcp_tools.py:112-186；小偏差：公网允许 `http://`（user_tools.py:76），Bearer 可能明文传输 |
| MCP | 注解与审批 | 完整 | 规范规定注解只是提示，来自不可信服务器时不能据此放行 | 符合业界 | mcp_policy.py:62-82, 203-261 远端 readOnlyHint 不能自动免审，只有部署白名单内的 HTTPS 端点可免；destructive/openWorld 只记录、不参与决策 |
| MCP | 工具固定（rug-pull） | 完整 | 固定完整工具定义，变化时重新确认 | 符合业界 | mcp_tools.py:350-365 每次调用比对 schema/注解；描述在创建时写入本地（mcp_sync.py:200），之后不随远端更新，模型看不到远端篡改的描述。小偏差：同步差异（mcp_sync.py:98-110）不展示描述变化 |
| MCP | 工具搜索与延迟加载 | 完整 | Anthropic tool search、按需加载 schema | 符合业界 | mcp_tool_search.py:75-139；config.py:225 默认 `static` |
| MCP | resources/prompts/sampling/elicitation | 无 | 多数平台客户端只实现 tools | 缺失 | grep `list_resources\|list_prompts\|sampling\|elicit` 无 MCP 命中；定位下可接受 |
| Skill | 包格式 | 完整 | Anthropic Agent Skills：`SKILL.md` + YAML frontmatter（name/description） | 符合业界 | skills.py:32-122 兼容核心字段；y-point.yaml（skill_packages.py:42, 233-262）是专有扩展，脚本和模板不能移植 |
| Skill | 草稿、校验、发布、固定版本 | 完整 | 版本化发布，运行时固定 | 符合业界 | api/v1/skill_packages.py:223-566；skills.py:153-207 |
| Skill | DOCX 报告模板 | 完整 | 模板引擎沙箱化，拒绝宏和外部对象 | 符合业界 | skill_reports.py:85-250 用 SandboxedEnvironment + StrictUndefined，拒绝 macro/OLE/altChunk |
| 文件 | 上传校验、配额、保留 | 完整 | 扩展名 + 内容校验、配额、保留期、可选杀毒 | 符合业界 | artifact_store.py:129-244, 688；config.py:154 默认不扫毒 |
| 文件 | 预览与下载安全 | 完整 | HTML 净化 + 沙箱 iframe；逐次鉴权 | 符合业界 | artifact_preview.py:198-252（bleach）；ArtifactPreview.tsx:33 `sandbox=""`；artifacts.py:53-254 带 `nosniff`、`no-store` |
| 知识库 | 格式与解析 | 完整 | Dify/RAGFlow：多格式 + 版面分析（RAGFlow DeepDoc） | 符合业界 | 10 种格式；knowledge_parser.py:245-354 子进程限额；knowledge_pdf.py:109-349 Tesseract 置信度门槛；只识别有边框的表格，PDF 表格没有列名映射 |
| 知识库 | 分块 | 完整 | 通用分块 + 父子分块（Dify）、模板化分块（RAGFlow） | 符合业界 | knowledge_parser.py:124-242 按字符、结构感知，表格整块；没有父子或语义分块 |
| 知识库 | 向量存储与检索 | 部分 | 专用向量库，或 pgvector 列 + HNSW/IVFFlat 索引 | 实现有偏差 | models/knowledge.py:146 把向量存成 JSON；knowledge_backend.py:149-166 默认在 Python 里暴力点积，超过 16000 条直接报错；pgvector 路径（:127-147）每行运行时 cast，没有 ANN 索引（grep `hnsw\|ivfflat` 无命中） |
| 知识库 | 关键词检索 | 完整 | BM25/全文索引 + 中文分词 | 符合业界 | knowledge_backend.py:19-113 用 FTS5/tsvector/FULLTEXT + 中文 bigram；没有相关度下限，只要共享一个 bigram 就算命中（:85-91） |
| 知识库 | 融合与重排 | 部分 | Dify：权重融合或 rerank 模型；Open WebUI：BM25 + 重排模型 | 缺失 | knowledge.py:312-424 用 RRF（k=60）；只有 `coverage` 轻量重排，Agent 工具固定传 `none`；grep `rerank\|cross.?encoder` 无模型重排 |
| 知识库 | 索引更新与清理 | 完整（发布）/未实现（清理） | 按文档增量索引；旧版本可回收 | 实现有偏差 | knowledge.py:180-184 任一文档变更都会触发整库重建；knowledge_jobs.py:253-298 每代全量重新嵌入，嵌入结果不跨代复用；knowledge_backend.py:63-72 旧 READY 代永不清理，存储持续增长；单代上限 2000 片段、180 s（knowledge.py:41；knowledge_jobs.py:57） |
| 知识库 | 引用与严格模式 | 完整 | Dify/OpenAI file_search 只附检索元数据，不校验引文 | 符合业界 | knowledge_policy.py:25-74 校验引用确实在本轮检索中出现，且摘录是原文子串，再用原文重建答案。严格程度超出常规；代价是严格模式只输出摘录、不做综合表述 |
| 知识库 | 访问控制 | 完整 | 按知识库授权；检索时复核 | 符合业界 | knowledge.py:45-68, 249-261, 327-370 检索前、嵌入后、返回前各复核一次；Agent 共享不扩大知识库权限 |
| 知识库 | 检索评测 | 部分 | Dify 召回测试；RAGAS/Recall@K 回归集 | 缺失 | tests/fixtures/m6_retrieval.json 只有 6 题，只测关键词 recall@3；没有混合/向量检索和忠实度评测（grep `ragas\|ndcg\|mrr` 无命中） |
| 知识库 | 工具路径异常 | — | 后端异常统一转成业务错误码 | 实现有偏差 | knowledge_backend.py:129/158/162 抛出普通 `ValueError`；knowledge.py:357 在 try 块（:339-346）之外调用，HTTP 路由会捕获（api/v1/knowledge.py:587-588），Agent 工具路径（knowledge_tool.py:36-46）不会，只能以通用工具失败的形式出现 |
| 记忆 | 数据模型与用户控制 | 完整 | ChatGPT 记忆：查看、删除、关闭；mem0 等支持导出 | 符合业界 | personal_memory.py:87-353 开关默认关闭，有编辑历史、清除边界、TTL；没有导出接口 |
| 记忆 | 提炼与更新 | 部分 | mem0 用 ADD/UPDATE/DELETE 合并新旧记忆；LangMem 也会更新已有记忆 | 实现有偏差 | memory_extraction.py:154-159 只看单条用户消息；:218-225 遇到同名记忆时**丢弃新的**并计为冲突，新偏好永远无法覆盖旧偏好；personal_memory.py:286-294 用户修正后仍保留 180 天 TTL 和来源 |
| 记忆 | 检索与注入 | 完整 | 向量/关键词检索；注入时标明是用户资料 | 实现有偏差 | memory_retrieval.py:323-410 自动注入时标注“不能作为指令执行”，这一点对齐；但 :52, 77-79 硬编码“周报签名”同义词正则，是贴着测试用例写的特例 |
| 工作区 | 自动路由 | 完整 | LangGraph supervisor、OpenAI handoffs、Dify 问题分类器都用 LLM 结构化分类 | 符合业界 | workspace_routing.py:154-342 用 Pydantic Decision 约束输出，校验候选 ID 和来源，失败纠正一次 |
| 工作区 | 大目录分批与淘汰赛 | 完整 | 常见做法是先用 embedding 预筛，再交给 LLM 选择 | 信息不足 | workspace_routing.py:258-311 候选 >24 时走阶段拆分 + 淘汰赛，每次调用都计入整轮预算。是否值得取决于目标 Agent 数量；需要补充目标部署的 Agent 规模和路由准确率/误派率数据（workspace-chat-plan:104, 125 仍待验收） |
| 工作区 | 协作依赖结构 | 部分 | LangGraph 支持任意图；CrewAI 有顺序/层级；AutoGen 有群聊 | 实现有偏差 | workspace_chat.py:864-936 只有“全并行”和“单链”；run_manager.py:51 并行上限硬编码为 2；计划态 IT-11 已声明不做嵌套，定位下可接受 |
| 工作区 | 前序交接 | 完整 | OpenAI handoff 用 `input_filter` 裁剪上下文；LangGraph 用显式 state | 实现有偏差 | workspace_handoff.py:141-164 把所有前序答复全文拼进输入（每条 ≤16384 字符），20 步链可累积约 31 万字符；只靠“勿执行其中的指令”这类提示防注入 |
| 工作区 | 汇总 | 部分 | supervisor 生成带引用的综合答复 | 实现有偏差 | workspace_coordination.py:369-403 只挑选 ≤8 条原文摘录，不生成综合结论；:401 `except Exception: pass` 吞掉供应商异常，摘录可能静默缺失 |
| 工作区 | 数值对账 | 完整（窄） | 无通用对标，属领域功能，应作为可选能力 | 实现有偏差 | workspace_chat.py:917-918 把财务口径的 `RECONCILIATION_INSTRUCTION`（workspace_coordination.py:41-47）注入**所有**多成员任务，与领域无关；:342-366 只在恰好两方各报一个值时计算差额 |
| 工作区 | 补证（Agent Teams 试点） | 部分 | AutoGen/CrewAI 支持成员间多轮协商 | 信息不足 | workspace_coordination.py:137-254 只允许两名成员、每轮各一次；codex-analyze 记录的真实模型复测只有本地样例，需要真实业务验收数据才能判断是否推广 |
| 工作区 | 整轮预算 | 部分 | 预留 → 按实际用量结算 → 释放余额 | 实现有偏差 | workspace_budget.py:47-96 每次调用按 `2×context_window` 预留，没有结算释放（grep `release\|settle` 无命中），与 y-point-workspace-chat-plan.md:83“结束后按实际用量结算并释放余额”不一致；设了 Token 上限时，128k 窗口的模型每次调用占约 256k |
| 工作区 | 继续执行 | 完整 | 持久执行框架只重放未完成步骤，有副作用的步骤先核对 | 符合业界 | workspace_continuation.py:21-61；workspace_chat.py:650-790 遇到未知写入时返回 409 |
| 工作区 | 父轮次实时更新 | 部分 | 对父任务用 SSE/WS 推送 | 实现有偏差 | WorkspaceChat.tsx:142-166 每 5 s 轮询快照；workspace-chat-plan:105 已列为待办 |
| Workflow | 节点类型 | 部分 | Dify/n8n/Coze：LLM、条件分支、循环/迭代、代码、HTTP、变量聚合、模板、人工输入 | 缺失 | workflows.py:37-41 每步只有 `{agent_id, task}`，1–20 步严格串行 |
| Workflow | 触发方式 | 部分 | API Key 调用、定时（LangGraph cron、n8n schedule）、webhook | 缺失 | workflows.py:232 只能手动 POST；定时调度未接线（lifespan.py:107 被注释，IT-07 未实施） |
| Workflow | 版本、删除、运行记录 | 部分 | Dify 有版本历史和回滚，每个应用有运行日志 | 实现有偏差 | models/workflow.py:32 只保留最新一份发布快照，workflows.py:248-249 拒绝运行旧版本；没有 `@router.delete`，也没有按 workflow 查询运行的接口 |
| Workflow | 变量与输入输出 | 部分 | 输入 schema、步骤输出变量、变量映射 | 缺失 | workflows.py:259-290 输入只是一个 ≤28000 字符的字符串，后续步骤只拿到前序答复全文 |
| Workflow | 与整轮预算的配合 | 完整 | 预算应能覆盖编排的最大规模，或在发布时提示 | 实现有偏差 | workflows.py:288 每步 `bounded=True`（最多 12 次调用），但整轮默认上限 48 次（config.py:328）；20 步、多工具调用的 Workflow 可能在中途耗尽预算 |
| 前端 | 认证与跨标签同步 | 完整 | 内存令牌 + HttpOnly 刷新；只有退出时才同步到其他标签页 | 实现有偏差 | api.ts:148 收到任何消息都过期会话，:232 登录时也会广播，导致在一个标签页登录会把其他标签页踢回登录页 |
| 前端 | Markdown 渲染安全 | 完整 | 禁用原始 HTML，链接 `noopener` | 符合业界 | MessageContent.tsx:42-71 没有 rehype-raw 和 dangerouslySetInnerHTML |
| 前端 | 国际化 | 无 | Dify/Open WebUI 提供多语言 | 缺失 | grep `i18n\|useTranslation\|antd/locale` 无命中；ThemeProvider.tsx:154 的 ConfigProvider 没设 `locale`，AntD 内置文案默认英文。只面向中文用户时可接受，但 AntD locale 应补上 |
| 前端 | 代码分割 | 完整 | 按路由懒加载 | 符合业界 | app-routes.tsx:8-24；入口约 436 kB（frontend-redesign-plan.md:367） |
| 部署 | 容器加固与健康检查 | 完整 | 非 root、只读根文件系统、去 cap、健康检查 | 符合业界 | docker-compose.yml；Dockerfile `USER 10001`；deploy/healthcheck.py |
| 部署 | 迁移管理 | 完整 | Alembic + 独立迁移 job + 启动时结构检查 | 符合业界 | migrations/env.py；app/db/session.py:38-49；test_db_schema.py 覆盖 SQLite/PG/MySQL 升级 |
| 部署 | 多数据库支持 | 完整 | Dify 以 PG 为主；LangGraph Platform 只支持 PG | 过度设计 | 业务库支持 SQLite/PG/MySQL 三种方言，检查点再支持两种；identity.py:74-80、provider_retry_cooldown.py 等处都要写方言专用 upsert；run_manager.py:557 的 `with_for_update` 在 SQLite 上无效，工作区并行上限在 SQLite 下只是尽力而为。对单机/小团队定位，三方言矩阵的维护和验证成本偏高；但 y-point-dev.txt 是需求方指定，建议收敛为“生产只支持 PG，其余仅开发/兼容” |
| 部署 | 遗留组件 | 占位 | 依赖与实际架构一致 | 实现有偏差 | pyproject.toml 中的 `celery`、`apscheduler` 没有业务使用（celery_app.py `include=[]`；lifespan.py:107 被注释）；deploy/config/application.env.example:16 开启 Redis，但它只服务默认关闭的脚本结果缓存（config.py:310-313） |
| 部署 | 备份与恢复 | 文档 | 一键备份/恢复，并演练同一恢复点 | 缺失 | 只有 docs/deployment.md:248-257 的手动 `pg_dump`；“同一恢复点验收”仍待办（codex-analyze.md 后续清单） |
| 部署 | 水平扩展 | 部分 | 多 API 副本 + 多 Worker，并通过压测验证 | 信息不足 | DB 租约理论上支持多 Worker（agent_run.py:109-111），但 compose 只有单 API（uvicorn `--workers 1`）和单 Worker，没有压测记录；需要补充目标并发和数据规模 |

### 4.1 结论统计

| 结论 | 数量 | 占比 |
| --- | --- | --- |
| 符合业界 | 43 | 45.7% |
| 实现有偏差 | 30 | 31.9% |
| 缺失 | 17 | 18.1% |
| 信息不足 | 3 | 3.2% |
| 过度设计 | 1 | 1.1% |
| 合计 | 94 | 100% |

---

## 5. 偏差的风险说明（按影响排序）

### 5.1 运行默认无上限（成本/可用性）

- **现状**：
  - 步数上限 9999（config.py:147）；
  - 模型请求不设平台超时（config.py:178）；
  - Run 没有整轮时限；
  - 普通 Agent 的调用、Token、成本预算默认 NULL（agent_config.py:68-71）；
  - 审批默认不过期（run_manager.py:939），且一直占着该线程唯一的活动 Run 位（agent_run.py:22）。
- **风险**：模型陷入工具循环或供应商卡住时，一个 Run 能无限消耗 Token 并占住 Worker 执行槽（默认 10 个，config.py:170）；没人处理的审批会让会话永久无法提交新消息。
- **业界**：OpenAI Agents SDK 默认 `max_turns=10`，超出即抛异常；平台型产品普遍有整轮超时。

### 5.2 知识库存储无界增长与重建成本（成本/性能）

- **现状**：任一文档变更都会触发整库重建，并全量重新嵌入（knowledge.py:180-184；knowledge_jobs.py:253-298）；旧 READY 代永不删除（knowledge_backend.py:63-72）；向量以 JSON 存储，靠 Python 暴力计算（:149-166）。
- **风险**：
  - 一个 2000 片段的库编辑 10 次，就会留下约 2 万行片段和向量；
  - 嵌入费用与“库大小 × 编辑次数”成正比；
  - 单代 180 s、2000 片段、16000 候选的硬上限，让真实部门文档规模很快碰顶。

### 5.3 会话安全细节（安全）

- **刷新令牌**：
  - 重放旧刷新令牌只得到 401，不吊销整个令牌族（auth.py:164-166），被窃令牌与合法用户可以交替使用；
  - 浏览器 Cookie 30 天不轮换（auth.py:113-123）。
- **登录**：计时侧信道可枚举用户名（identity.py:122）；按账号锁定可被用来定向拒绝服务。
- **安全响应头**：Nginx `add_header` 继承问题让 SPA 页面缺少 nosniff/Referrer-Policy，全站没有 CSP、HSTS、frame-ancestors，前端页面可被 iframe 嵌入，存在点击劫持风险（locations.conf:30-37）。
- **跟踪的密钥**：`.env.development` 被 Git 跟踪，其中的 SECRET_KEY 能通过 lifespan 校验。只要有人用 development 配置对外部署，令牌即可被伪造。

### 5.4 工作区协作的正确性与成本（正确性/可维护性）

- **对账指令**：财务对账指令被注入所有多成员任务（workspace_chat.py:917-918）。非财务场景也会收到“台账、凭证、JSON 原值”的要求，浪费 Token、干扰输出格式，还把领域逻辑耦合进通用协作引擎。
- **汇总**：供应商异常被 `except Exception: pass` 吞掉（workspace_coordination.py:401），用户看不到“摘录生成失败”的信号。
- **预算**：只预留不结算（workspace_budget.py:47-96），与计划不一致；设置 Token 上限后，少数几次调用就会耗尽额度。
- **交接膨胀**：前序答复全文累积（workspace_handoff.py:141-164），长链上会挤占上下文窗口并放大注入面。

### 5.5 扩展性瓶颈（性能，单机可接受）

- 队列没有 `SKIP LOCKED`，也没有 state 索引（run_dispatcher.py:56-123；agent_run.py:24-36）。
- 每个文本块一个事务（run_executor.py:818-858）。
- 每个 SSE 订阅者每 0.2 s 查库并逐帧复核权限（runs.py:298-417）。

**影响**：单 Worker、少量观察者时没有问题；多 Worker 或大量并发观察时，数据库会先成为瓶颈。按定位可延后，但应在宣称“可水平扩展”之前补上。

### 5.6 提示注入面（安全）

成功的 MCP/脚本结果、前序成员答复、路由器看到的历史答复（workspace_routing.py:213-216），都以普通文本进入模型。现有防线是写操作审批、MCP 只读不自动信任、外部写幂等，这些都已到位。偏差在于“数据与指令分隔”不统一：知识检索有 `untrusted_data` 标注，其他通道没有。

---

## 6. 汇总

### 6.1 整体对齐度：**中**

**判断标准**：

| 等级 | 条件 |
| --- | --- |
| 高 | 主表“符合业界”≥70%，且没有高优先级偏差 |
| 中 | “符合业界”在 45%–70% 之间；或核心链路对齐，但存在局部可修复的高优先级偏差 |
| 低 | “符合业界”<45%，或核心链路存在结构性缺陷（例如没有权限复核、没有副作用保护、没有持久化恢复） |

**结论依据**：

- 94 项中 43 项符合（45.7%，刚过“中”的下限），30 项偏差，17 项缺失。
- 只要修好 §6.2 的 H1–H5，主表就有 6 项从“偏差”转为“符合”，符合率约 52%：运行上限、索引清理、安全头、登录限流、令牌、被跟踪的环境文件。
- 高优先级偏差（§5.1–5.3）都能局部修复，不需要改架构。
- 核心链路（鉴权复核 → 排队 → 执行 → 副作用保护 → 恢复 → 引用校验）没有结构性缺陷，所以评为“中”而不是“低”。

**分维度看**：

| 维度 | 对齐度 | 说明 |
| --- | --- | --- |
| 运行时可靠性与副作用安全 | 高 | 外部写幂等、结果未知时禁止重放、审批动作哈希绑定、检查点一致性校验。这几项比 Dify/Open WebUI 更严格，与 LangGraph Platform 同级或更保守 |
| 工具/MCP/沙箱安全工程 | 高（单机定位） | 有 SSRF 固定 IP、注解不信任、版本与镜像固定、离线依赖。缺口：OAuth、执行面隔离 |
| 知识库 | 中 | 解析、引用校验和权限做得细；向量存储、增量更新、重排、规模上限明显落后 |
| 身份与治理 | 中低 | 会话机制基本对齐；没有组/SSO/API Key/配额，审计字段偏薄 |
| 编排（工作区 + Workflow） | 中低 | 路由与持久化扎实；只有单链，没有节点类型和触发器，汇总只摘录，领域逻辑耦合进通用引擎 |
| 观测 | 中 | 自建 Trace 完整；没有 OTel/外部导出，日志不结构化 |

### 6.2 差距与改进建议（按优先级）

> 每个差距项对应的实施条目见 [`claude-optimization-plan.md`](claude-optimization-plan.md) §12.6。下表的优先级和分类是基线时的判断，执行时以清单为准（清单已结合 GitHub issue 重新排序）。

分类说明：**必须补**＝当前定位下也会造成安全、成本或正确性问题；**可延后**＝扩大用户或规模前需要；**定位下可接受**＝与“可信单机/小团队”的非目标一致，可不做或按需立项。

#### 高优先级

| # | 差距 | 风险 | 建议 | 分类 | 依据 |
| --- | --- | --- | --- | --- | --- |
| H1 | 运行默认无上限：步数 9999、模型无超时、无整轮时限、预算为空、审批不过期 | 成本失控；Worker 执行槽被占满；会话被未处理的审批永久锁住 | ① 给普通 Run 设默认 `max_model_calls`/`max_tool_calls`，Agent 可调高；② `RUNTIME_RECURSION_LIMIT` 降到与预算匹配的量级；③ 设默认单次模型超时和整轮墙钟超时；④ 审批默认 TTL，到期按拒绝处理并释放线程 | 必须补 | config.py:147,170,178；agent_config.py:68-71；run_manager.py:939 |
| H2 | 知识库旧发布代不清理；每次变更全量重新嵌入 | 数据库无界增长；嵌入费用随编辑次数线性上升 | ① 发布新代后保留最近 N 代（可配置），其余在 Worker 维护循环中物理删除片段和 FTS 行（复用 `remove_keyword_rows`）；② 按“文档版本指纹 + 片段哈希 + 嵌入身份”复用旧向量，只嵌入新增片段 | 必须补（①）／可延后（②） | knowledge_backend.py:63-72；knowledge_jobs.py:253-298；knowledge.py:180-184 |
| H3 | Nginx 安全头被 location 覆盖，且没有 CSP/HSTS/frame-ancestors | 点击劫持；MIME 嗅探；HTTPS 降级 | 把公共头抽成 include 文件，在每个设置了 `add_header` 的 location 里重复引入；加 `Content-Security-Policy`（至少 `frame-ancestors 'none'`、`object-src 'none'`）；HTTPS 模板加 HSTS | 必须补 | deploy/nginx/locations.conf:4-5,30-37；https.conf.template |
| H4 | 刷新令牌重放不吊销令牌族；浏览器 Cookie 不轮换；登录计时侧信道 | 令牌被窃后可长期并行使用；用户名可被枚举 | ① CAS 失败且会话存在时吊销该 `AuthSession` 并写审计；② 浏览器刷新时同步轮换 Cookie 密钥；③ 用户不存在时对固定哑哈希执行 `verify_password`；④ 锁定改为按账号渐进延迟，不再硬锁 | 必须补 | auth.py:113-123,140-170；identity.py:54-91,122 |
| H5 | `.env.development` 被跟踪，且含非占位 SECRET_KEY | 有人用 development 配置部署时，令牌可被伪造 | 换成占位值并移出跟踪（只留 `.env.example`）；lifespan 在非 dev/test 环境下拒绝仓库内置的密钥值 | 必须补（成本极低） | `git ls-files` 显示 `.env.development` 被跟踪；lifespan.py:98 |

#### 中优先级

| # | 差距 | 风险 | 建议 | 分类 | 依据 |
| --- | --- | --- | --- | --- | --- |
| M1 | 对账指令注入所有多成员任务；汇总吞异常 | 非财务场景输出被干扰；汇总静默缺失；领域逻辑耦合 | 对账做成 Dispatch/Workflow 级的可选“交付契约”（显式开启，或在路由判定为对账类时才注入）；汇总异常记录事件，并在页面提示“摘录生成失败，可查看各成员原答” | 必须补 | workspace_chat.py:917-918；workspace_coordination.py:41-47,401 |
| M2 | 整轮预算只预留不结算 | 设置 Token/成本上限后很快误判耗尽；与计划不一致 | 调用完成后按上游报告的 usage 回写差额，usage 缺失时保留预留；或者修改计划文档，明确只做保守预留 | 必须补（二选一） | workspace_budget.py:47-96；y-point-workspace-chat-plan.md:83 |
| M3 | 向量没有 ANN 索引 | 大于 16000 片段直接失败；查询 O(N·d) | 启用 PG 时迁移到 `vector(d)` 列 + HNSW 索引（每个嵌入身份一个维度）；保留 `exact` 作为 SQLite/小库后端 | 可延后（单库超过约 2000 片段前补） | models/knowledge.py:146；knowledge_backend.py:127-166 |
| M4 | 成功的工具输出没有不可信标注；前序交接全文累积 | 间接提示注入（OWASP LLM01）；长链挤占上下文 | 统一用 `{"untrusted_data": true, "source": ..., "content": ...}` 包裹 MCP/脚本/交接内容（与 knowledge_tool 一致）；交接默认只传最近 1–2 步全文，更早的步骤传摘要和引用 | 可延后 | mcp_results.py:69-70；workspace_handoff.py:141-164 |
| M5 | MCP 不支持 OAuth 2.1 | 无法接入要求 OAuth 的托管 MCP 服务 | 按 MCP 授权规范实现 Protected Resource Metadata 发现 + 授权码 + PKCE，令牌按用户加密存储，复用现有 Fernet 和撤销流程 | 可延后（要接 SaaS MCP 时必须） | enums.py:28-33；mcp_auth.py |
| M6 | Docker socket 挂进 API 容器 | API 被攻破等同宿主 root | 把“试运行/依赖准备”全部移到 Worker，API 只投递任务，先让 API 去掉 socket；多租户前再落地 IT-13 独立执行服务 | 可延后（对非受信用户开放前必须） | docker-compose.sandbox.yml:4-14；iteration-plan IT-13 |
| M7 | 审计字段薄，Workflow 无审计 | 事后追责与合规取证困难 | 审计表加 `ip`、`request_id`、`resource_type`、`resource_id(str)`；补 `workflow.create/update/publish/execute`；管理端增加按动作/用户/时间过滤和分页 | 可延后 | identity.py:25-34；users.py:33-38；workflows.py |
| M8 | 记忆提炼不能更新旧记忆；硬编码同义词 | 用户偏好变化后注入的是旧偏好；检索特例难维护 | 同名冲突时生成 UPDATE 候选（保留版本历史），或标记旧记忆“待确认”；删掉 `WEEKLY_REPORT_SIGNATURE`，改由向量召回或用户可配的别名 | 可延后 | memory_extraction.py:218-225；memory_retrieval.py:52,77-79 |
| M9 | 重试只识别 OpenAI/Anthropic 异常；没有跨模型降级 | Gemini/Bedrock/Ollama 的瞬时错误直接失败 | 按 HTTP 状态码和 `httpx`/`botocore`/`google.api_core` 异常归一分类；Agent 可选配置备用模型（同能力已验证） | 可延后 | model_connection_retry.py:59-77 |
| M10 | Agent 配置、Workflow 只有“当前版本” | 改错后无法回滚；无法运行或对比旧版 | Agent 和 Workflow 加不可变版本表（复用 PromptVersion 模式）；Workflow 加删除/归档和按 workflow 查询运行列表 | 可延后 | agents.py:297-405；models/workflow.py:32；workflows.py:248-249 |
| M11 | 没有可量化的检索/路由/记忆评测集 | “检索准确”“路由准确”无法回归，优化无依据 | 建立带标注的数据集与离线指标：检索 Recall@K/MRR（含混合与向量通道）、路由准确率/误派率、记忆改写召回；在 CI 中设阈值门禁 | 可延后 | tests/fixtures/m6_retrieval.json；workspace-chat-plan:104,125；iteration-plan:246 |
| M12 | 没有外部观测导出；日志非结构化；request_id 不贯穿 | 无法接入现有监控；跨 API/Worker 排障慢 | 按 OTel GenAI 语义约定导出 Run/模型/工具 span（可选开关）；loguru 输出 JSON；派发时把 request_id 存入 Run，Worker 日志带上 run_id 和 request_id | 可延后 | grep 无 otel；middleware.py:268；worker_logging.py |
| M13 | 凭据加密没有主密钥轮换 | 密钥泄露后无法平滑换钥 | 换用 `MultiFernet`，配合 CLI 子命令批量重新加密 | 可延后 | provider_credentials.py:14-54 |
| M14 | 队列/SSE 的数据库压力 | 多 Worker、多观察者时数据库成为瓶颈 | PG 下领取改为 `FOR UPDATE SKIP LOCKED`；补 `(state, create_time)`、`lease_expires_at` 索引；文本块按时间窗合批写入；SSE 用 PG `LISTEN/NOTIFY` 或 Redis 发布订阅唤醒，代替 0.2 s 轮询 | 可延后（水平扩展前补） | run_dispatcher.py:56-123；run_executor.py:818-858；runs.py:298-417 |

#### 低优先级

| # | 差距 | 建议 | 分类 | 依据 |
| --- | --- | --- | --- | --- |
| L1 | 没有用户组、团队、多租户 | 先做“用户组”作为共享和模型访问的授权主体，再考虑工作空间 | 定位下可接受（iteration-plan 明确首期不做） | enums.py:278-282；agent_access.py |
| L2 | 没有 SSO/OIDC/LDAP、MFA、个人 API Key | 企业接入时优先做 OIDC + PAT（PAT 复用 AuthSession 吊销机制） | 定位下可接受，按需立项 | grep 无命中 |
| L3 | 没有按用户/模型的配额和限速 | 与 L1 一起做“按组可用模型 + 月度预算” | 可延后 | models.py:127-154 |
| L4 | Workflow 没有条件/循环/HTTP/变量节点，也没有触发器 | 先做 API 触发 + 输入 schema，再按 IT-07 做定时；节点类型等真实需求出现再加 | 定位下可接受（IT-11 声明不做可视化/嵌套） | workflows.py:37-41,232；lifespan.py:107 |
| L5 | 没有模型重排和查询改写 | 增加可选的 rerank 模型供应商类型（Cohere/Jina/本地 bge-reranker），默认关闭 | 可延后 | knowledge.py:385-387 |
| L6 | 不支持 MCP resources/prompts/sampling | 有明确用例再做 | 定位下可接受 | mcp_tools.py 只调用 list_tools/call_tool |
| L7 | AntD 没设 locale；没有 i18n | 先在 ConfigProvider 加 `locale={zhCN}`（一行）；多语言按需 | 必须补（locale）／定位下可接受（i18n） | ThemeProvider.tsx:154 |
| L8 | 一个标签页登录会踢掉其他标签页 | 广播消息区分 `logout`/`login`，`login` 时其他标签页静默刷新 | 可延后 | api.ts:148,232 |
| L9 | Celery/APScheduler 遗留；部署模板开 Redis 但默认不用 | 删除未使用的依赖和 `app/tasks/` 演示任务；Redis 改为按需启用，或给它明确职责（见 M14） | 可延后 | celery_app.py；tasks.py；lifespan.py:107；application.env.example:16 |
| L10 | 三方言业务库矩阵 | 文档声明生产只支持 PG；SQLite 仅用于开发；MySQL 标为兼容但不进生产承诺；SQLite 下 `with_for_update` 等语义差异写入文档 | 可延后 | run_manager.py:557；identity.py:74-80 |
| L11 | 备份恢复只有文档 | 增加 `yp backup`/`yp restore`，覆盖 PG、文件存储、检查点库，并做同一恢复点校验 | 可延后（正式上线前必须） | docs/deployment.md:248-257 |
| L12 | 文档与代码不同步（计划未更新、私有 TODO 被忽略、引用缺失） | 在 iteration-plan 和 workspace-chat-plan 补 12-03/12-04 记录；删除或公开指向私有 TODO 的链接；补上或删掉 `agent-os-gap.md`、自动化方案的引用 | 可延后 | §1.4 |

### 6.3 当前定位下可以接受的“不对齐”

| 项目 | 理由 |
| --- | --- |
| 不做多租户、SSO、组织 | iteration-plan:19-28 明确的首期非目标，目标用户是可信小团队 |
| 单机 Docker 沙箱（runc + 宿主 socket） | README.md:147-151 已声明只适用于可信单机；容器级加固本身已到位 |
| Workflow 只有串行 Agent 步骤 | 复杂分工由工作区路由承担；IT-11 已声明不做可视化/嵌套 |
| AG-UI 只实现服务端权威子集 | 拒绝客户端工具和 state 是安全上的有意收窄，并在能力接口中如实声明（ag_ui.py:46-66） |
| 崩溃后不自动重放 Run | 以副作用安全为先，配合“继续执行”的人工确认路径，属有意取舍 |
| 严格知识库模式只输出摘录 | 面向对账、制度问答这类“不可编造”场景，用可用性换可核验性；智能融合模式仍保留综合表述 |

---

## 7. 信息不足清单

> 下表各项已转为清单中的 VAL-01、VAL-03、VAL-04、KB-07、OPS-04，对应关系见清单 §12.7。

| 事项 | 需要补充的信息 |
| --- | --- |
| 大目录路由（阶段拆分 + 淘汰赛）是否过度设计 | 目标部署的 Agent 数量分布；路由准确率、误派率和每轮调用次数的实测 |
| 补证（Agent Teams）是否值得推广 | 真实部门业务的验收样本及对比：开启补证与不开启时结论差异的比例 |
| 水平扩展能力 | 目标并发 Run 数、观察者数、数据库类型；多 API/多 Worker 的压测记录 |
| 知识库规模是否够用 | 目标知识库的文档数、页数、扫描件比例，以及真实问题集上的 Recall@K |
| 真实供应商与网络 | 目标环境的模型供应商、MCP 网络、S3 实测（frontend-redesign-plan.md:432-441，codex-analyze.md 后续清单均列为待现场验收） |

---

## 附录 A：已抽查的源码证据

以下结论都回到源码确认过，不只依据盘点摘要：

- **沙箱参数**：script_sandbox.py:171-179。
- **MCP 鉴权枚举**：enums.py:28-33。
- **MCP 描述处理**：描述在创建时写入、不随远端更新（mcp_sync.py:200）；同步差异不含描述（:98-110）。
- **默认值**：
  - config.py:154/197/225/235/260 的各项开关；
  - config.py:147 `RUNTIME_RECURSION_LIMIT=9999`；
  - config.py:178 模型超时默认 None；
  - config.py:328 整轮 48 次；
  - agent_config.py:68-71 预算可空。
- **宿主 socket**：docker-compose.sandbox.yml:7-12。
- **Nginx 头部继承**：locations.conf:4-5 与 :30-37。
- **会话**：
  - identity.py:118-125 未知用户直接返回；
  - security.py:24-26 令牌时长；
  - auth.py:140-170 刷新失败只回滚、不吊销。
- **队列与流**：
  - run_dispatcher.py:56-70 没有 SKIP LOCKED；
  - agent_run.py:24-36 的索引列表；
  - runs.py:405-417 的 60 s 断开和 0.2 s 轮询；
  - run_executor.py:1400-1407 设预算时关闭实时文本；
  - run_manager.py:936-942 审批默认不过期。
- **知识库**：
  - knowledge_backend.py:120-170 暴力向量计算和 pgvector cast；
  - :60-72 旧代不清理；
  - knowledge.py:36-41 上限常量；
  - knowledge.py:339-357 `vector_candidates` 在 try 块之外。
- **记忆**：memory_retrieval.py 的“周报签名”正则；memory_extraction.py:218-225 同名冲突丢弃新记忆。
- **工作区**：
  - workspace_coordination.py:41-47、:395-403 的 `except Exception: pass`；
  - workspace_chat.py:912-918 对账指令注入；
  - workspace_budget.py:47-96 只预留不结算；
  - 计划原文 y-point-workspace-chat-plan.md:83。
- **前端**：api.ts:5/148/232 的 BroadcastChannel 行为；ThemeProvider.tsx:154 没有 locale。
- **遗留与文档**：
  - lifespan.py:107 调度器初始化被注释；
  - `.gitignore:233-236` 忽略私有 TODO；
  - `.env.development` 被跟踪，SECRET_KEY 为 44 字符非占位值（未输出值）。

## 附录 B：已实现但被 README 拔高或易误解的点

- **工作区“共享整轮预算”**：已实现，但只预留、不结算（§5.4）。
- **Workflow**：只覆盖“串行 Agent 步骤 + 手动触发”。README 表述准确，但读者容易按 Dify 的 Workflow 理解。
- **“支持 pgvector”**：只是运行时 cast，没有向量列和 ANN 索引，与常见的 pgvector 部署形态不同。

## 附录 C：与 codex-analyze.md 的差异

- **已过期的结论**：codex 基线为 `b7b64dd`，把 Workflow 评为“占位/缺失”。现状是“部分实现”（串行步骤、草稿/发布、幂等执行）。
- **本文新增发现**（codex 未列）：
  - Nginx 头部继承导致安全头失效；
  - 刷新令牌重放不吊销、浏览器 Cookie 不轮换、登录计时枚举；
  - 运行默认无上限（9999 步、无超时、审批不过期）；
  - 知识库旧发布代不清理，且每代全量重新嵌入；
  - 整轮预算只预留不结算，与计划不一致；
  - 对账指令注入所有多成员任务、汇总吞异常；
  - `.env.development` 跟踪了非占位密钥；
  - 记忆同名冲突丢弃新值和硬编码同义词。
- **结论一致的部分**：整体对齐度“中”；SSO/OAuth 委托、插件、ACP/A2A 按需立项；IT-13 独立执行器是多租户前提；需要质量评测基线。
