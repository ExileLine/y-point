# Y-Point 文档

[返回项目首页](../README.md)

本目录按使用任务组织文档。首次接触项目建议先完成 Docker 启动和一次模型对话，再按需阅读接口与实现细节。命令默认在仓库根目录执行，文中源文件路径也相对于仓库根目录。

## 从这里开始

| 你想做什么 | 从哪里开始 |
| --- | --- |
| 运行服务及脚本工具沙箱 | [项目快速开始](../README.md#快速开始)，首次部署与后续更新均携带 `--sandbox`。 |
| 部署到内网服务器，设置端口或 HTTPS | [部署手册](deployment-guide.md) |
| 修改代码并运行开发服务 | [本地开发](local-development.md)，完成环境准备后运行 `uv run yp dev`，已激活项目环境时可用 `yp dev`。 |
| 选择命令入口与查阅参数 | [统一 CLI](cli.md#安装与入口)，对照 `uv run yp`、激活环境后的 `yp` 与 `python3 -m ypoint_cli`。 |
| 预览沙箱镜像引用并清理未引用标签 | [镜像引用预览与清理](cli.md#沙箱镜像引用预览与清理) |
| 配置管理员、供应商与模型，签发个人 API Key | [认证、授权与模型配置](authentication-and-models.md) |
| 调整附件容量、超时、Token 与预算 | [配置与运行限额](configuration.md) |
| 备份恢复部署或轮换凭据主密钥 | [迁移、升级、备份与恢复](deployment.md#迁移升级备份与恢复) · [凭据主密钥轮换](deployment.md#凭据主密钥轮换) |
| 了解代码组织与核心对象 | [架构与业务](architecture.md) |

## 使用与接口

| 文档 | 内容 |
| --- | --- |
| [Run、会话与实时恢复](runs-and-sessions.md) | 运行与检查点、会话模型、SSE、历史消息、产物、失败续聊与操作分支；安全暂停与补充指示、提交前上下文预检、附件重读分支和 Agent 配置版本。 |
| [执行历史与 Execution Trace](runs-and-sessions.md#执行历史与-execution-trace) | 会话和平台历史、成功率口径、追踪权限与逐次模型调用。 |
| [Workflow](workflows.md) | 固定步骤的草稿、发布、版本和运行，以及如何查看工作区交付。 |
| [AG-UI 1.0 与处理过程](ag-ui.md) | 标准提交、审批与恢复、工具活动及[工作区协作派发](ag-ui.md#自动匹配与多方协作)。 |
| [文件存储与附件](artifacts.md) | 上传与下载、存储后端、授权、保留期限和开发环境清理。 |
| [Skill 文件包与报告模板](skills.md) | 草稿与发布、Agent Skills 标准格式、脚本、固定版本、本轮选择与按需加载、DOCX 模板及字段契约。 |
| [Tool、脚本沙箱与 MCP](tools.md) | Tool 生命周期、依赖准备、异步试运行、Tool、Skill 脚本与 MCP 只读工具的结果缓存、版本退役、执行链、离线 wheel、MCP OAuth 与表单询问、授权和治理。 |
| [知识库与检索](knowledge-base.md) | 文档格式、PDF/OCR、索引发布与按文档增量复用、混合检索与模型重排、命中片段前后文补读、pgvector、引用、删除与恢复。 |
| [个人记忆](personal-memory.md) | 手动管理、适用范围、开关、更正历史、冲突确认、别名、导出与彻底清除。 |

各主题保留接口路径、示例、状态与错误边界。在线 OpenAPI 需要启动开发 API 后访问 `/docs`；生产配置默认关闭接口文档。

## 开发与运维

| 文档 | 内容 |
| --- | --- |
| [贡献指南](../CONTRIBUTING.md) | 开发步骤、代码与文档约定、验证和 PR 说明。 |
| [统一命令行与项目配置](cli.md) | `yp` 全部子命令的 `-h` / `--help` 入口、部署参数、轻量模块入口和 `pyproject.toml` 配置解释。 |
| [数据库迁移与测试](testing.md) | Alembic、结构检查、定向回归与静态检查。 |
| [Docker 部署逐步讲解](deployment-walkthrough.md) | 从 Dockerfile、Shell 入口到 Compose、数据卷、资源与日志。 |
| [部署架构与配置参考](deployment.md) | 进程、环境、沙箱权限、日志、迁移、升级、备份恢复、凭据主密钥轮换与剩余边界。 |
| [DeepAgents 兼容说明](deepagents-compatibility.md) | 固定依赖与适配范围。 |
| [运行时契约](m3-runtime-contract.md) | Run 执行、持久化、实时流及恢复约定。 |
| [Tool 治理契约](m5-governance-contract.md) | 权限、审批、外部写、并发与资源治理。 |
| [知识库契约](m6-knowledge-contract.md) | 知识索引、检索与 Agent 接入约定。 |

## 前端实现参考

- [Agent 目录与 Studio](web-agent-page.md)、[供应商与模型管理](web-model-catalog-page.md)、[Playground 与会话工作台](web-sessions-page.md)、[知识库页面](web-knowledge-page.md)。
- [前端设计规范](../FRONTEND_GUIDELINES.md)：Token、布局、组件、状态反馈、样式与验收的统一约定。
- [设计简报](web-design-brief.md)、[布局规范](web-layout-spec.md)、[组件约定](web-component-guidelines.md)。

## 设计与调研

以下资料保留当前设计约束与参考来源，当前操作和接口以各专题为准。

- [Docker 部署调研](deployment-research.md)。
- [AG-UI 协议与 SDK 参考](ag-ui-protocol-research-20261117.md)；当前实现见 [AG-UI 接口与处理过程](ag-ui.md)。

## 维护约定

专题文档维护当前接口、配置、使用限制和排查步骤。接口变更时同步更新示例和模块职责。弃用接口应标明适用范围及替代入口。
