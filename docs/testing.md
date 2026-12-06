# 数据库迁移与测试

执行数据库结构检查、定向回归和静态检查。

[文档总览](README.md) · [项目首页](../README.md)

## 数据库与测试

SQLAlchemy 模型在 `app/models` 注册，Alembic 以其元数据管理业务表。部署前以 `uv run alembic heads` 查看源码中的迁移头，以 `uv run alembic current` 查看目标库当前版本。备份后运行 `uv run alembic upgrade head` 和 `uv run alembic check`。应用启动时会检查业务模型需要的表和列。业务数据可选择 SQLite、MySQL 或 PostgreSQL，Checkpointer 独立配置。

常用验证命令：

```bash
uv run pytest -q
uv run alembic check
uvx ruff check app ypoint_cli migrations tests scripts sandbox local_run.py
uvx ruff format --check app ypoint_cli migrations tests scripts sandbox local_run.py
```

`ypoint_cli/` 是统一命令实现。部署测试通过 `python -m ypoint_cli` 验证真实命令入口，CLI 专项另覆盖安装后的 `yp` 和外部工作目录调用。开发环境可使用 `uv run yp`，已安装项目并激活虚拟环境后可直接使用 `yp`；参数与模块入口一致。以下只显示部署帮助，不启动服务、不构建镜像，适合核对本地入口：

```bash
uv run yp deploy --help
# 已安装项目并激活虚拟环境后的等价命令：yp deploy --help
# 源码根目录的标准库入口：python3 -m ypoint_cli deploy --help
```

