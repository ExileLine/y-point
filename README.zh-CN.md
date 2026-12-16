<div align="center">

<img src="web/public/brand-icon.svg" alt="Y-Point 标识" width="76" height="76" />

# Y-Point

**轻量、可自托管的生产级多 Agent 团队协作平台 —— 无需手动配置，通过对话一键「招兵买马」组建智能体团队，按 SOP 协同与质检交付。**

[English](README.md) · [简体中文](README.zh-CN.md)

[![CI](https://github.com/ExileLine/y-point/actions/workflows/ci.yml/badge.svg)](https://github.com/ExileLine/y-point/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Async-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 18](https://img.shields.io/badge/React-18%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![PydanticAI](https://img.shields.io/badge/Runtime-PydanticAI-E92063)](https://ai.pydantic.dev/)
[![AG-UI](https://img.shields.io/badge/Protocol-AG--UI%20SSE-111827)](https://github.com/ag-ui-protocol/ag-ui)
[![OpenSandbox](https://img.shields.io/badge/Sandbox-OpenSandbox-2563EB)](https://github.com/opensandbox-group/OpenSandbox)
[![pgvector](https://img.shields.io/badge/Vector-pgvector-336791?logo=postgresql&logoColor=white)](https://github.com/pgvector/pgvector)

[界面预览](#界面预览) · [快速开始](#快速开始) · [核心能力](#核心能力) · [系统架构](#系统架构) · [部署指南](docs/DEPLOYMENT.md) · [提交 Issue](https://github.com/ExileLine/y-point/issues)

<br />

<img src="docs/images/chat-workspace.png" alt="Y-Point 多 Agent 协作工作台" width="100%" />

</div>

---

## 为什么做 Y-Point？

市面上大多数自托管 AI Agent 平台常常陷入两个极端：要么是只能聊天的薄壳应用，缺乏工具沙箱与可观测能力；要么动辄需要拉起十几个重量级容器（ClickHouse + MinIO + Kafka + 独立链路追踪集群），中小团队部署和维护成本极高。

**Y-Point** 追求**「轻量部署 footprint + 生产级 Agent 工程闭环」**的平衡：

- **真·轻量自托管**：本地开发基于 SQLite 60 秒零依赖启动；生产环境一套 `docker-compose.yml` 即可拉起 PostgreSQL (`pgvector`) + Redis + 可选 **OpenSandbox**。
- **全链路透明可控**：每轮对话遵循 **Layer 1 候选路由 → Layer 2 模型自主决策 → Run Inspector 透明观测**，高危工具支持人工审批挂起与恢复。
- **真实文档与产物交付闭环**：支持 50 MB / 50 万字符多格式文档（`.pdf` / `.docx` / `.pptx` / `.xlsx` / `.csv` / `.html`）、扫描件 PDF 视觉大模型 OCR、**Anthropic 标准 Skill 包导入**，以及 `.docx` / `.pdf` / `.pptx` / `.html` / `.xlsx` 等生成产物在线预览。
- **可治理的脚本容器沙箱**：自定义 Python / Bash 工具与 Skill 脚本支持在 **OpenSandbox** 临时隔离容器中按需拉起、用完即毁，内置并发背压、镜像白名单、单用户限流配额与持久化审计日志。
- **零额外容器观测看板 + 标准 OTLP 扩展**：开箱自带「分析与评测」看板（KPI、P95/TTFT、Token 成本、模型/Agent/工具健康度与差评一键回溯）；需要外接 **Langfuse / Arize Phoenix / OTLP** 时只需配置 `OTEL_ENABLED=True`，无需改动业务代码。

### 架构定位对比

| 维度 | Y-Point | 轻量聊天壳 *(如 OpenWebUI 风格)* | 重型编排套件 *(如 Dify 风格)* |
| :--- | :--- | :--- | :--- |
| **部署体量** | 本地 SQLite 60 秒启动；生产单份 Compose（`PostgreSQL + pgvector` + `Redis` + 可选 `OpenSandbox`） | 轻量单容器或少量容器 | 多容器集群（通常 8–12+ 服务，含独立向量库 / 对象存储 / Worker / 观测组件） |
| **编排与流式协议** | 原生 **PydanticAI** **智能体团队（Agent Team：对话一键招兵买马 / 顺序接力 SOP / 并行+门下省质检）** + **AG-UI SSE** + Redis 断线续传 + HITL 人工审批 + **Ask User 结构化提问澄清** + **运行中热注入补充上下文（Mid-Run Steering）** | 对话优先 UI + 插件/函数扩展 | 可视化拖拽 DAG / 低代码工作流编排 |
| **代码与脚本沙箱** | 可治理的 **OpenSandbox** 临时隔离容器（镜像白名单、并发背压、单用户配额、`/sandbox` 审计） | 基础代码解释器或宿主机执行 | 独立沙箱 / 代码执行服务 |
| **长文档与视觉 OCR** | 50 MB / 50 万字符多格式解析、按章节索引读取、视觉大模型 OCR 与 `pgvector` 混合检索 | 基础文件上传与切片 RAG | 内置知识库流水线（常配独立向量库） |
| **Skill 与产物预览** | **Anthropic 标准 Skill ZIP** 导入 + 桌面端非阻塞分屏 Canvas 预览（`.docx`/`.pdf`/`.pptx`/`.xlsx`/`.html`/`.md`） | Markdown 对话与轻量网页产物 | 插件市场与工作流文本/JSON 输出 |
| **可观测与评测** | 零额外容器内置 KPI / P95 / TTFT / Token / 差评回溯看板 + 一键 `OTEL_ENABLED=True`（Langfuse / Phoenix / OTLP） | 内置统计分析较精简 | 开箱提供基础日志，深度追踪依赖外接 Langfuse / OTLP 或商业版 |

> *个人多模型日常对话适合轻量聊天壳，非研发低代码拖拽编排适合重型工作流套件；如果你希望在精简自托管架构下获得工程化多 Agent 协同、受治理的脚本沙箱与开箱即用的观测闭环，**Y-Point** 是更直接的选择。*

---

## 界面预览

### 智能体团队控制台 —— 三大协作模式、岗位分工与开箱模板（`/teams`）
*将多位专家编组为有明确 `specialist`（执行专家）与 `reviewer`（门下省质检审核官）分工的专属 AI 团队：开箱内置 3 套即用模板，原生支持 `coordinator` 自由协调、`pipeline` 顺序接力 SOP（支持橙色「人工确认」断点）与 `parallel_review` 并行+质检审核（可配返工轮次），并统一挂载团队共享知识库与技能。*

![智能体团队控制台](docs/images/teams-console.png)

### 对话一键「招兵买马」建团队与内联快捷卡片（`/chat`）
*无需手动填表单，在对话中用自然语言说出岗位分工、协作模式与质检规则，主 Agent 自动调用 `create_agent_team` 批量招募新专家与门下省审校官、自动绑定当前会话，在顶部常驻团队横幅并在气泡下方渲染内联快捷卡片一键激活或跳转控制台。*

![对话一键招兵买马建团队](docs/images/chat-team-recruit.png)

### 团队顺序接力 SOP、门下省质检复核与 Run Inspector 审计（`/chat`）
*顶部固定团队横幅完整展示活跃团队成员、金色盾牌质检官与多阶段 SOP 流转条；各专家在隔离上下文中接力产出并经门下省质检审核官签发 `VERDICT: PASS`（不通过可自动打回返工），右侧 Run Inspector 完整透视主/子执行树、激活团队协议与路由明细。*

![团队 SOP 协作与 Run Inspector 审计](docs/images/chat-team-sop-collaboration.png)

### 输入框 `@Agent` 精确点名协同（`/chat`）
*在对话输入框键入 `@` 即时呼出带能力画像（领域标签、绑定工具 / 技能 / 知识库计数）的协同子 Agent 列表，支持单轮同时点名多位专家，按策略 B 自动评估适配度与诚实拒单补位。*

![输入框 @Agent 精确点名协同](docs/images/chat-mention-at.png)

### 输入框 `/` 快捷 Prompt 模板（`/chat`）
*行首键入 `/` 呼出按高频排序的个人与团队共享 Prompt 模板（内置 `/review`、`/prd`、`/summary`、`/sql`、`/translate` 及自定义业务模板），支持 `{{占位符}}` 自动高亮选中与默认 `@Agent` / 深度思考联动。*

![输入框 / 快捷 Prompt 模板](docs/images/chat-slash-prompts.png)

### 结构化交互式提问澄清 —— Ask User 多问题表单（`/chat`）
*基于 PydanticAI 原生 `CallDeferred(kind="question")`，需求存在关键歧义时安全暂停并弹出 Aether 交互卡片，支持单次抛出多题编号表单（单选 / 多选 / 自定义补充 / 文本回答 / 一键跳过）。*

![Ask User 多问题结构化澄清表单](docs/images/chat-ask-user-form.png)

### 对话内语义创建定时任务与快捷动作卡片（`/chat`）
*无需切换页面，直接在对话中用自然语言创建、查看、修改、暂停或删除定时自动化任务，并在聊天气泡下方自动呈现「立即试跑 / 暂停 / 管理任务」内联快捷卡片。*

![对话内语义创建定时任务](docs/images/chat-semantic-automation.png)

### 定时自动化任务与群机器人推送控制台（`/automations`）
*统一管理内置 APScheduler 异步调度作业（`Cron` / 固定间隔 / 单次触发），实时展示调度器运行状态、单任务防重入保护，以及飞书、企微、钉钉、Slack 与自定义 Webhook 推送记录。*

![定时自动化任务管理台](docs/images/automations-console.png)

### 运行检查（Run Inspector）—— 多 Agent 协同、Layer 1 路由与工具审计（`/chat`）
*在对话工作台右侧一键展开本轮全链路透视：主 / 子 Agent 3 层执行树、`@点名` 子 Agent 与 MCP / 知识库 / 技能 / 自定义工具 Layer 1 路由决策、分 Agent 任务拆解、工具调用耗时与摘要审计及关联产物。*

![运行检查 Run Inspector 多 Agent 路由与审计](docs/images/run-inspector.png)

### 运行记录（Execution Trace）查看树（`/runs`）
*随时回溯任意历史多 Agent 运行实例，直观查看主/子 Agent 嵌套深度（`深度 0 → 1 → 2`）、`@点名` 与 Layer 1 路由命中明细、任务拆解清单、工具调用审计及关联产物在线预览。*

![运行记录 Execution Trace 查看树](docs/images/execution-trace-tree.png)

### 内置「分析与评测」观测看板
*零额外容器开箱即用：总览 KPI、Token 成本、P95/TTFT 延迟、模型与 Agent 分布、工具健康度及差评一键回溯。*

![内置分析与评测看板](docs/images/runs-analytics.png)

### 沙箱治理、预制业务 Python 镜像与审计控制台（`/sandbox`）
*实时并发槽位监控、容器镜像白名单强校验、预制业务分析镜像模板（`yp-sandbox-py:3.12`，预装 `pandas`/`openpyxl`/`python-docx`/`pypdf`/`matplotlib` 等常用库，支持一键复制构建命令与预热），以及全链路执行与拦截审计日志。*

![沙箱治理与审计控制台](docs/images/sandbox-governance.png)

### Anthropic 标准 Skill 技能包中心（`/skills`）
*支持标准 Skill ZIP 包（`SKILL.md`、`references/`、`assets/`、`scripts/`）导入导出、自动匹配、团队共享与脚本人工审批策略。*

![Anthropic 标准 Skill 技能包中心](docs/images/skills-center.png)

### 知识库与混合检索中心（`/knowledge-bases`）
*支持多格式长文档与扫描件 Vision OCR 入库、独立 Embedding 向量模型绑定、团队共享、混合/语义/关键词召回策略配置及在线召回验证。*

![知识库与混合检索中心](docs/images/knowledge-bases.png)

### 团队成员管理与多用户隔离（`/users`）
*平台管理员专属用户管理控制台，支持多端/单端互踢登录策略、禁用与重置密码即时吊销会话与 API Key，以及跨账号私有资产隔离与受控团队共享。*

![团队成员管理与多用户隔离](docs/images/users-management.png)

### Y-Point Aether 双栏登录页（`/login`）
*清爽自托管入口，左侧呈现多 Agent 协同、OpenSandbox 与 Canvas 产物链路微缩舞台，支持浅色 / 深色主题一键切换。*

![Y-Point Aether 双栏登录页](docs/images/login-page.png)

---

## 核心能力

### 1. 多 Agent 协作、智能体团队（Agent Team）与 Run Inspector 透明观测
- **智能体团队（Agent Team：对话一键招兵买马 + 轻量 SOP + 门下省质检，`/teams` + `/chat`）**：支持按业务场景将多位专业 Agent 编组为专属 AI 团队，内置 3 套开箱模板（数据分析与汇报团队、长文档研报与方案评审团队、全天候情报调研与简报团队），提供 **3 大轻量协作模式** —— **`coordinator` 自由协调**、**`pipeline` 顺序接力 SOP**（支持任意阶段通过 `ask_user` 插入人工确认断点）与 **`parallel_review` 并行 + 门下省质检封驳**（显式区分 `specialist` 专家与 `reviewer` 质检审核官，支持 `PASS / REJECT` 审核闭环与可配置返工上限）。内置 5 个语义建队工具，支持在对话中一句话「招兵买马」批量创建新专家并编组（自动渲染内联 `TeamActionCards` 快捷卡片、顶部常驻团队横幅与 Run Inspector 团队审计）；团队统一共享知识库、Skill 与工作章程，同时严格保持各成员上下文隔离。
- **协调者 + 专家 Agent 委派**：按业务角色配置专属 Prompt、模型、工具、Skill 与知识库，支持动态委派协同或直接指定成员执行。
- **AG-UI SSE 流式与断线恢复**：实时展示思考过程、委派调用树、工具入参/出参与阶段进度，基于 Redis Streams / PubSub 支持刷新与断线续传。
- **高危工具人工审批（HITL）**：敏感操作可配置人工审批，执行到安全节点自动暂停，确认放行或驳回后从断点继续。
- **运行中动态补充上下文（Mid-Run Steering）**：支持在模型思考、调用工具或审批等待期间随时追加文本、图片或文档，基于 PydanticAI 原生 `enqueue`/`dequeue` 在下一步自动热注入并触发二次思考分段，不中断已完成工具进度，注入前支持一键撤回，并兼容 Redis 跨 Worker 广播。
- **结构化交互式提问澄清（Ask User，支持单题与单次多问题表单）**：当用户需求存在关键歧义或需方案拍板时，主 Agent 可调用内置 `ask_user` 工具（基于 PydanticAI 原生 `CallDeferred(kind="question")`）安全暂停并弹出 Aether 交互卡片，支持单题或一次抛出 2~6 个关联问题的编号表单（每题独立单选/多选/自定义补充/纯文本，支持部分跳过与一键全部跳过），恢复续跑时完整保留分段思考过程并与运行中补充上下文无缝联动。
- **编辑重发、无损分叉（Fork）与整段对话导出**：支持对任意历史用户消息行内编辑并在新分支重发（完整保留原会话不覆盖），支持从任意消息节点分叉探索（自动继承历史文档附件阅读能力并提供一键回溯原会话），以及一键导出或复制完整对话 Markdown（可选包含思考过程、工具调用摘要与产物清单）。
- **输入框 `@Agent` 精确点名与 `/` 快捷 Prompt 模板**：在对话输入框输入 `@` 即时呼出带能力画像（简介、标签、工具/技能/知识库概览）的协同子 Agent 列表，支持单轮同时点名多位专家并按策略 B 自动评估适配度与诚实拒单补位（Run Inspector 完整审计）；行首输入 `/` 呼出高频排序的个人/团队共享 Prompt 模板（内置 `/review`、`/prd`、`/summary`、`/sql`、`/translate`），支持 `{{占位符}}` 自动高亮选中及默认 `@Agent` / 思考模式联动。
- **内置联网搜索与网页正文抓取（零迁移开箱即用）**：内置 `web_search`（支持配置 Tavily / Brave / Serper / SearXNG 并自带 DuckDuckGo / Bing 零密钥自动降级兜底）与 `fetch_webpage`（带异步 DNS 与逐跳重定向 SSRF 防护、导航/脚本剥离、Markdown 表格与代码块保留及分页阅读），支持在对话输入框底部一键切换本轮联网开关与在 Agent 编辑页按角色配置默认状态。
- **定时自动化 Agent 任务与群机器人 Webhook 推送（对话语义创建 + `/automations`）**：支持**在对话中直接用自然语言创建、查看、修改、暂停/恢复、立即试跑或删除定时任务**（如「每天早上 8:30 联网汇总 AI 开源动态」「10 分钟后提醒我检查发布」），自动继承本轮 `@Agent` 点名并在聊天气泡内呈现一键试跑/暂停/跳转卡片；内置 APScheduler 异步调度器（`Cron` / 固定间隔 / 单次触发、防重入保护、独立会话或固定长会话模式、无人值守禁 `ask_user` 与防递归创建护栏），结果按「每次 / 仅异常 / 命中关键词」自动推送至**飞书（卡片 + HMAC）、企业微信、钉钉（Markdown + HMAC）、Slack 及自定义 Webhook（`X-YPoint-Signature`）**，凭据加密落库并强制 SSRF 校验。

### 2. 长文档分段索引、多格式知识库与视觉 OCR
- **统一多格式文档解析**：基于 PyMuPDF 与原生解析器将 `.pdf`、`.docx`、`.pptx`、`.xlsx`、`.csv`、`.tsv`、`.html`、`.md` 统一转为结构化 Markdown，单文件最高支持 **50 MB / 50 万字符**。
- **长文档目录与跨轮按需阅读**：对话上传长附件后自动持久化全文 sidecar 与章节目录索引，为 Agent 挂载 `get_attachment_outline`、`read_attachment_section`、`search_attachment`、`ocr_attachment_pages` 四个内置工具，避免上下文撑爆。
- **扫描件 PDF 视觉 OCR**：自动识别纯图片/扫描页，调用平台已配置的视觉大模型逐页 OCR 并合并回索引（对话附件与知识库入库均支持）。
- **混合检索与 pgvector 加速**：关键词召回 + PostgreSQL `pgvector` 原生余弦距离（`<=>`）向量检索（本地 SQLite 自动平滑降级为内存余弦计算）。

### 3. Anthropic 标准 Skill 包与通用产物预览
- **行业标准 Skill ZIP 导入**：兼容包含 `SKILL.md`、`references/`、`assets/`（Word 模板、Schema、样例数据）与可执行 `scripts/` 的标准技能包导入与版本管理。
- **多格式产物在线预览**：对话生成的 `.docx`、`.pdf`、`.pptx`、`.html`、`.xlsx`、`.csv`、图片、Markdown 与代码均支持在 Studio Ink 抽屉中直接预览与鉴权下载。

### 4. 自定义脚本工具、MCP 与 OpenSandbox 沙箱治理
- **自定义 `.py` / `.sh` 工具与 MCP 接入**：支持在线编写/试运行脚本工具，并统一接入 **Streamable HTTP** 与 **stdio MCP** 服务。
- **OpenSandbox 容器级隔离**：每次执行按需创建隔离容器并在结束后立即销毁（本地开发也支持零依赖 `subprocess` 模式）。
- **独立「沙箱治理」控制台（`/sandbox`）与预制业务 Python 镜像（方案 1）**：支持并发槽位背压排队、容器镜像白名单强校验（内置预装 `pandas`、`openpyxl`、`python-docx`、`pypdf`、`httpx`、`matplotlib` 等常用库的 `yp-sandbox-py:3.12` 镜像模板，可通过 `bash scripts/build_sandbox_image.sh --mirror` 一键构建免运行时装包）、单用户分钟频控与每日配额、一键镜像预热，以及 `yp_sandbox_audit` 全链路审计日志查询。

### 5. 内置运行分析看板与可选 OTLP / Langfuse 导出
- **零额外容器观测看板**：在「运行记录 → 分析与评测」查看 1/7/30 天核心 KPI（成功率、入/出/总 Token、平均与 P95 耗时、TTFT、好评率）、模型/Agent/工具健康度分布，以及近期差评一键「回到会话」复盘。
- **按需无缝对接外部观测生态**：默认 `OTEL_ENABLED=False` 零额外开销；配置 `OTEL_ENABLED=True` 后通过 PydanticAI 原生 OpenTelemetry 导出完整链路至 Langfuse、Arize Phoenix 或任意 OTLP Collector，并支持用户点赞/点踩评分异步同步至 Langfuse Score。

### 6. 多协议模型中心、多用户团队隔离与生产安全
- **7 大模型协议统一纳管与主备自动降级**：支持 OpenAI、Anthropic、Google Gemini、DeepSeek、Azure OpenAI、AWS Bedrock 及 OpenAI 兼容网关（Ollama、vLLM、通义千问、Moonshot 等），支持模型探测、健康检查及单 Agent 主备模型自动降级（`fallback_model_uid`，超时/429/上游异常无感切换）。
- **OpenAI 兼容 Agent 网关（`/v1/models` & `/v1/chat/completions`）**：将平台中已绑定知识库、Skill、MCP 与子 Agent 的每个 Agent 暴露为标准 OpenAI 模型（`yp-agent/<code>`），凭个人 `yp_sk_` API Key 即可一行接入 Cursor、Cherry Studio、Continue 或任意 OpenAI SDK（支持流式/非流式、`reasoning_content`、`stream_options.include_usage` 及可选 `X-Session-Uid` 续聊）。
- **轻量团队多用户与统一共享**：提供平台管理员专属「用户管理（`/users`）」控制台、自助修改密码、禁用/重置密码即时吊销会话与 API Key；会话、运行记录、自动匹配池默认按账号严格隔离，同时支持管理员对模型供应商、工具、MCP、技能与知识库一键开启「团队共享」（普通成员只读可用且彻底屏蔽敏感凭据）。
- **开箱安全边界**：Fernet 静态加密供应商与 MCP 凭据、HttpOnly Cookie 会话认证、登录防爆破限流、修改上游地址防凭据窃取、DOMPurify 产物预览消毒、个人 `yp_sk_` API Key 管理，以及生产环境默认关闭调试与 Swagger 文档。

---

## 系统架构

```mermaid
flowchart LR
    Browser["React 18 Studio Ink 工作台"] <-->|"HTTP / AG-UI SSE"| Proxy["Nginx / Vite 代理"]
    Proxy <--> API["FastAPI + PydanticAI 运行时"]
    API <--> DB[("PostgreSQL (pgvector) / SQLite")]
    API <--> Redis[("Redis (SSE Streams / 限流 / 缓存)")]
    API --> LLM["模型与视觉供应商 (OpenAI / Anthropic / Gemini / Ollama ...)"]
    API --> MCP["MCP 服务 (HTTP / stdio)"]
    API --> Sandbox["OpenSandbox 控制面 / 本地 Subprocess"]
    API --> Storage[("文件与产物存储 (上传附件 / Sidecar / Skills)")]
    API -.->|"可选 OTEL_ENABLED=True"| OTel["Langfuse / Arize Phoenix / OTLP 后端"]
```

---

## 快速开始

### 方式一：Docker Compose 生产一键部署（推荐）

需提前安装 **Docker Engine / Desktop** 与 **Docker Compose v2**。

```bash
git clone https://github.com/ExileLine/y-point.git
cd y-point

# 1. 复制生产环境变量模板
cp .env.docker.example .env.docker

# 2. 生成强随机密钥并填入 .env.docker
python3 -c 'import secrets; print("SECRET_KEY=" + secrets.token_urlsafe(48))'
python3 -c 'from cryptography.fernet import Fernet; print("CREDENTIAL_ENCRYPTION_KEY=" + Fernet.generate_key().decode())'
```

编辑 `.env.docker`，填好 `SECRET_KEY`、`CREDENTIAL_ENCRYPTION_KEY` 与 `POSTGRESQL_PASSWORD` 后启动：

```bash
# 标准生产栈（PostgreSQL + pgvector + Redis + FastAPI + Nginx/React）
docker compose --env-file .env.docker up -d --build

# 如需同时启动 OpenSandbox 容器级脚本沙箱（需在 .env.docker 设置 SCRIPT_SANDBOX_MODE=opensandbox 与 OPENSANDBOX_API_KEY）
docker compose --profile opensandbox --env-file .env.docker up -d --build
```

验证服务健康并打开页面：

```bash
curl -fsS http://localhost:8080/api/v1/health
```

- **Web 入口**：`http://localhost:8080`（可通过 `.env.docker` 中 `FRONTEND_PORT` 调整）
- **首次默认管理员**（当 `DEV_SEED_ENABLED=True` 时自动创建）：`admin` / `admin123` —— 首次登录后请及时修改密码并将 `DEV_SEED_ENABLED` 改为 `False`。

> 更多 HTTPS 反代配置、容器连接宿主机 Ollama（`host.docker.internal`）与安全加固详见 [部署与运维指南](docs/DEPLOYMENT.md)。

---

### 方式二：本地开发启动（零容器 SQLite 模式）

需本地安装 **Python 3.12+**、[`uv`](https://docs.astral.sh/uv/) 与 **Node.js 20+**。

```bash
git clone https://github.com/ExileLine/y-point.git
cd y-point

# 1. 安装后端依赖并初始化本地 SQLite 数据库
uv sync
cp .env.example .env.development
.venv/bin/alembic upgrade head
.venv/bin/python local_run.py
```

另开终端启动前端开发服务：

```bash
cd web
npm install
npm run dev
```

- **前端页面**：`http://localhost:5173`
- **接口文档**（开发模式）：`http://127.0.0.1:8000/docs`

---

## 可选开启 OTLP / Langfuse 全链路导出

内置「分析与评测」看板默认开箱即用，不依赖任何外部组件。若后续需要对接专业链路追踪平台，只需安装 2 个可选依赖：

```bash
uv add opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
```

并在 `.env.development` 或 `.env.docker` 中开启：

```env
OTEL_ENABLED=True
OTEL_SERVICE_NAME=y-point

# 方式 A：对接 Langfuse（自动推导 OTLP 端点与 Basic Auth，并异步同步点赞/点踩评分）
LANGFUSE_HOST=https://cloud.langfuse.com
LANGFUSE_PUBLIC_KEY=pk-lf-xxxx
LANGFUSE_SECRET_KEY=sk-lf-xxxx

# 方式 B：对接 Arize Phoenix / Jaeger / Tempo 或任意 OTLP Collector
# OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:6006/v1/traces
```

---

## 目录结构与技术文档

```text
.
├── app/
│   ├── api/v1/          # FastAPI 路由（AG-UI、会话、智能体团队、Agent、工具、Skill、知识库、运行、沙箱治理、用户管理）
│   ├── core/            # 配置、鉴权、凭据加密、OTel 遥测、中间件与生命周期
│   ├── models/          # SQLAlchemy 2.0 异步数据模型
│   ├── runtime/         # 多 Agent 执行引擎、Layer 1/2 路由、OpenSandbox 与沙箱治理
│   └── services/        # 多格式文档与 OCR 解析、pgvector 检索、观测聚合与产物管理
├── migrations/          # Alembic 数据库迁移脚本
├── web/                 # React 18 + TypeScript + Ant Design（Studio Ink 极简工作台）
├── tests/               # Pytest 端到端运行时与 API 自动化测试套件
├── docs/                # 架构设计、部署运维与开发规范文档
└── docker-compose.yml   # 生产编排文件（支持可选 opensandbox profile）
```

| 文档 | 说明 |
| --- | --- |
| [部署与运维指南](docs/DEPLOYMENT.md) | 本地开发、Docker Compose 生产部署、HTTPS 与 Ollama 互通 |
| [多 Agent 运行时设计](docs/MULTI_AGENT_RUNTIME_DESIGN.md) | 执行模型、委派机制、AG-UI 流式协议与 Run Inspector |
| [Agent 配置体系设计](docs/AGENT_CONFIG_DESIGN.md) | Agent、Tool、Skill、MCP 与知识库配置契约 |
| [后端开发规范](docs/BACKEND_GUIDELINES.md) | FastAPI、SQLAlchemy 2.0 Async、Alembic 与 Ruff 规范 |
| [前端设计规范](docs/FRONTEND_GUIDELINES.md) | Studio Ink 视觉令牌、TypeScript 严格校验与组件约定 |

---

## 参与贡献与开源协议

欢迎通过 [GitHub Issues](https://github.com/ExileLine/y-point/issues) 反馈问题、提出建议或提交 Pull Request。提交前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)，并建议在本地完成校验：

```bash
.venv/bin/ruff check app tests
.venv/bin/pytest -q
npm --prefix web run typecheck && npm --prefix web run build
```

本项目采用 [MIT License](LICENSE) 开源协议。

<div align="center">

如果 Y-Point 对你有帮助，欢迎在 GitHub 点一个 **Star** 支持一下！

</div>
