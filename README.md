<p align="center">
  <img src="web/public/brand-icon.png" alt="Y-Point 标识" width="80" height="80" />
</p>

# Y-Point

**可自行部署的 AI Agent 运行平台，覆盖 Agent 配置、调试、多方协作和执行追踪。**

Y-Point 提供 React 工作台和 FastAPI 服务端。开发者可在 Agent Studio 配置模型、知识库、Skill、Tool 和运行预算，在 Playground 调试多轮会话与工具调用，将可重复的任务发布为 Workflow。独立 Worker 执行任务，浏览器通过 AG-UI 1.0 和 SSE 展示公开执行过程、恢复会话及处理审批。执行历史可追踪到单次 Run 及其模型调用。

[快速开始](#快速开始) · [文档](docs/README.md) · [部署手册](docs/deployment-guide.md) · [参与贡献](CONTRIBUTING.md) · [MIT 许可证](LICENSE)

## 核心能力

| 能力 | 说明 |
| --- | --- |
| 多模型接入 | 支持 OpenAI、兼容 OpenAI 协议的服务、Anthropic、Ollama、Azure OpenAI、Gemini 和 Bedrock，提供模型发现、能力验证及用量记录。可为主模型配置备用模型，主模型在返回数据前连续失败时，本轮在同一预算内改用备用模型。嵌入模型支持 Ollama、OpenAI 兼容、Azure OpenAI、Gemini 和 Bedrock Titan。 |
| Agent Studio 与 Playground | Agent 目录默认显示卡片，支持表格视图和指定用户共享。Studio 分区管理提示词、模型、工具、知识库和预算，并提供个人记忆入口；配置保存为历史版本，可回滚到任一版本，系统指令可用私有评测数据集比较各版本效果。Playground 可选择本人或获共享的 Agent，进入会话查看流式响应、审批、执行阶段和文件，会话可切换模型，每轮可临时选择 Skill 与 MCP 连接。 |
| 工作区对话 | 支持自动匹配、指定 Agent 和多方协作。消息开头写 `@名称：`、成员全名或别名加冒号/逗号（如「财务，核对退款」）即可直接指派成员，轮次卡片标出「点名命中」「职责匹配」等路由理由。成员较多时先按能力关键词召回候选，配置嵌入模型后可叠加向量排序。自动匹配可回退到普通模型对话。路由、成员执行和汇总共用轮次调用次数，部署还可设置整轮、用户日/月和组织日 Token 额度；配置了额度时模型调用先预留、再按上游报告的用量结算，未配置时不写预留明细。多方任务可交接已授权的前序答复和文件，汇总中的摘录可一键定位并高亮成员原答。财务对账按统一口径复算多方数值。页面通过一条实时状态流接收轮次和成员过程。 |
| Workflow | 手动配置 1～20 个串行 Agent 步骤，选择通用或财务对账交付，保存草稿并发布。运行时固定发布版本，按请求 ID 防止重复派发，并在工作区对话中查看步骤与交付；步骤调用上界超过整轮额度时编辑页给出提示。 |
| 知识库与可追溯检索 | 处理文本、Office、PDF、HTML 和配置文件，支持本地 OCR、关键词与向量混合检索，区分原文证据与模型解释。关键词通道设词项覆盖下限，手动检索可选模型重排；Agent 可补读命中片段前后的相邻段落，取回跨段的条款或表格。更新单个文档时只重新处理该文档，其他文档直接复用原片段与向量。PostgreSQL 可选用 pgvector 原生列与 HNSW 索引。旧索引代按保留规则自动回收，固定评测集在 CI 中回归检索质量。 |
| Skill 与报告模板 | 以 Anthropic Agent Skills 格式管理可版本固定的 Skill 文件包、参考资料和脚本，`allowed-tools` 限定本轮可用工具，标准 ZIP 可直接导入，已命中的包内脚本按固定版本执行。Agent 可关联任意数量的 Skill，模型也可按需搜索并只读加载未绑定的 Skill。通过 DOCX 模板与字段契约交付报告。 |
| Tool 与 MCP | 运行沙箱中的 Python/Bash Tool，或接入 Streamable HTTP 和受控 stdio MCP 服务。支持按连接授权工具子集、固定版本、调用预检、审批、按需加载工具 Schema 和大结果私有留存。脚本试运行由 Worker 异步执行；私有只读脚本、Skill 脚本和所有者明确声明的 MCP 只读工具可按版本开启结果缓存。MCP 连接支持 OAuth 2.1 按用户授权和工具执行中的表单询问；无状态 HTTP 连接在会话丢失后自动重新握手；只读工具出错时把错误交回模型自行处理，结果未知的外部写仍停止本轮并提示人工核对。 |
| 个人记忆与文件交付 | 按适用范围使用及管理个人记忆。提炼内容与已有记忆冲突时先显示「待确认」，可为记忆设置别名，并导出全部有效记忆。会话支持上传附件、授权读取本会话文件、预览和下载生成产物。 |
| 运行控制 | 新 Run 默认限制累计执行时间和模型、工具调用次数，排队与等待审批时不计时；提交前估算上下文，超出模型窗口时直接拒绝，不进入队列。普通会话可在安全节点暂停并补充指示，模型也可向用户提问后从原处继续；工具审批默认 24 小时到期，到期后释放会话。Worker 停止时在宽限期内完成在途任务。送入模型的工具结果、检索片段、附件和前序交付统一标注来源，与用户指令分开。 |
| 概览与执行追踪 | 概览展示 Agent 和选定会话的活动。Execution Trace 展示 Run 状态、耗时、已报告 Token、公开事件、工具调用及脱敏的模型请求尝试。管理员另可查看平台执行统计、历史和 Worker 队列状态。请求 ID 贯穿 API 与 Worker 日志，日志可输出为 JSON 行；模型调用可选按 OTLP/HTTP 导出到外部观测系统。 |
| 账号与部署安全 | 访问令牌 15 分钟有效，刷新令牌轮换并在重用时撤销会话；外部程序可使用个人 API Key 调用执行接口。登录按来源限流，操作审计记录请求 ID、来源 IP 和业务资源。凭据加密主密钥可轮换。Web 统一发送安全响应头，生产环境默认关闭调试与接口文档，并拒绝仓库内置的开发密钥。 |
| 备份与恢复 | `yp backup` 在同一停写窗口收集数据库、Redis、私有配置、文件和证书，`yp restore --verify` 还原到隔离的 Compose 项目并核对。 |

功能与使用边界见 [架构与业务概览](docs/architecture.md)、[Workflow](docs/workflows.md) 和 [会话与运行](docs/runs-and-sessions.md)。

## 快速开始

推荐先使用 Docker 在自己控制的本机运行，以下命令包含 Python/Bash Tool 与 Skill 受管脚本所需的沙箱。需要已启动的 Docker Engine/Desktop、Docker Compose 插件 v2.24+ 和 Python 3.12+；无需在宿主机安装项目的 Node/Python 依赖。

```bash
git clone https://github.com/ExileLine/y-point.git
cd y-point

# 首次部署：构建应用和脚本沙箱镜像、启动服务，并交互创建首位管理员。
python3 -m ypoint_cli deploy --sandbox --create-admin admin
```

项目提供三种等价的命令入口，按宿主机环境选择其中一种即可：

| 环境 | 首次部署命令 | 使用条件 |
| --- | --- | --- |
| 仅使用 Docker 部署 | `python3 -m ypoint_cli deploy --sandbox --create-admin admin` | 在源码根目录运行，只需 Python 标准库，无需安装应用依赖。 |
| 使用 uv 的开发环境 | `uv run yp deploy --sandbox --create-admin admin` | 在源码根目录运行，`uv run` 使用项目虚拟环境，可能先同步应用依赖；开发环境可先执行 `uv sync --locked`。 |
| 已激活项目虚拟环境 | `yp deploy --sandbox --create-admin admin` | 已执行 `uv sync --locked` 安装项目，并激活虚拟环境，例如 `source .venv/bin/activate`。 |

三种入口调用同一套 CLI 实现，后续的子命令与参数一致。例如，显式使用 HTTP 部署可执行 `uv run yp deploy --sandbox --http`，也可换用 `yp deploy --sandbox --http` 或 `python3 -m ypoint_cli deploy --sandbox --http`。

**`--sandbox` 是脚本工具和 MCP stdio 容器执行的必要参数**：它为 Worker 接入宿主 Docker，用于脚本依赖准备、试运行及正式执行，API 只把试运行排入队列；只部署聊天、知识库和内置文件生成时可省略，Python/Bash Tool、Skill 受管脚本与 MCP stdio 将不可用。此方式适用于受信任的本机或单机环境，正式多租户隔离要求见[沙箱部署说明](docs/deployment-guide.md#可选本机脚本沙箱)。

启动后打开 **http://127.0.0.1:18080**，使用刚创建的管理员账号登录。密码在终端中输入，不作为命令参数传递。新部署默认 HTTP，不需要证书；已有部署保留原协议和配置。

首次登录后：

1. 在模型管理中创建供应商连接，录入或发现模型，并验证所需能力。
2. 在 Agent Studio 创建 Agent，选择可用模型，按需关联知识库、Skill、Tool 或 MCP 连接。
3. 在 Playground 选择 Agent 并创建会话，发送消息或上传资料，从对话过程或执行历史打开 Run 详情。
4. 在工作区对话尝试自动匹配或多方协作。需要重复执行固定分工时，从 Workflow 目录创建、发布并运行。

后续更新使用相同入口运行 `deploy --sandbox`，已有管理员无需重复创建。例如，uv 环境执行：

```bash
uv run yp deploy --sandbox
```

纯 Docker 宿主机使用 `python3 -m ypoint_cli deploy --sandbox`；已激活项目虚拟环境时可使用 `yp deploy --sandbox`。**沙箱开关不会自动记住，后续部署继续带 `--sandbox`；遗漏会按基础配置重建服务并移除脚本执行所需的 Docker 接入。** 如果之前已省略它部署，现在重新运行带 `--sandbox` 的命令即可补开，无需再次创建管理员；请在无运行中任务时更新。首次构建需要访问基础镜像和依赖源；实际模型使用需要可访问的供应商或本地模型服务。

| 使用场景 | 入口 |
| --- | --- |
| 内网服务器部署、对外端口和可选 HTTPS | [部署手册](docs/deployment-guide.md) |
| 启用本机脚本沙箱 | [沙箱部署说明](docs/deployment-guide.md#可选本机脚本沙箱) |
| 修改代码并启动开发服务 | [本地开发](docs/local-development.md) |
| 手动部署并理解 Dockerfile / Compose | [部署步骤](docs/deployment-guide.md#3-手动部署理解一键脚本执行的步骤) · [逐步讲解](docs/deployment-walkthrough.md) |

`deploy --sandbox` 在服务健康后默认清理无引用的历史沙箱标签，保留当前镜像和所有明确的历史版本引用；构建失败或引用核对未通过时不删除。自动清理失败只提示，不改变已成功的部署；追加 `--prune-sandbox-images` 可要求清理失败返回非零退出码，追加 `--no-prune-sandbox-images` 可关闭清理。单独检查使用 `python3 -m ypoint_cli sandbox-images`，确认后追加 `--apply`；三种入口 `python3 -m ypoint_cli`、`uv run yp`、`yp` 的参数一致。未记录镜像且已禁止执行的旧版本会单独提示，不再阻止无引用镜像回收。适用范围见 [沙箱镜像清理](docs/cli.md#沙箱镜像引用预览与清理)。

## 本地开发

修改代码并启动开发服务时，先按 [本地开发指南](docs/local-development.md) 完成 Python/前端依赖安装、私有配置、数据库迁移及管理员初始化，再在项目根目录运行：

```bash
uv run yp dev
```

已激活项目虚拟环境时也可运行 `yp dev`；模块入口为 `python3 -m ypoint_cli dev`。开发模式需要 uv、应用依赖、Node.js 和前端依赖。该命令统一启动 API、worker 和 Web，按 `Ctrl+C` 停止三项服务；默认 API 端口为 `7769`，Web 从 `5173` 起选择可用端口，以终端输出为准。

## 命令帮助

`yp -h` 查看命令总览；各子命令的参数需分别查看。已安装项目并激活虚拟环境时，可直接执行：

```bash
yp -h                    # 命令总览与公共参数
yp dev -h                # 本地开发服务启动帮助
yp deploy -h             # 一键部署参数，包括沙箱镜像清理选项
yp init -h               # 私有部署配置初始化参数
yp compose -h            # Compose 包装入口的参数与转发方式
yp sandbox-images -h     # 沙箱镜像引用预览与安全清理
yp verify-deployment -h  # 已有部署的检查参数
yp backup -h             # 备份数据库、Redis、配置、文件与证书
yp restore -h            # 还原备份并可选隔离校验
yp rotate-credentials -h # 凭据加密主密钥轮换
```

所有帮助命令中的 `-h` 均可写为 `--help`。uv 环境使用 `uv run yp <子命令> -h`；纯 Docker 宿主机在源码根目录使用 `python3 -m ypoint_cli <子命令> -h`，例如 `uv run yp deploy -h` 或 `python3 -m ypoint_cli deploy -h`。查看帮助不会启动服务、执行部署或清理镜像。

三种入口的完整帮助对照见 [查看命令帮助](docs/cli.md#查看命令帮助)；参数含义及 `pyproject.toml` 配置解释见 [统一命令行与项目配置](docs/cli.md)。

## 系统架构

```mermaid
flowchart LR
    Browser["React 工作台"] <-->|HTTP / SSE| Web["Nginx 或 Vite 开发代理"]
    Web <--> API["FastAPI · 认证、资源、AG-UI 与运行查询"]
    API <--> DB[("业务数据库 · 队列、会话、Workflow、Run 与事件")]
    Worker["独立 Worker · 领取任务、执行 Agent、构建索引"] <--> DB
    Worker --> Models["模型供应商 / 本地模型"]
    Worker --> Tools["Tool 沙箱 / MCP / Skill / 知识检索"]
    Worker <--> Checkpoints[("LangGraph 检查点")]
    API --> Files[("私有文件存储")]
    Worker --> Files
    API -.-> Redis[("Redis · 可选工具结果缓存")]
    Worker -.-> Redis
```

API 校验身份和资源权限，并在业务数据库中保存请求、排队状态和事件。Worker 通过数据库租约领取任务，执行时持续记录状态。PostgreSQL 部署中，Worker 领取时跳过其他事务已锁定的 Run，事件提交后由数据库通知唤醒 SSE 观察端。浏览器可在断线后通过快照和 SSE 游标继续观察，已完成消息和文件引用从服务端历史读取。

生产支持 PostgreSQL，本地开发默认使用 SQLite，MySQL 保留兼容入口。LangGraph 检查点独立配置，保存多轮执行状态。私有文件正文在本地目录或 S3，下载和预览逐次授权。默认 Docker 部署同时提供启用认证和持久化的 Redis，用于脚本、Skill 脚本和 MCP 只读工具的可选结果缓存；Run 队列、租约和工作区额度均由业务数据库维护。各数据库的调度和通知差异见[部署文档](docs/deployment.md#数据库支持范围)。

主要技术：Python 3.12+、FastAPI、SQLAlchemy / Alembic、DeepAgents / LangGraph、React、TypeScript、Ant Design、Vite。模块职责与数据边界见 [架构文档](docs/architecture.md)；前端设计与编码约定见 [前端设计规范](FRONTEND_GUIDELINES.md)。

## 文档导航

按任务阅读的完整目录见 **[文档总览](docs/README.md)**。

| 主题 | 文档 |
| --- | --- |
| 安装、开发与部署 | [统一 CLI 与参数](docs/cli.md) · [本地开发](docs/local-development.md) · [部署手册](docs/deployment-guide.md) · [部署配置参考](docs/deployment.md) |
| 配置与模型 | [运行限额与参数](docs/configuration.md) · [认证、授权与模型](docs/authentication-and-models.md) |
| 对话与文件 | [Run、会话与恢复](docs/runs-and-sessions.md) · [AG-UI 与处理过程](docs/ag-ui.md) · [文件存储与附件](docs/artifacts.md) |
| Agent 调试与编排 | [Agent Studio](docs/web-agent-page.md) · [Playground 与会话工作台](docs/web-sessions-page.md) · [Workflow](docs/workflows.md) |
| 扩展助手能力 | [Skill 与报告模板](docs/skills.md) · [Tool、沙箱与 MCP](docs/tools.md) · [知识库与检索](docs/knowledge-base.md) |
| 开发与验证 | [架构与模块](docs/architecture.md) · [数据库与测试](docs/testing.md) · [贡献指南](CONTRIBUTING.md) |

对话提交、审批恢复与公开历史统一使用 AG-UI；当前入口、Run 查询与控制接口及兼容规则见[接口兼容边界](docs/ag-ui.md#接口兼容边界)。

开发环境启动后可在 API 的 `/docs` 查看交互式接口文档。具体接口、参数、授权和错误边界以专题文档及当前接口契约为准。

## 使用边界

- 自行部署不等于离线运行。模型请求按供应商配置发送，调用可能产生费用；OCR 使用本地引擎，模型能力与实际效果需按任务验证。
- 脚本 Tool 需要显式启用 Docker 沙箱。本机方案让受信任的 Worker 接入宿主 Docker，正式多租户执行需要单独设计执行引擎与隔离，详见 [权限边界](docs/deployment.md#启用本机真实脚本沙箱)。
- 正式使用前，请验证实际模型、业务文件、目标容量以及数据库与文件备份恢复。数据、日志和升级要求见 [部署手册](docs/deployment-guide.md)。

## 参与贡献

欢迎通过 [Issues](https://github.com/ExileLine/y-point/issues) 反馈可复现问题、讨论需求，或提交 Pull Request。

开始前请阅读 [贡献指南](CONTRIBUTING.md)，了解开发环境、代码约定、验证方法和提交说明。报告问题时请移除密钥、令牌、私有文档和个人数据。

## 许可证

本项目采用 [MIT License](LICENSE)。