开发服务启动使用 `uv run yp dev` 或激活环境后的 `yp dev`；配置和前端依赖按[本地开发](local-development.md)准备。已有部署检查使用 `uv run yp verify-deployment --sandbox`（或激活环境后的 `yp verify-deployment --sandbox`），需先有可访问的部署；该检查会请求部署服务，与上面的只读帮助命令不同。完整参数、入口条件及打包配置见[命令行说明](cli.md#安装与入口)。

代码与提交约定见[贡献指南](../CONTRIBUTING.md)。

## 按变更范围验证

先运行覆盖当前变更的测试文件，例如部署入口修改可运行：

```bash
uv run pytest -q tests/test_cli.py tests/test_deploy_all.py tests/test_deployment.py tests/test_dev_launcher.py tests/test_sandbox_image_retention.py tests/test_sandbox_safety.py
```

前端类型与生产构建：

```bash
npm --prefix web ci
npm --prefix web run build
```

`web/package.json` 中的 `verify:*` 是按功能划分的浏览器脚本，需要可访问的前端地址与本机 Chrome/Playwright 环境。按脚本说明设置 `WEB_BASE_URL`，只运行与变更相关的项目。多数页面验证使用拦截 API，不代表真实模型或后端全流程联调通过。

沙箱镜像管理页面可运行 `WEB_BASE_URL=http://127.0.0.1:5173 npm --prefix web run verify:sandbox-images`，覆盖桌面/手机下 Python 与 Bash 的镜像展示和新版本准备；接口由浏览器拦截，不执行真实脚本。

工作台变更可按范围选择 `verify:navigation`、`verify:appearance`、`verify:agents`、`verify:overview` 或 `verify:run-trace`。Workflow 编辑页的额度提示与运行弹窗用 `verify:workflows`，工作区对话的目录翻页、轮次编号、状态流重连和同一请求 ID 重试用 `verify:workspace`；两者都覆盖多种视口和浅色/深色主题。Workflow 的发布与幂等串行派发由下表的后端测试验证。

数据库方言、真实模型、Docker、OCR 或对象存储相关测试需要对应依赖或显式启用；跳过项应与通过项分别记录。优先使用临时数据库和文件目录，不直接用个人业务数据执行破坏性场景。

### 依赖分层与检索评测

`app` 内的依赖方向由 `.importlinter` 约束：`app.api` → `app.services` → `app.models` / `app.core`，下层不得反向导入上层。修改模块导入后运行：

```bash
uvx --from import-linter==2.5.2 lint-imports --no-cache
```

修改知识检索、索引或嵌入复用后运行检索评测，任一通道低于固定基线时返回非零：

```bash
uv run --locked python -m scripts.benchmark_knowledge_retrieval --check
```

两项检查分别由 `.github/workflows/import-layers.yml` 和 `knowledge-retrieval.yml` 在相关路径变更的 Pull Request 中自动运行。

纯文档变更核对相对路径、锚点、代码块和实际命令入口即可，无需为排版变更运行整个业务测试集。

## 专题回归入口

按变更范围选择相关文件，使用上面的 `uv run pytest -q <测试文件>` 执行；表中的文件名均位于 `tests/`。

| 变更范围 | 主要测试文件 |
| --- | --- |
| MCP 连接、鉴权与同步 | `test_mcp_connections.py`、`test_mcp_auth_sync.py`、`test_tool_display_names.py` |
| MCP 连接共享与固定版本 | `test_mcp_connection_sharing.py`、`test_agents.py`、`test_user_tools.py` |
| MCP 审批与对话放行 | `test_mcp_policy.py`、`test_mcp_execution_policy.py`、`test_mcp_session_approval.py`、`test_mcp_approval_continue.py` |
| 脚本沙箱、镜像引用与部署清理 | `test_sandbox_safety.py`、`test_sandbox_image_retention.py`、`test_tool_environments.py`、`test_deploy_all.py` |
| MCP Run 会话与资源回收 | `test_mcp_run_sessions.py`、`test_m51_governance.py` |
| MCP 上下文、结果与动态搜索 | `test_mcp_context_budget.py`、`test_mcp_results.py`、`test_mcp_tool_search.py` |
| 取消后继续与检查点恢复 | `test_cancelled_context.py`、`test_run_executor.py`、`test_tool_failure_recovery.py`、`test_session_models.py`、`test_runtime_checkpoint.py` |
| AG-UI 提交与公开历史 | `test_ag_ui.py`、`test_ag_ui_version_history.py`、`test_agent_sessions.py`、`test_session_models.py` |
| Workflow 与运行观测 | `test_workflow_observability.py` 覆盖发布、串行派发、同键重试、平台窗口、模型调用分页和权限。 |
| 知识格式、PDF/OCR 与删除 | `test_knowledge_formats.py`、`test_knowledge_pdf_acceptance.py`、`test_knowledge_deletion.py` |
| 认证、会话轮换与登录限流 | `test_auth.py` |
| 工作区派发、对账、交接与状态流 | `test_workspace_chat.py`、`test_workspace_retention.py` |
| Run 预算、审批到期与调用时限 | `test_run_manager.py`、`test_call_timeouts.py`、`test_optional_model_timeout.py`、`test_runtime_limits.py` |
| 模型连接重试分类 | `test_model_connection_retry.py` |
| Worker 日志与请求 ID | `test_worker_logging.py` |

数据库变更同时运行对应的 `tests/test_*migration.py`，用目标方言的临时数据库检查升级、旧数据读取、结构一致性与回退保护。涉及模型、MCP 或对象存储的部署检查应使用目标环境配置。


## 多 Worker 与 SSE 压测

```bash
uv run python -m scripts.benchmark_run_workers /path/to/new-log-directory
```

使用本地 Docker PostgreSQL 16、两个 API 进程和两个 Worker，每个 Worker 有八个运行槽。先排入 16 个独立会话 Run，在两个 API 上建立共 32 条 SSE 观察连接，再启动 Worker。受控 HTTP 模型同时接收 16 个请求，随后流式返回固定正文。断言每个 Run 只被领取一次，两条观察流的事件类型和序号一致，所有观察流收到完成事件，放行 Worker 至观察结束的 P95 不超过 15 秒。脚本将数据与进程日志写入指定目录，并清理压测数据库容器。
