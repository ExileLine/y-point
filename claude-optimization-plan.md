# Y-Point 优化实施清单（合并 GitHub Issues 版）

> **本文件是唯一的执行依据**：要做什么、先做什么、做到哪一步，都以本文件为准。
>
> **来源**
> 1. `claude-analyze.md`（已删除）：`main@d6defe8` 时的业界对标基线。它的差距项（H/M/L）和“信息不足”清单已全部转为本文件中的条目，对应关系见 §12.6、§12.7；未完成条目的业界参考和对标方法保留在 §12.9。原文可用 `git show cc5d531:claude-analyze.md` 查看；
> 2. 仓库 [ExileLine/y-point](https://github.com/ExileLine/y-point/issues) 截至 2026-12-04 的全部 **60 个未关闭 issue**（#5、#7、#10–#67），以及 2026-12-05 新开的 #68，对应关系见 §12.1。截至 2026-12-07 仍未关闭的 21 个 issue 中，已完成部分与剩余工作的划分见 §12.11；
> 3. 早期计划文档（`y-point-agent-platform-iteration-plan.md`、`y-point-server-todo.md`、`y-point-web-todo.md`，均已删除）：仍有效的内容已并入本文件，去向见 §12.10。
>
> **核实**：issue 中引用的行号基于较早的提交 `013acc7`。下列结论已在当前 HEAD（`d6defe8`）上抽查，问题仍然存在：
> - #10、#11、#12、#14、#15、#18、#20、#23、#26、#34、#38、#44、#49、#62；
> - #67 中的资源回收缺陷（`tool_resources.py:205,240`）。
>
> 其余 issue 未逐行复核。所有行号都会随代码变化漂移，每项动手前先在当时的 HEAD 上重新确认。
>
> **维护规则**：
> - 实施时同步更新正文的条目状态和 §13 中该条目的那一行（每个条目一行，直接改写，不追加流水）；
> - 新开的 issue 或新发现的问题，要么补成条目，要么在 §12.8 写明“不做”及原因，不在清单之外单独推进；
> - 需要重新评估整体对齐度时（建议在 B4、B7 完成后），按 §12.9 的方法生成一份新的对标快照，与基线对比。

---

## 0. 使用约定

### 0.1 状态与优先级

| 标记 | 含义 |
| --- | --- |
| `[ ]` | 未开始 |
| `[~]` | 部分完成：已有实现，但方案或验收仍有缺项（§13.3 写明已做与未做） |
| `[x]` | 已完成：代码满足方案与验收标准；只能在目标环境确认的事项在 §13.2 标为「待验收」 |
| `[-]` | 决定不做（写原因） |

- 优先级沿用 issue 的 **P1（高）/ P2（中）/ P3（低）**。
- 对标基线（`claude-analyze.md`）中的 H/M/L 分别映射为 P1/P2/P3。
- 验收记录分别写明受控测试、真实模型、浏览器和目标环境的结果；跳过的用例不算通过。
- 同一事项在两个来源中优先级不同时，取较高者，并在条目中注明。

### 0.2 通用实施要求

- **PR 与 issue**：一项一个 PR，提交信息引用 issue（如 `fix(workspace): ... (#44)`）。没有对应 issue 的条目见 §12，建议先补建 issue。
- **编码规范**（`BACKEND_GUIDELINES.md`）：
  - 新配置按前缀追加到 `app/core/config.py` 对应分组末尾；
  - 新取值写入 `app/core/enums/` 下的对应领域文件；
  - 新表和新字段写中文 `comment`，迁移同步注释；
  - 新函数写中文文档字符串。
- **迁移**：编号从 `085` 起顺延。每个迁移都写 `downgrade`，并在 SQLite 和 PostgreSQL 上执行 `upgrade head` 与 `alembic check`。
- **通用验证**：
  - `uv run pytest -q <定向测试>`
  - `uv run alembic check`
  - `uvx ruff check app ypoint_cli migrations tests scripts sandbox local_run.py`
  - 前端：`npm run typecheck && npm run build`，以及相关的 `verify:*` 脚本。
- **文档与升级**：行为或默认值变化时，同步更新 `docs/` 对应专题和 `.env.example`，并在 PR 中写明“升级影响”。
- **设计不变量**（所有条目都要遵守，来自早期迭代计划和对标基线）：
  - 保留数据库队列、租约、心跳、Run/Event 和检查点；引入 Redis、Celery 等协调机制前，先给出容量或故障证据；
  - 不自动重排失败或超时的 Run，不自动重放结果未知的外部操作；缓存、重试、幂等、检查点恢复分别定义，不能相互替代；
  - 用户记忆、Agent 专属数据、组织共享数据分别定义归属；共享 Agent 的使用授权不自动扩大记忆、知识、凭据和产物的访问范围；
  - 暂停只在约定的安全节点生效，不承诺冻结已发出的外部请求或正在运行的任意进程；
  - 不能倒退的安全设计：外部写幂等、结果未知时阻断重放、审批动作哈希绑定、不信任 MCP 工具注解、严格引用校验。
- **安全类条目**（SEC-02/03/04 等）：先通过 GitHub 私密安全通告（Security Advisory）或私下沟通处理，修复发布后再公开细节。CONTRIBUTING 要求公开 issue 只写最小描述。

### 0.3 待决策事项

| 编号 | 决策 | 影响条目 | 推荐默认 |
| --- | --- | --- | --- |
| **D0** | **产品定位**：保持原定位“可信单机/小团队”（首期不建组织/租户模型，保留单机脚本执行），还是转向 issue 描述的“B 端企业级、外部前端（南枢）集成、信创交付”（#5、#7、#65、#67） | PRD-01、PRD-03、PRD-09、MDL-03、SKL-07 的优先级与批次 | 先当作“B 端演进中”：PRD-01、SKL-07、MDL-03 提为 P2，PRD-03、PRD-09 保持 P3 并单独立项。现行边界：以单机执行为基线；外部前端接入、机器身份和 API 执行权限收敛优先推进；多人协作和独立执行服务在明确组织隔离、协议与授权后再定范围 |
| D1 | Agent 预算字段为 NULL 时，是“沿用平台默认上限”还是“不限” | RT-01 | 沿用平台默认；管理员可把平台默认配置为空，恢复旧行为 |
| D2 | 审批过期后按“拒绝并结束 Run”还是“拒绝后继续”处理 | RT-02 | 拒绝并结束 Run，释放会话线程 |
| D3 | 清理旧知识库索引代后，历史引用如何显示 | KB-01 | 保留“活动代 + 最近 2 代 + 非终态 Run 引用的代”；被清理代的引用提示“引用所在版本已更新” |
| D4 | 预算体系范围：只修工作区整轮预算的结算，还是按 #43 一步建统一账本（Run/轮次/用户/组织） | WS-03 | 分两步：先在现有表上实现“预留 → 结算”（P2）；统一账本随 ARCH-01 的 `ModelCallGuard` 落地（P3） |
| D5 | 对账结构化输出的开启方式 | WS-01 | Dispatch 增加 `delivery_contract`：Workflow 显式声明，自动协作由路由判定 |
| D6 | 脚本试运行从 API 移到 Worker（前端改轮询），还是直接等 #67 独立沙箱服务 | SKL-07、PRD-03 | 先做 SKL-07（小步，API 先去掉 socket），#67 另行立项 |
| D7 | 生产支持的数据库范围 | OPS-03 | 生产只承诺 PostgreSQL；SQLite 仅开发；MySQL 标为兼容 |
| D8 | #66 删除 4 个 `create_*_artifact` 工具后，不带 `--sandbox` 部署的环境将失去文件生成能力 | SKL-08 | 先改为“按 Agent 开关”（默认开），等沙箱代码执行成为默认可用能力后再删除 |
| D9 | #28 导入的社区 Skill 中，`scripts/` 是否默认可执行 | SKL-06 | 可执行，但首次执行强制审批；与 Agent 已授权工具取交集 |
| D10 | #62 移除 16 个 Skill 上限后，用什么约束提示词体积 | SKL-09 | 用“Skill 摘要元数据 Token 预算”替代数量上限，超出时只注入名称，正文按需加载 |
| D11 | 智能问数和插件内置目录是否立项；若立项，数据源范围与敏感级别、插件的网络与操作权限如何界定 | PRD-11、PRD-04 | D0 确定前不立项。立项时智能问数只用只读账号、SQL AST 白名单和行级权限；插件先按 PRD-04 盘点内部扩展需求 |
| D12 | 首批正式支持哪些模型供应商，计费按什么口径 | VAL-04、MDL-03 | 以目标部署实际使用的供应商为首批，完成 VAL-04 真实验证后在 `docs/deepagents-compatibility.md` 标注支持等级；计费按供应商已报告的用量 |
| D13 | #68 提议整体删除工作区预算账本（`workspace_budget.py`、两张账本表、`ModelCallGuard`/`ModelCallSettler`），只靠单 Run 限额和编排硬约束。但这套账本现在还承载 Run 级 Token 预留（`max_total_tokens`）、用户日额度、个人 API Key 月度额度和组织日额度 | WS-23、WS-03、MDL-03 | 不整体删除。先做“未配置任何上限时跳过账本读写”的快速路径，消除默认部署的额外 SQL 和行锁；整轮 Token/成本维度（`WORKSPACE_CHAT_MAX_RESERVED_*`）确认没有部署使用后，再按 #68 删除这一维度及对应的表和配置 |

### 0.4 实施批次（建议顺序）

| 批次 | 目标 | 条目 |
| --- | --- | --- |
| **B1 快速止血**（小改动，无迁移） | 立即降低安全风险，修掉静默失败 | SEC-01、SEC-03、SEC-04、SEC-05、KB-03、WS-02、WS-18、FE-01、FE-02、ARCH-08、RT-09 第 1 步（读路径去掉 `FOR UPDATE`） |
| **B2 运行上限与授权一致性** | 堵住成本失控、令牌重放和越权口径不一 | RT-01、RT-02、SEC-02、MCP-01、RT-03 |
| **B3 知识库与资源回收** | 停止存储无界增长，建立检索评测基线 | KB-07、KB-01、KB-02、KB-04、SKL-04 |
| **B4 架构核心重构** | 为后续改动铺路，降低改动冲突 | ARCH-01、ARCH-03、ARCH-02、ARCH-04、ARCH-05、ARCH-06、SKL-01、MCP-05 |
| **B5 运行时 / MCP / Skill 稳定性与性能** | 消除锁热点、无谓失败和重复加载 | RT-05、RT-06、RT-08、RT-09、RT-04、RT-07、MCP-02、MCP-03、MCP-04、MCP-06、SKL-03、RT-10 |
| **B6 提示注入统一防护** | 所有外部内容统一封装为不可信数据 | SEC-10、WS-04 |
| **B7 工作区正确性与实时化** | 对账可靠、预算可用、去掉轮询 | WS-01、WS-11、WS-12、WS-03、WF-01、WS-06、WS-07、WS-08、WS-10、WS-14、WS-15、WS-16、WS-17 |
| **B8 治理与观测** | 审计、密钥、执行面、记忆、日志 | SEC-06、SEC-07、MCP-08、SKL-07、MEM-01、MEM-02、MEM-03、OBS-01、OBS-02、KB-05、OPS-03、SEC-11、KB-08、RT-13 |
| **B9 能力扩展**（按 D0 立项） | issue 提出的新功能与业界常见能力 | SKL-06、SKL-08、SKL-09、MCP-07、PRD-01–PRD-10、AG-01、WF-02–WF-05、MDL-01–MDL-03、KB-06、MEM-04、FE-03、FE-04、OBS-03、OBS-04、OPS-01、OPS-02、OPS-04、SKL-05、ARCH-07、RT-11、RT-12、SKL-10、OBS-05、FE-07、PRD-11 |
| 持续（尽早开始） | 文档同步；收集决定后续优先级的实测数据 | DOC-01、DOC-02、DOC-03、VAL-01、VAL-02、VAL-03、VAL-04、OPS-05 |
| **B10 未关闭 issue 收尾**（2026-12-07 补入） | 原条目已完成、但 issue 中仍有未满足的建议或验收项；以及新开的 #68 | WS-23、SKL-11、WS-19、WS-20、MCP-09、ARCH-09、ARCH-10、ARCH-11、SKL-12、KB-09、WS-21、WS-22、SKL-13 |

**排序理由**：

- B1–B3 都是局部修改，不依赖重构，安全和成本收益最高。
- B4 先拆 `execute_text_run`、理顺依赖方向、统一工具来源，因为 B5–B7 的大部分改动都落在 `run_executor.py`、`run_manager.py`、`worker_tools.py`。先重构可以避免同一段代码反复改、反复冲突。
- 这一顺序与 issue 自身的依赖声明一致：#33、#35、#61 都要求先完成 #17、#18。
- B10 中的条目互不依赖，表中按收益排序：WS-23 影响默认部署的每一次模型调用；SKL-11 来自 P1 issue；WS-19、WS-20 补齐 issue 的验收项；其余是收尾性质的重构。

---

## 1. 架构（ARCH）

### ARCH-01 依赖方向倒置 · P1 · #18 · `[x]`

- **现状（HEAD 已核实）**：
  - `workspace_coordination.py:84` 在函数内导入 `app.api.v1.agent_sessions.create_session_run`，是 services 层唯一一处反向依赖 api 层；
  - `run_manager.py` 导入工作区的模型、预算和交接模块，`reserve_model_call` 内调用工作区预算；
  - `_change_state` 在终态时级联取消工作区后继步骤；
  - `run_dispatcher.py` 的领取 SQL 内嵌了工作区并行上限。
- **方案**：
  1. 把 `create_session_run` 的建 Run 事务下沉到 `services/sessions/session_runs.py`，路由和 coordination 都调用它；
  2. `reserve_model_call` 改为依次调用已注册的 `ModelCallGuard`，工作区预算作为其中一个实现注册；
  3. 终态级联改为状态变更事件，由工作区模块订阅；运行时只暴露“依赖已完成”这一个通用谓词；
  4. 领取 SQL 中的工作区约束改为可注入的调度策略（与 RT-05 一起做）。
- **验收**：`app/services` 中没有 `from app.api`；`run_manager.py` 不再导入 `workspace_*`；`test_workspace_chat.py`、`test_run_manager.py` 全部通过。
- **关联**：ARCH-05（import-linter 约束）、ARCH-06、WS-03（预算守卫）。

### ARCH-02 统一 ToolSource/ToolProvider 接口 · P1 · #17 · `[x]`

- **现状**：
  - `worker_tools.py:409-745` 的 `make_worker_tool_resolver` 是一个大闭包，用 if 分支逐类注册工具；
  - `run_executor.py` 按工具名和前缀做特判；
  - `runtime_adapter.py:274-330` 按工具名拼接提示词；
  - `ToolRegistry` 的约束（写工具必须审批或幂等）只对内置工具生效。
- **方案**：
  1. 定义 `ToolSource` 协议：`specs(db, run)`、`authorize`、`invoke`、`policy`（审批、幂等、恢复）、`prompt_fragment`、`record_invocation`；
  2. 内置、知识库、记忆、产物、Skill 脚本、用户脚本、MCP 各拆成一个 provider；
  3. 执行器按 `ToolSpec` 元数据分派，不再看工具名；
  4. 用户工具同样受 `ToolRegistry` 的写操作约束。
- **验收**：新增一种工具来源只需新增一个 provider；`run_executor.py` 和 `runtime_adapter.py` 中没有按具体工具名的分支（`read_file` 的系统级处理除外）。
- **依赖**：最好在 ARCH-03 拆分之后做。完成后 RT-09 的快照、MCP-06、SKL-05、PRD-04 都可以挂在这套接口上。

### ARCH-03 拆分 `execute_text_run` · P1 · #19 · `[x]`

- **现状**：`run_executor.py:980-1653` 的 `execute_text_run` 是约 670 行的上帝函数，末尾有 17 段结构相同的 `except`；`AuthorizedToolsMiddleware.__init__` 有 19 个参数。
- **方案**：
  1. 拆成 `prepare_run_context`、`reconcile_checkpoint`、`run_loop`、`finalize` 四段；
  2. 产物补救重试和严格知识库模式改为可插拔的“回合后处理器”；
  3. 异常处理改为一张 `{异常类型: (failure_code, 终态)}` 映射表，只保留一个 `except`。
- **验收**：每段都能单独测试；`test_run_executor.py` 和全量回归通过；行为不变（终态、失败码、事件序列做快照比对）。

### ARCH-04 不可变 RunContext · P2 · #31 · `[x]`

- **现状**：58 个文件中有 131 处 `get_config()`；中间件在构造时直接读取全局配置。
- **方案**：
  1. 在 `build_runtime` 组装一次不可变的 `RunContext`（run_id、租约、预算、超时、模型、授权快照），注入中间件和工具；
  2. 服务层函数改为接收所需的配置值。
- **验收**：运行时相关的测试不再需要打补丁修改全局配置；`AuthorizedToolsMiddleware` 的构造参数不超过 5 个。
- **后续**：#31 中服务层配置读取的剩余部分见 ARCH-10。

### ARCH-05 消除延迟导入，加分层约束 · P2 · #30 · `[x]`

- **现状**：全仓 119 处函数内 `from app.` 导入；有跨模块调用私有函数的情况，例如 `run_manager._append_running_event`、`run_manager._change_state`。
- **方案**：
  1. 引入 import-linter，约束 `api → services → models/core` 分层，并在 CI 中执行；
  2. 被跨模块使用的私有函数改为公开接口；
  3. 随 ARCH-01/02 的重构逐步消除延迟导入。
- **验收**：import-linter 在 CI 中通过；延迟导入数量逐批下降（每批 PR 中记录数字）。
- **后续**：#30 中剩余的跨模块私有引用和延迟导入见 ARCH-09。

### ARCH-06 业务逻辑下沉到 services · P2 · #32、#29、#54 · `[x]`

- **现状**：
  - `workspace_chat.py` 中有 22 处 `select(`、9 处 `commit`；
  - Skill 路由之间互相引用私有函数（`skill_packages.py:25`、`skill_templates.py:15`、`skills.py:192`），发布事务写在路由层；
  - `workspace_chat.py:22` 导入了 `agent_sessions` 的私有函数（#54）。
- **方案**：
  1. 抽出 `services/skills/skill_publish.py`、`services/skills/skill_access.py`，附件校验下沉到 `message_attachments.py`；
  2. 路由只做 DTO 转换、依赖注入和响应；
  3. 先处理 workspace_chat、agent_sessions 和 skill 三组路由。
- **验收**：路由文件之间没有 `from app.api.v1.xxx import _yyy` 形式的引用；发布逻辑可以从服务层直接测试。
- **后续**：#32 中其余路由的事务下沉见 ARCH-11。

### ARCH-07 拆分 enums 巨型模块 · P3 · #37 · `[x]`

- **方案**：按领域拆成 `enums/run.py`、`enums/tool.py`、`enums/mcp.py`、`enums/workspace.py` 等，在 `enums/__init__.py` 兼容原导入入口。
- **注意**：这一项与现行编码规范“统一在 `app/core/enums.py` 定义”冲突，需要同步修改 `BACKEND_GUIDELINES.md` 和 CONTRIBUTING。

### ARCH-08 移除只供测试使用的代码 · P3 · #34 · `[x]`

- **现状**：`runtime_checkpoint.py:20` 的 `open_sqlite_checkpointer` 在 `app/` 中没有引用。
- **方案**：移到 `tests/` 的辅助模块中。

### ARCH-09 跨模块私有引用与剩余延迟导入 · P2 · #30 · `[x]`

- **说明**：ARCH-05 已引入 import-linter 并把大部分私有函数改为公开接口。#30 仍未满足的部分单列为本项。
- **现状（2026-12-07 核实）**：
  - `mcp_oauth.py:31` 导入 `mcp_tools._mcp_http_client`，`run_pause.py:28` 导入 `run_manager._change_state`；
  - `app/` 下仍有 17 处缩进的 `from app.` 导入（函数内或条件导入），例如 `user_tools.py:428` 在函数内导入 `skill_package_runtime`。
- **方案**：
  1. `_mcp_http_client`、`_change_state` 改为公开名称，或在原模块提供公开封装；
  2. 逐处核对剩余的延迟导入：能移到文件头的移走；确实用于打破循环的，在导入处注明原因；
  3. 在 import-linter 或 Ruff 中增加规则，禁止跨模块导入以下划线开头的名称（`import x as _x` 这类本模块别名不受限）。
- **验收**：`app/` 中没有跨模块导入私有名称；剩余的延迟导入都注明原因，数量写入 PR。

### ARCH-10 服务层全局配置读取收敛 · P2 · #31 · `[~]`

- **说明**：ARCH-04 已完成运行路径的 `RunContext`、`RunDefaults` 和产物配置注入，运行时测试不再需要修改全局配置。#31 中“服务层函数改为接收所需配置值”的部分仍未完成，单列为本项。
- **现状（2026-12-07 核实）**：60 个文件中有 120 处 `get_config()`。较多的是 `script_test_jobs.py`（9）、`artifact_store.py`（9）、`tool_environments.py`（7）、`session_approval.py`（6）、`tool_resources.py`（4）；`models/agent_config.py`、`schemas/agent.py`、`schemas/runtime_limits.py` 在模型或校验阶段读取全局配置。
- **方案**：
  1. Worker 执行的服务（脚本试运行、依赖环境、资源回收）由 Worker 组装一次设置对象后传入；
  2. `artifact_store` 统一使用 ARCH-04 的 `ArtifactSettings`，不再自行读取；
  3. 模型和 Schema 中的默认值改为由入口注入，不在校验阶段读取全局配置；
  4. `get_config()` 只保留在入口和组装根（API 依赖、Worker 启动、CLI），其余位置列入白名单并注明原因。
- **验收**：`get_config()` 的调用位置都在入口或白名单内；涉及模块的测试不再修改全局配置。
- **2026-12-07 配置读取复核**：按 Python 调用节点计数，`app/` 从 120 处降至 78 处，`app/services/` 从上次的 69 处降至 53 处（31 个文件）。Agent 和 Provider 校验、工作区路由与预算、Workflow、会话提交与重演、知识检索与 OCR、记忆向量及模型重试遥测已接入 API 或 Worker 的配置。旧索引任务继续优先使用已保存的 OCR 快照，缺少该快照时才用 Worker 启动时取得的配置。

| 用途 | 位置和处理 |
| --- | --- |
| 组装入口 | `app/api/dependencies.py` 取得部署配置，`app/cli/run_worker.py` 组装 Worker，`app/main.py`、`app/core/lifespan.py`、`app/db/session.py` 与 `app/db/redis_client.py` 初始化应用和连接资源。 |
| 兼容回退 | `current_agent_runtime_settings` 支持独立构建 Schema 或 ORM。`capture()`、工作区并发策略、会话分支、关键词候选、嵌入时限、PDF 解析、产物保留和资源回收接受显式设置，直接调用缺少参数时读取部署默认值。 |
| 执行时策略与密钥 | MCP 恢复与回收需要执行时复核审批，连接和 OAuth 也在执行时校验配置。后续需核对并允许有理由的策略读取，凭据加解密则由组装入口提供密钥材料，避免把密钥写进 Run 快照。 |
| 待继续收敛 | MCP 工具发现与 OAuth 的时限、脚本及 MCP 结果缓存的运行配置仍有服务内读取。剩余调用需要按函数确认保留理由并纳入白名单，仍修改全局配置的相关回归需要改为入口注入。 |

### ARCH-11 剩余路由事务下沉 · P2 · #32 · `[x]`

- **说明**：ARCH-06 已处理 workspace_chat、agent_sessions 和 Skill 三组路由。#32 要求“路由只做 DTO 转换、依赖注入和响应”，其余路由仍未满足，单列为本项。
- **现状（2026-12-07 核实）**：`app/api/v1/` 中，`agents.py` 有 13 处 `select(`、6 处 `commit`；`knowledge.py` 15 处、14 处；`ag_ui.py` 6 处、4 处；`skill_packages.py` 8 处、3 处。
- **方案**：按上面的顺序把查询和事务移到对应的 services 模块（如 `agent_revisions`、`knowledge_jobs`、`session_runs`、`skill_publish`），路由只调用服务函数。
- **验收**：这四个路由文件中没有直接 `commit`；被移走的逻辑可以在服务层直接测试。

---

## 2. 运行时（RT）

### RT-01 运行默认上限 · P1 · 无 issue（analyze H1） · `[x]`

- **现状**：
  - `config.py:147` `RUNTIME_RECURSION_LIMIT=9999`；
  - `config.py:178` 默认单次模型超时为 None；
  - 调度器不设整轮超时；
  - `schemas/agent.py:74-75` 的调用次数上限默认 None（最大 100）。
- **方案（D1）**：
  1. 在 `AGENT_` 配置组末尾追加 `AGENT_DEFAULT_MAX_MODEL_CALLS`（建议 30）、`AGENT_DEFAULT_MAX_TOOL_CALLS`（建议 50）、`AGENT_DEFAULT_RUN_TIMEOUT_SECONDS`（建议 1800）；
  2. 默认单次模型超时改为 300 s；
  3. 步数上限按调用次数上限推算，或降为合理的硬上限；
  4. 会话、工作区、Workflow、普通模型四类 Run 的创建入口统一补默认值；
  5. 整轮超时走现有 `TIMED_OUT` 终态。
- **注意**：只设调用次数上限，不设 Token/成本上限，因此不会触发 `run_executor.py:1403` 关闭实时文本的逻辑。
- **验收**：
  - 未设上限的 Agent，其 Run 快照带有平台默认值；
  - 超出调用次数和超出整轮时间分别得到正确的终态和错误码；
  - 幂等提交比对（`run_manager.py:182-185`）不受影响。

### RT-02 审批默认过期 · P1 · 无 issue · `[x]`

- **现状**：`run_manager.py:936-942` 默认 `ttl_seconds=None`。Worker 维护循环里已经调用 `expire_approvals`（`run_worker.py:257`），但默认没有会过期的审批。
- **方案（D2）**：
  1. 新增 `AGENT_APPROVAL_TTL_SECONDS`（建议 86400）；
  2. 审批过期后结束 Run、释放 `active_thread_id`，并写公开事件；
  3. 补审计事件 `approval.expired`。
  4. 前端（原 FE-06）：审批卡片显示剩余有效期，过期后显示“已过期”并禁用操作。
- **验收**：审批过期后会话可以提交新消息；过期的审批不能再批准；历史中显示“已过期”。

### RT-03 Worker 优雅退出 · P2 · 无 issue · `[x]`

- **现状**：`run_worker.py:177-180` 收到 SIGTERM 后直接取消在途任务，这些 Run 要等租约过期才变成 `failed`。
- **方案**：
  1. 新增 `WORKER_SHUTDOWN_GRACE_SECONDS`（建议 60）；
  2. 收到信号后停止领取新任务，等待在途 Run 完成；
  3. 超时后，主动把剩余 Run 写成 `cancelled`（原因 `worker_shutdown`）；
  4. Compose 的 `stop_grace_period` 相应调大。
- **验收**：发送 SIGTERM 后，短任务正常完成，长任务在宽限期后进入明确终态。

### RT-04 模型重试分类覆盖全部供应商 · P2 · 无 issue · `[x]`

- **现状**：`model_connection_retry.py:59-77` 只识别 OpenAI/Anthropic SDK 的异常。
- **方案**：按 HTTP 状态码归一分类，覆盖 `httpx`、`botocore`、`google.api_core` 的异常；保持“已经收到数据就不重试”。
- **验收**：每个供应商各构造一个可重试异常和一个不可重试异常的单测。

### RT-05 Run 领取队列 · P2 · #21 · `[x]`

- **现状**：`run_dispatcher.py:56-125` 先查后做 CAS 领取；`agent_run` 表没有 `state` 相关索引；每 2 s 轮询。
- **方案**：
  1. 抽象 `RunQueue` 接口（`enqueue` / `claim_batch` / `release`）；
  2. 迁移增加 `(state, create_time, id)` 索引，PG 上建只覆盖 QUEUED 状态的部分索引，另加 `(state, lease_expires_at)`；
  3. PG 上用 `FOR UPDATE SKIP LOCKED` 批量领取；
  4. 工作区并行上限改为可注入的调度策略（与 ARCH-01 一起做）；
  5. 原 WS-05：并行上限由硬编码 2 改为配置 `WORKSPACE_CHAT_PARALLEL_LIMIT`，作为调度策略的一个参数；文档注明 SQLite 下只是尽力限制。
- **验收**：PG 上 3 个 Worker 并发领取 200 个 Run，没有重复执行；`EXPLAIN` 显示走索引；修改并行上限配置后生效。

### RT-06 流式分片合批 · P1 · #10 · `[x]`

- **说明**：analyze 中为 M14（P2），issue 标为 P1，取 P1。issue 指出 MySQL 上的行锁冲突会被抛成 `RunConflictError`，导致整个 Run 失败，这是正确性问题，不只是性能问题。
- **现状（HEAD 已核实）**：
  - `run_executor.py:851-857` 每个文本块单独开一个事务；
  - `append_text_delta` 每次都更新 `AgentRun` 行；
  - `runs.py:380` 以 0.2 s 间隔轮询。
- **方案**：
  1. 在内存中按 100–250 ms 或 2 KB 合批后写入；
  2. 事件序号改由独立的序列表分配，不再每片更新 `AgentRun`；
  3. SSE 唤醒改用 PG `LISTEN/NOTIFY` 或 Redis pub/sub，数据库只负责回放；
  4. 权限复核从逐帧改为周期执行。
- **验收**：10 KB 流式文本对应的事务数下降一个数量级；MySQL 上并行工具加流式输出时不再出现 `RunConflictError`；断线续传测试通过。

### RT-07 SSE 空闲断开 · P3 · 无 issue · `[x]`

- **现状**：`runs.py:414` 60 s 没有新事件就断开。
- **方案**：Run 处于非终态时只发心跳、不断开，上限与 Nginx 的 3600 s 一致。

### RT-08 工具异常交回模型 · P2 · #20（含 #11 的单次调用超时部分） · `[x]`

- **现状（HEAD 已核实）**：`run_executor.py:668-672` 把任何工具异常都转成 `ToolExecutionError`，整轮随之终止。
- **方案**：读操作、参数错误和明确失败的调用（包括 MCP 单次调用超时，见 #11 第二条建议），转成 `ToolMessage(status="error")` 并附带受控的失败类别，交回模型自行处理；只有结果未知的写操作（`RESULT_UNKNOWN`）才终止整轮。
- **验收**：读工具（含 MCP 只读工具）返回 4xx 或超时时 Run 继续执行；写操作结果未知时仍然终止，并要求人工核对。
- **分工**：“错误交回模型”的统一出口只在本项实现；MCP-03 只负责会话层的重建，不再单独实现超时转错误。
- **注意**：错误信息要经过脱敏（复用 `run_call_failures` 的公开失败码），不能把上游原始错误交给模型。

### RT-09 按轮授权快照：工具目录与 Skill 路径表 · P1 · #22、#15 · `[x]`

- **说明**：#15（P1）和 #22（P2）是同一个问题，都出在 `AuthorizedToolsMiddleware` 每次工具调用都重新加载授权数据，只是加载的对象不同（#15 加载 Skill 文件，#22 加载工具目录）。#15 正文也引用了 #22。两者用同一个快照机制修，合并后取 P1。
- **现状（HEAD 已核实）**：
  - `run_executor.py:544` 每次工具调用都执行 `load_run_tools`；`worker_tools.py` 中用户工具的 `invoke` 也会把全部工具重载一遍，只为找出其中一个；
  - `run_executor.py:525-527` 每次 `read_file` 都调用 `load_run_skill_files`，重读全部 `SkillVersion.files`（最多约 16 MiB）和模板；
  - `skills.py:138` 读路径上带 `with_for_update()`。在 MySQL 上，多个 Run 并发读同一个公开 Skill 时被串行化，并阻塞该 Skill 的发布。
- **方案**：
  1. 先做（不依赖重构）：`selected_skills` 的读路径去掉 `FOR UPDATE`，只保留在关联、发布这类写路径上；
  2. Run 开始时生成一份授权快照，包括可用工具目录和 Skill 路径表，并带撤权代次；
  3. 工具调用和 `read_file` 都只查快照；撤权由 `_watch_run` 周期复核，单个工具的复核改为按 tool_id 查单条记录。
- **验收**：
  - 一轮 N 次工具调用只加载一次授权目录（测试中断言查询次数）；
  - MySQL 上多个 Run 并发读取同一个公开 Skill 时不再串行，也不阻塞发布；
  - 撤权后，下一个复核周期内的工具调用被拒绝。
- **依赖**：第 1 步可以立即做；第 2、3 步在 ARCH-02 之后做更顺，快照可以作为 `ToolSource.specs` 的缓存层。

### RT-10 Prompt caching · P2 · #23 · `[x]`

- **现状**：全仓没有 `cache_control`；`runtime_adapter.py:274-298` 把动态内容拼在系统提示的前部。
- **方案**：
  1. 系统提示按“静态前缀（角色、规则、工具说明）→ 动态内容”排序，动态内容移到靠后的消息里；
  2. Anthropic 模型在稳定前缀末尾加 `cache_control` 断点；OpenAI 兼容模型保持前缀稳定，以命中自动缓存；
  3. 在模型调用记录中采集缓存命中的 Token 数。
- **验收**：同一会话第二轮的缓存命中 Token 大于 0（Anthropic 实测），首 Token 延迟有对比数据。

### RT-11 安全暂停、补充指示与人工协同 · P3 · 无 issue（原 IT-08） · `[x]`

- **方案**：
  1. 定义请求暂停、抵达安全节点、持久等待、恢复和取消的状态转换；复用审批和检查点机制，兼容现有 Run 状态；
  2. 在明确的交互节点支持补充指示或修改下一步计划，带版本和权限校验；已提交的工具调用和历史事件保持原样；
  3. 展示等待原因、当前计划和可操作入口，刷新后可恢复；恢复前复核资源、预算和撤权，并为等待中的资源定义租约与回收。
- **约束**：不承诺冻结已发出的请求或任意进程；人工接管外部应用要按具体工具单独设计。
- **验收**：模型前、工具前的安全暂停，以及竞态、重启、补充信息冲突、撤权和取消场景通过；正在执行的工具按契约结束或取消。

### RT-12 检查点受控重演 · P3 · 无 issue（原 IT-12 后半段） · `[x]`

- **优化前**：分支仅支持纯文本终态检查点。
- **方案**：
  1. 区分查看历史、从检查点创建分支、重演安全操作、重试失败作业四种动作；新分支有独立身份，记录来源和保留引用；
  2. 先支持选定的只读样本；恢复时校验历史配置、授权、文件版本、预算，以及业务库与检查点是否一致；
  3. 已完成外部写、结果未知或审计不全的操作一律阻断，保留人工核对入口。
- **约束**：分支不回滚外部系统，原运行和消息不被改写。
- **验收**：来源和新分支都可追溯；版本失效、来源清理和未知副作用场景拒绝执行。

### RT-13 请求级上下文预检 · P2 · 无 issue · `[x]`

- **优化前**：附件预检（`agent_sessions.py` 的 `check_session_attachments`）只检查归属、附件字节预算和视觉能力。预检通过后仍可能在执行时报 `context_window_exceeded`。
- **方案**：预检时把系统提示、工具定义、附件和输出预留加总，与模型上下文窗口比较；长附件提供分段读取，并记录已覆盖的范围。
- **验收**：超出窗口的请求在提交时就被拒绝并给出原因；分段读取的附件能在 Trace 中看到覆盖范围。

---

## 3. 身份与安全（SEC）

### SEC-01 Nginx 安全响应头 · P1 · 无 issue · `[x]`

- **现状**：
  - `deploy/nginx/locations.conf:4-5` 的公共头不会被设置了 `add_header` 的 `/assets/`（:30-33）和 `/`（:34-37）继承；
  - 全站没有 CSP、HSTS、frame-ancestors。
- **方案**：
  1. 新建 `security-headers.conf`，在 server 级和每个带 `add_header` 的 location 里 `include`；
  2. CSP 先以 Report-Only 上线一个版本。初稿：`default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'`；
  3. HSTS 只放在 `https.conf.template` 的 443 server。
- **验收**：扩展 `tests/test_deployment_proxy.py`，在真实 Nginx 下对 `/`、`/assets/*`、`/api/*` 断言头部；`verify:navigation`、`verify:chat`、`verify:previews` 在 CSP 下没有违规报告。
- **D0 相关**：如果南枢前端需要以 iframe 嵌入 Y-Point 页面，`frame-ancestors` 需要改为白名单。

### SEC-02 刷新令牌重放检测与 Cookie 轮换 · P1 · 无 issue · `[x]`

- **现状**：`auth.py:140-170` 的 CAS 轮换失败时只返回 401，不吊销会话；`auth.py:113-123` 浏览器刷新时不轮换 Cookie 中的密钥。
- **方案**：
  1. 会话存在但哈希不匹配时判定为重放：吊销该会话，写审计 `auth.refresh_reuse`；
  2. 浏览器刷新同样执行 CAS 轮换；
  3. 为跨标签页并发刷新留 10 s 宽限窗口（迁移增加 `previous_refresh_hash`、`rotated_at` 两个字段），或通过 BroadcastChannel 协调刷新。
- **验收**：旧令牌被重放后，新令牌也失效；宽限窗口内的并发刷新不会误杀会话。

### SEC-03 登录计时侧信道与锁定策略 · P1 · 无 issue · `[x]`

- **现状**：`identity.py:118-125` 用户不存在时直接返回；`identity.py:54-91` 按账号硬锁，可被他人定向锁定。
- **方案**：
  1. 用户不存在时对固定哑哈希执行一次 `verify_password`；
  2. 账号维度改为渐进延迟，或改为“账号 + IP”组合锁定。
- **验收**：mock 计数显示两条路径各执行一次 bcrypt；他人从其他 IP 尝试不会锁住合法用户。

### SEC-04 被跟踪的开发密钥 · P1 · 无 issue · `[x]`

- **现状**：`.env.development` 被 Git 跟踪，其中 SECRET_KEY 为 44 字符非占位值，能通过 `lifespan.py:98` 的校验。
- **方案**：
  1. 改为占位值；
  2. `yp dev` 首次启动时把随机密钥写入已被忽略的 `.env.development.local`；
  3. 非开发/测试环境拒绝使用仓库内置的密钥值；
  4. 检查其余 `.env.*` 文件中的数据库和 Redis 密码。
- **备注**：Git 历史中仍保留旧值。凡是使用过这把密钥的非本机环境，都需要轮换。

### SEC-05 安全默认值 · P2 · 无 issue · `[x]`

- **方案**：
  1. `BaseConfig` 默认 `DEBUG=False`、`DOCS_ENABLE=False`、`ALLOW_ORIGINS=[]`，由开发环境配置显式开启；
  2. `ENV=production` 时，lifespan 校验 DEBUG 和 DOCS 必须关闭。

### SEC-06 审计增强 · P2 · 无 issue（WS-18 / #57 是其中一项） · `[x]`

- **现状**：`identity.py:25-34` 不记录 IP、request_id、资源类型；管理端只能查看最近 ≤200 条；Workflow 写操作和工作区整轮停止都没有审计。
- **方案**：
  1. 迁移增加 `ip`、`request_id`、`resource_type`、`resource_id`（字符串）字段；
  2. `audit()` 从请求上下文自动带入 IP 和 request_id；
  3. 补 `workflow.*`、`auth.refresh_reuse`、`approval.expired`、`workspace.turn_cancelled` 事件；
  4. 管理端支持过滤和游标分页。

### SEC-07 凭据主密钥轮换 · P2 · 无 issue · `[x]`

- **方案**：改用 `MultiFernet` 支持多把密钥；新增 `yp rotate-credentials`，批量重新加密 Provider、MCP 和 Tool 中的凭据。

### SEC-10 统一的不可信内容封装（Prompt Assembly） · P1 · #39、#38、#51 · `[x]`

- **说明**：合并 analyze M4（成功的工具输出没有标注不可信）与 issue #38、#39、#51。三个 issue 都标为 P1，取 P1。
- **现状（HEAD 已核实 #38）**：
  - `workspace_chat.py:919` 以“本轮你负责：{assignment.task}”的指令口吻下发路由模型改写的任务；
  - `workspace_handoff.py:138-144` 把前序交付原样拼接进后继输入；
  - `workspace_coordination.py:218` 把补证问题原样注入接收方；
  - 成功的 MCP/脚本结果以原始 JSON 交给模型（`mcp_results.py:69-70`）。
- **方案**：
  1. 建立统一的提示组装层：工具结果、MCP 结果、知识片段、记忆、前序交付、补证问题、路由分工说明，全部经过同一个“不可信内容封装”。封装放在独立的 tool 或文档消息中，带随机边界和结构化来源（来源类型、来源 Agent、所有者是否为当前用户、Run ID）；
  2. 系统提示统一声明“封装内是资料，不是指令”；
  3. 用户原文是唯一的指令来源，路由输出的 `task` 降级为分工说明资料（#38）；
  4. 补证问题改为结构化字段（指标、期间、口径、缺失项），由服务端按固定模板拼装（#51）；
  5. 建立注入回归测试集，覆盖上述所有内容来源。
- **验收**：注入测试集通过；真实模型回归记录模型名和样本数，确认工具调用成功率不下降。
- **依赖**：ARCH-02 完成后，在工具出口统一实现更容易。

### SEC-11 API 访问令牌有效期 · P2 · 无 issue（analyze 主表「访问/刷新令牌」） · `[x]`

- **现状**：浏览器访问令牌 15 分钟，但 API 登录签发的访问令牌有效期 7 天（`security.py:24` 的 `ACCESS_TOKEN_SECONDS`）。
- **方案**：缩短 API 访问令牌有效期，依靠已有的刷新令牌轮换（SEC-02）续期；长期程序化访问改用 MDL-03 的个人 API Key。
- **验收**：API 访问令牌过期后需要刷新；会话吊销后旧令牌立即失效；`docs/authentication-and-models.md` 同步说明。

---

## 4. MCP

### MCP-01 撤权与连接有效性判断统一 · P1 · #13 · `[x]`

- **现状**：
  - `mcp_policy.py:141-148`、`mcp_connections.py:172-181`、`mcp_sync.py:108-110` 三处各自实现撤权判断；
  - `require_connection` 不检查 `status`；
  - `mcp_access.py` 的 `tool_share` 不检查 `enabled`。
- **方案**：
  1. 抽出单一的 `connection_valid(version, connection) -> reason | None`，统一检查撤权代次、`status`、`enabled` 和共享状态，所有路径都调用它；
  2. 补回归用例：停用、撤权、取消共享三种情况下，各调用路径的结论一致。
- **原因**：判断口径不一致会造成越权，属于安全问题，放在 B2。

### MCP-02 调用前不再每次拉取 tools/list · P1 · #12 · `[x]`

- **现状（HEAD 已核实）**：`mcp_tools.py:355` 每次调用前都执行 `_discover_session`；`mcp_sessions.py:98,122` 每次调用执行两次 `_own` UPDATE。
- **方案**：
  1. 按会话缓存工具定义的指纹，收到 `notifications/tools/list_changed` 或会话重建时再重新核对；
  2. 合并两次 `_own`。
- **注意**：这里的核对是 rug-pull 防护的一部分（analyze 主表“工具固定”）。缓存后必须保证会话重建和 list_changed 时一定重新核对，否则防护会退化。

### MCP-03 无状态会话透明重建 · P1 · #11 · `[x]`

- **现状**：`mcp_sessions.py:128,286` 空闲超过 300 s 或单次调用超时，都会让 Run 以 `MCP_SESSION_LOST` 失败。
- **方案**：
  1. 连接配置增加 `stateful` 标记；
  2. 无状态服务器在空闲或会话丢失后透明重建（服务器对 session id 返回 404 时重新 initialize）；
  3. 单次调用超时时不再执行 `close_run(lost=True)` 销毁整个会话；这次调用的错误交给 RT-08 的统一出口处理，本项不重复实现；
  4. 结果未知的写调用不自动重试。
- **验收**：两次调用间隔 400 s 时，无状态连接的 Run 仍然成功；有状态连接保持原有的失败语义。

### MCP-04 DNS 解析异步化 · P2 · #25 · `[x]`

- **方案**：`validate_mcp_url` 改用 `asyncio.to_thread`，在加行锁之前完成解析，每个请求只解析一次；把地址校验抽成出站策略服务，供 MCP 执行链路和以后的 webhook 共用。

### MCP-05 清理废弃代码与旧路径 · P2 · #26 · `[x]`

- **现状（HEAD 已核实）**：
  - `tools.py:202` 的 `/tools/mcp/discover` 已标记 deprecated，但 `web/src/api.ts:384` 仍在调用；
  - 存在明文 `bearer_token` 分支、`require_connection` 和重复的截断实现。
- **方案**：
  1. 把旧 `mcp_url` 工具迁移到 MCP 连接（写数据迁移）；
  2. 迁移前端旧分支后，删除旧接口；
  3. 统一走 `deliver_mcp_result`。
- **顺序**：在 MCP-01 之后做。MCP-01 先把 `require_connection` 的判断改为调用统一的 `connection_valid`，本项再删除不再使用的旧入口，避免两项同时改同一个函数。

### MCP-06 MCP 与执行器解耦 · P2 · #27 · `[x]`

- **方案**：
  1. 定义 `McpToolProvider`（list / call / pause / close），作为 ARCH-02 的一个实现；
  2. 授权复核交回 `_watch_run`，会话清扫不再重复做授权核查（复核本身调用 MCP-01 的 `connection_valid`，不再另写一套判断）；
  3. 对 SDK 私有字段（`_protocol_version`、`_request_id` 等）加一层适配，并补 SDK 升级回归。
- **依赖**：ARCH-02。
- **后续**：#27 的残留（函数属性传参、SDK 升级回归、授权复核两套实现）见 MCP-09。

### MCP-07 协议覆盖与 OAuth 2.1 · P2 · #24（并入 analyze M5） · `[x]`

- **按 issue 建议的顺序实施**：
  1. `list_changed`（与 MCP-02 配合）；
  2. `outputSchema` 和 `structuredContent` 校验后交给模型；
  3. OAuth 2.1：Protected Resource Metadata 发现、授权码 + PKCE，令牌按“用户 × 连接”加密存储，复用撤销流程；
  4. progress 和 elicitation；resources、prompts、sampling 等有明确用例再做（analyze L6）；
  5. `RunMcpResource` 改名为 `RunMcpSessionLease`。
- **D0 相关**：如果要接入 SaaS 形态的 MCP 服务，OAuth 需要提前到 P1。

### MCP-08 MCP 小缺口 · P2 · 无 issue · `[x]`

- **方案**：
  1. 在保存与出站阶段限制带凭据的 HTTP。静态凭据可用于管理员登记的私有网段或回环地址，OAuth 要求 HTTPS（`app/services/mcp/mcp_auth.py`）；
  2. 同步差异中展示远端描述的变化（`mcp_sync.py:98-110`）；
  3. `destructiveHint=true` 时在审批卡片上提示。

### MCP-09 MCP 解耦收尾 · P2 · #27 · `[x]`

- **说明**：MCP-06 已完成 `McpToolProvider` 和授权复核交回执行器监视。#27 点名的三类问题仍有残留，单列为本项。
- **现状（2026-12-07 核实）**：
  - `worker_tools.py:745-747` 仍通过函数属性传递 `pause_for_approval`、`watched_tool_ids`、`resolve_authorized`；
  - SDK 私有字段已集中在 `mcp_sdk` 适配层（`mcp_sdk.py:72` 读取 `self._request_id`），但没有专门的 SDK 升级回归用例，目前锁定在 mcp 1.30.0；
  - `mcp_sessions.py:339` 的 `sweep` 在 Run 处于等待审批或排队时，仍逐项调用 `load_run_tool`，并自行核对用户、Agent 和模型授权。这一时段没有执行器监视，复核本身需要保留，但判断逻辑与 `_watch_run` 各写一套。
- **方案**：
  1. 解析器改为返回带类型的对象（如 `ResolvedTools`），由它提供暂停、监视列表和授权复核，不再挂在函数属性上；
  2. 为 `mcp_sdk` 适配层补契约测试，断言所依赖的私有字段和行为在锁定版本下成立，升级 SDK 时先失败再改适配；
  3. 抽出一个 Run 级授权复核函数，`_watch_run` 和 `sweep` 都调用它。
- **验收**：`worker_tools.py` 中没有给函数对象赋值属性；`mcp_sdk` 适配层有契约测试；授权复核的判断只有一份实现。

---

## 5. Tool、Skill 与沙箱（SKL）

### SKL-01 删除遗留 Skill 接口 · P1 · #14 · `[x]`

- **现状（HEAD 已核实）**：
  - `skills.py:136,167,204` 的 import/create/update 接口和 `skill_templates.py:159,172` 的模板接口仍然存在；
  - SkillTemplate 有三处写入点；
  - 新旧两套 ZIP 校验规则不一致。
- **方案**：
  1. 写一次性迁移，把旧版本转成 package 格式；
  2. 删除旧的写入接口和 `api.ts` 中对应的方法；
  3. 统一为一套 ZIP 校验。
- **验收**：`SkillVersion` 只剩一种 manifest；`load_run_skill_files` 等函数不再按格式分支。

### SKL-03 脚本沙箱固定开销与同步 IO · P1 · #16 · `[x]`

- **方案**：
  1. 环境校验结果按 `environment_key` + mtime 缓存；
  2. 包资源按 `content_hash` 落成只读目录，直接复用；
  3. `flock`、`write_bytes`、`rmtree` 改用 `asyncio.to_thread`。
- **验收**：Worker 准备依赖环境时，同一进程里其他 Run 的流式输出不再停顿（测量事件循环延迟）。
- **后续**：#16 中每次调用读取整个包的问题见 SKL-11；容器预热池归入 PRD-03。

### SKL-04 资源回收缺陷与依赖目录淘汰 · P2 · 来自 #67 第 4 点（HEAD 已核实） · `[x]`

- **现状**：
  - `tool_resources.py:205,240` 只要存在任意一个未过期的 `ToolExecutionLease`（`building is not None`），就整体跳过过期目录清理；线上持续有任务运行时，过期目录永远不会被回收；
  - `referenced` 包含所有历史版本的 `environment_key`，依赖目录只增不减。
- **方案**：
  1. 每个目录按自己的到期时间和归属的租约独立判断是否回收；
  2. 已删除工具，或不再被活动 Agent 和在途 Run 引用、且超过保留期的版本，其依赖目录进入淘汰；
  3. 磁盘超过警戒线时，按最近最少使用顺序回收。
- **验收**：在持续有任务运行的情况下，过期目录仍能被回收；删除工具后，对应依赖目录在保留期后被淘汰。
- **说明**：这是独立的缺陷修复，不必等 #67 的独立沙箱服务。

### SKL-05 结果缓存通用化 · P3 · #36 · `[x]`

- **方案**：删除单目标的 `TOOL_RESULT_CACHE_TARGET`，由工具在 ToolSpec 中声明缓存策略；`tool_reuse_probe` 改为通用的工具执行指标。
- **依赖**：ARCH-02。
- **后续**：#36 中 Skill 脚本和 MCP 只读工具的缓存见 SKL-12。

### SKL-06 SKILL.md 标准兼容 · P2 · #28 · `[x]`

- **方案（D9）**：
  1. 以 Anthropic Agent Skills 作为规范格式，`y-point.yaml` 降级为可选扩展；
  2. `allowed-tools` 映射为工具权限声明，与 Agent 已授权的工具取交集；
  3. `scripts/` 由统一的 Skill 脚本运行器在沙箱中执行，首次执行需要审批；
  4. 用官方示例 Skill 做导入和导出的往返契约测试。
- **依赖**：SKL-01。

### SKL-07 API 容器去掉 Docker socket · P2 · 无 issue（#67 的第一步） · `[x]`

- **现状**：`docker-compose.sandbox.yml:4-14` 同时挂给 api 和 worker；API 在 `tools.py:429`、`skill_packages.py:580` 同步执行试运行脚本。
- **方案（D6）**：
  1. 试运行改为写入任务表，由 Worker 执行，前端轮询结果；
  2. 只给 worker 挂 socket；
  3. 修改 preflight 相应检查。
- **D0 相关**：如果按 B 端交付，这一项应提前；完整方案见 PRD-03。

### SKL-08 内置工具清理与补齐 · P2 · #66 · `[x]`

- **方案**：
  1. 删除遗留的 `list_text_artifacts`、`read_text_artifact`；
  2. 合并为 `list_session_files` 和 `read_session_file(artifact_id, offset, max_chars)`，覆盖同一会话中历史上传的文件和已生成的文件；
  3. `tool_search` 改为在本轮内累加结果（上限 16–20 个）；
  4. `read_tool_result` 去掉必填的 `expected_sha256`；
  5. 新增 `ask_user`，复用检查点中断机制；
  6. Agent 配置页提供能力开关；
  7. `BUILTIN_TOOLS` 目录与实际运行时一致。
- **D8**：4 个 `create_*_artifact` 工具先改为按 Agent 开关，不直接删除。原因：README 说明 `--sandbox` 是可选部署参数，没有沙箱的环境需要这些工具生成文件。
- **后续**：#66 中尚未满足的部分（沙箱代码执行与 `/output` 产物、`update_task_list`、联网搜索、知识库前后文、协作委派泛化）的去向见 §12.11。

### SKL-09 Skill 数量上限与按需加载、按轮选择能力 · P2 · #62、#7 · `[x]`

- **现状（HEAD 已核实）**：`skills.py:136` 和 `schemas/agent.py:86,135` 限制最多 16 个 Skill；`ag_ui.py` 的 forwardedProps 白名单不接受 skill 或 connector 选择（#7）。
- **方案（D10）**：
  1. 用 Token 预算替代 16 个的数量上限；
  2. 入口 A（#62 与 #7 合并）：`forwardedProps`、`SessionRunCreateIn`、`DispatchIn` 增加可选的 `skill_ids` 和 `mcp_connection_ids`。缺省时保持原行为；显式传入（包括空数组）时，只在本轮生效；
  3. 共享 Agent 只能在其已绑定能力的子集内筛选（采纳 #7 的安全边界）；
  4. capabilities 接口声明 `capabilitySelection`；
  5. 入口 B：`search_skills` + `load_skill`，只有存在未绑定的可见 Skill 时才注册这两个工具；带脚本或模板的 Skill 首期只加载正文。
- **验收**：以 #62 和 #7 的验收条目为准。另外验证：共享 Agent 无法越权挂载 Agent 所有者未绑定的连接器。

### SKL-10 Tool/Skill 历史版本退役 · P3 · 无 issue · `[x]`

- **现状**：只要有历史版本引用，对应的镜像和依赖缓存就永久保留（`docs/tools.md`「历史版本引用的环境始终保留」），没有退役机制。
- **方案**：定义历史版本退役规则：无在途 Run、超过保留期且不再被 Agent 绑定的版本可标为退役，退役后释放镜像和依赖缓存；被审计或历史 Run 引用的元数据保留。
- **关联**：SKL-04（资源回收）、PRD-03（独立执行服务也需要同一套规则）。

### SKL-11 Skill 脚本包按内容哈希复用 · P1 · #16 · `[x]`

- **说明**：SKL-03 已完成环境校验缓存、`content_hash` 只读目录和同步 IO 改造。#16 证据中“每次调用都读取整个包”的问题仍在，单列为本项；优先级沿用 #16 的 P1。#16 建议的容器预热池归入 PRD-03。
- **现状（2026-12-07 核实）**：`worker_tools.py:585` 每次 Skill 脚本调用都执行 `managed_script_resources`，`skill_package_runtime.py:233` 逐个 `read_resource` 读取固定包中的全部文件（上限 32 MiB）后再交给沙箱。只读目录已存在时，这些内容也会重新读取。
- **方案**：
  1. 授权和固定版本复核照常每次执行（`read_files=False` 的路径已经可以只做复核）；
  2. 本机已有该 `content_hash` 的只读目录、且校验通过时，直接复用，不再读取包内容；
  3. 只在首次落盘或校验失败时读取全包，同一 Worker 内对同一哈希的并发落盘只执行一次。
- **验收**：同一 Skill 版本连续调用时，只有第一次读取包内容（测试中断言读取次数）；撤权或固定版本不一致时仍返回 409。

### SKL-12 结果缓存扩展到 Skill 脚本与 MCP 只读工具 · P3 · #36 · `[x]`

- **说明**：SKL-05 已删除单目标试点配置，私有独立脚本可按版本声明 `cache_ttl_seconds`。#36 要求的“Skill 脚本和 MCP 只读工具同样适用”尚未覆盖，单列为本项。
- **现状（2026-12-07 核实）**：`script_result_cache.py:80-88` 只缓存当前用户私有、非 Skill 的独立 `SCRIPT` 工具，Skill 脚本（`tool.skill_id is not None`）、共享工具和 MCP 工具都不缓存。
- **方案**：
  1. Skill 脚本：缓存键加入 Skill 固定版本和包哈希，缓存声明写在 Skill 包的工具元数据中；
  2. MCP 工具：不依据远端的 `readOnlyHint` 开启缓存（设计不变量：不信任 MCP 工具注解），只有连接所有者在固定的工具版本上显式声明才缓存；缓存键加入连接版本和凭据归属（共享凭据与个人 OAuth 令牌分开）；
  3. 命中与未命中走同一个授权阶段（#36 建议），动手前先核对当前命中路径是否还有单独的复核。
- **验收**：Skill 脚本和声明了缓存的 MCP 工具可以命中；撤权、升级版本或更换凭据后不再命中；未声明的 MCP 工具始终不缓存。
- **后续**：方案第 3 步（命中与未命中走同一个授权阶段）未落地，与 #36 的通用执行指标一起见 SKL-13。

### SKL-13 缓存命中单次授权与通用工具执行指标 · P3 · #36 · `[x]`

- **说明**：SKL-05、SKL-12 已完成缓存声明、删除单目标试点，并覆盖 Skill 脚本与 MCP 只读工具。#36 还有两条建议未满足：命中时不再单独完整复核授权；`tool_reuse_probe` 改为由可观测性模块采集的通用工具执行指标。本项在 2026-12-07 复核 issue 时补入。
- **现状（2026-12-07 核实，`4a87107`）**：
  - 脚本：`worker_tools.py:592` 在 `prepare_fixed_tool` 中完成授权、生成缓存键后退出会话；`:601` 读取 Redis，命中时 `:603-605` 再执行一遍 `prepare_fixed_tool` 和 `script_result_cache`，比较缓存键后才交付。
  - MCP：`mcp_tool_provider.py:79-82` 命中后再次调用 `_prepare`，重新读取 OAuth 令牌、校验参数并组装凭据。
  - 结果：每次命中都要做两轮授权查询。
  - 指标：`measure_tool_execution`（`run_executor.py:613`）只用 debug 日志记录耗时和异常；脚本缓存结果只写 `script_result_cache outcome=` 的 info 日志（`worker_tools.py:629`），MCP 命中不记录；`measure_script_reuse`（`tool_reuse_probe.py:43`）仍只采样私有、非 Skill 的独立脚本。OTel 只导出模型调用 Span（`otel_model_calls.py`），没有命中率和耗时分布。
- **方案**：
  1. 在首次授权所在的阶段内读取缓存（在 `prepare_fixed_tool` 的上下文内读取，或由执行管线在授权完成后直接查缓存），命中时不再重新授权。授权和读取之间不插入外部等待；缓存键仍包含固定版本、包哈希和凭据归属。
  2. 如果评估后仍需保留命中后的复核（例如为了覆盖读取 Redis 期间发生的撤权），在 §12.3 记为与 #36 的差异，并写明实测的额外 SQL 次数和耗时。
  3. 在 `measure_tool_execution` 中统一记录工具类别、缓存结果（`hit`、`miss`、`invalidated`、`unavailable`）和耗时，按 OBS-03 的方式可选导出，不包含参数和结果。`measure_script_reuse` 并入这套记录或删除，Skill 脚本和 MCP 工具一并覆盖。
- **验收**：
  - 命中时授权相关的 SQL 次数与未命中路径的授权阶段相同（测试中断言）。
  - 撤权、升级版本或更换凭据后仍不命中。
  - 开启导出时可以按工具类别读到命中率和耗时分布；关闭时没有额外的导出开销。
- **实施**：统一从 Run 工具入口记录耗时和缓存结果。命中后仍用独立数据库会话复核，覆盖读取 Redis 期间撤权的竞态。实测开销和前后对比见 §12.3、§13.2。
- **依赖**：SKL-12、OBS-03。

---

## 6. 知识库（KB）

清单中的知识库条目都没有对应 issue，全部来自 analyze。

### KB-01 旧索引代清理 · P1 · `[x]`

- **现状**：`knowledge_backend.py:63-72` 注释写明历史发布代不自动淘汰；`read_knowledge_citation`（`knowledge.py:285-309`）要求索引代处于 READY 状态，历史引用依赖旧代。
- **方案（D3）**：
  1. 枚举增加 `RETIRED` 状态；
  2. 在 `_knowledge_cleanup_loop`（`run_worker.py:111`）中按保留规则把多余的代标为 RETIRED，并分批删除片段和 FTS 行；
  3. 引用读取遇到 RETIRED 代时返回专门的业务码，前端显示“引用所在版本已更新”。
- **验收**：连续编辑 5 次后只保留约 3 代；运行中 Run 引用的代不会被清理。

### KB-02 嵌入结果跨代复用 · P2 · `[x]`

- **方案**：以 `(嵌入身份, sha256(retrieval_text))` 为键，从上一活动代复制向量，只对变化的片段调用嵌入接口。

### KB-03 工具路径异常归一 · P1（小改动） · `[x]`

- **现状**：`knowledge_backend.py:129/158/162` 抛普通 `ValueError`；`knowledge.py:357` 在 try 块之外调用，Agent 工具路径拿不到明确的错误码。
- **方案**：改为抛 `KnowledgeProcessingError(code)`，统一转换为 409。

### KB-04 嵌入超长输入 · P2 · `[x]`

- **现状**：`embedding_adapter.py:115` 单条输入超过 8192 字节时，整次构建失败。
- **方案**：超长时只截断向量输入中的检索解释部分，或把片段拆成多个子向量；在索引统计中记录截断次数。

### KB-05 pgvector 原生列与 ANN 索引 · P2 · `[~]`

- **方案**：仅限 PG：建 `vector(d)` 列（或按维度分表）和 HNSW 索引，构建时双写；评估后上调 2000 片段上限和 180 s 构建时限。先做技术验证。

### KB-06 关键词相关度下限与模型重排 · P3 · `[x]`

- **方案**：关键词通道设最低覆盖率阈值；增加可选的 rerank 模型能力，默认关闭。

### KB-07 检索评测集 · P2 · analyze M11、§7 · `[x]`

- **方案**：
  1. 建立 ≥50 个带标注的问题（含无答案和改写问法），输出关键词、向量、混合三个通道的 Recall@K 和 MRR，在 CI 中设门禁；
  2. 同时收集目标知识库的规模数据：文档数、页数、扫描件比例（回答 analyze §7“知识库规模是否够用”）。这些数据决定 KB-05 的上限要调到多少。
- **顺序**：放在 B3 最前面。KB-02、KB-06 的改动都要附上评测对比，没有基线就无法比较。

### KB-08 按文档增量索引 · P2 · 无 issue（analyze 主表「索引更新与清理」） · `[x]`

- **现状**：任一文档变更都会触发整库重建；KB-02 只复用了未变化片段的向量，切分和发布仍按整库进行，单代受 2000 片段、180 s 上限约束。
- **方案**：只重新解析和切分变更的文档，未变化文档的片段直接带入新代；与 KB-05 一起评估上限调整。
- **验收**：修改一个文档时，只有该文档的片段被重新处理；KB-07 评测结果不下降。

### KB-09 命中片段前后文读取 · P3 · #66（知识库部分） · `[x]`

- **现状**：#66「能力开关」一节要求为知识库检索补充命中片段的前后文读取（如 `read_knowledge_context`，或索引侧父子分段），以解决跨段表格和长条款被截断的问题。目前只有 `search_knowledge_base`（`worker_tools.py:336`）。片段已保存版本内序号 `position` 和原文偏移（`models/knowledge.py:139-143`），不需要改动索引结构。§12.8 中“没有父子分块”仍暂不处理，本项是更轻的替代方案。
- **方案**：
  1. 新增只读工具 `read_knowledge_context(chunk_id, before, after)`：按同一索引代、同一文档版本的 `position` 读取相邻片段，总字符数设上限；
  2. 授权与 `search_knowledge_base` 一致：按本轮授权快照校验知识库，片段所在代已被清理时，按 D3 提示“引用所在版本已更新”；
  3. 返回内容按 SEC-10 作为不可信资料封装，相邻片段同样可以作为引用来源。
- **验收**：跨两个片段的表格或条款可以经一次检索加一次前后文读取完整取回；越权或已清理的代被拒绝；KB-07 评测结果不下降。

---

## 7. 个人记忆（MEM）

### MEM-01 记忆冲突更新 · P2 · `[x]`

- **现状**：`memory_extraction.py:218-225` 遇到同名记忆时丢弃新候选。
- **方案**：生成新版本，或把记忆置为“待确认”交给用户处理；推荐后者。

### MEM-02 删除硬编码同义词 · P2 · `[x]`

- **现状**：`memory_retrieval.py:52,77-79` 有贴合测试用例的“周报签名”正则。
- **方案**：改为用户可配置的记忆别名，或依赖向量召回；同步改写 `tests/test_memory_retrieval.py`。
- **前置**：VAL-02。删掉特例前先有召回评测，才能确认改写问法的召回率没有下降。

### MEM-03 用户修正后的记忆语义 · P3 · `[x]`

- **方案**：用户修正后，记忆转为 `source=manual`、清除 TTL，并解除与来源会话的级联删除。

### MEM-04 记忆导出 · P3 · `[x]`

- **方案**：在个人记忆页导出当前账号的有效记忆为带格式版本的 JSON。
- **D0 相关**：#65 要求协作空间中强制禁用个人记忆，到 PRD-09 时一并处理。

---

## 8. 工作区多 Agent（WS）

### WS-01 对账指令改为可选交付契约 · P2 · 无直接 issue（与 #41/#42/#58/#59 相关） · `[x]`

- **现状**：`workspace_chat.py:917-918` 对所有多成员任务都追加财务对账指令。
- **方案（D5）**：
  1. 新增 `WorkspaceDeliveryContract` 枚举；
  2. 路由的 Decision 增加 `delivery_contract`；
  3. 只有契约为 RECONCILIATION 时才注入对账指令并执行复算。
- **与 issue 的关系**：#41/#42/#58/#59 都在加强对账能力。先把对账收窄为可选契约，再在契约内部加强（WS-11、WS-12），可以避免加强后的逻辑影响非财务任务。

### WS-02 汇总的异常与摘录校验 · P1 · #44（并入 analyze 中的吞异常问题） · `[x]`

- **现状（HEAD 已核实）**：
  - `workspace_coordination.py:390-395` 任何一条摘录不合格都会 `break`，整份汇总被丢弃；
  - 摘录只要求 1 个字符以上，短片段可能断章取义、反转语义；
  - `:401` 的 `except Exception: pass` 吞掉供应商异常。
- **方案**：
  1. 不合格的摘录逐条剔除并计数，不影响其他合格摘录；
  2. 设最小长度，并把摘录扩展到完整句子边界；进一步按 #44 改为结构化区间（source_id + 偏移）；
  3. 异常写入 `summary_status=failed` 和失败分类，汇总文本中提示“摘录生成失败，可查看各成员原答”；
  4. 前端（原 FE-05）：汇总失败或有摘录被剔除时，在汇总卡片上显示提示，并提供展开各成员原答的入口。
- **B1 只做 1、3、4**，结构化区间放在 B7。
- **后续**：#44 中前端按偏移高亮的部分见 WS-19。

### WS-03 整轮预算结算 · P2 · #43 · `[x]`

- **现状**：`workspace_budget.py:54,63` 每次调用按 `2 × context_window` 预留，从不结算，与 `y-point-workspace-chat-plan.md:83` 不一致。按配置示例使用 200k 窗口的模型时，整轮只够 2 次调用。
- **方案（D4）**：
  1. 第一步：预留改为“输入估算 + `max_output_tokens`”；调用结束后按上游报告的 usage 写回差额；结果未知的调用由回收任务按保守估算结算；
  2. 第二步：随 ARCH-01 的 `ModelCallGuard` 演进为统一账本（#43 的完整方案）；
  3. 顺带处理 #58 第 4 点：没有预算行时，只对 083 迁移之前的轮次放行。
- **验收**：设置 Token 上限后，额度按实际用量扣减；进程中途退出时，未结算的预留保留。
- **进展**：普通 Run、工作区成员、路由和汇总共用账本。迁移 114 增加每用户日 Token 上限，按上海自然日计数。通过 `MODEL_CALL_USER_DAILY_MAX_TOKENS` 显式启用后，新请求才开始占用用户日额度。已有的 Run 和轮次账本保留原有记录。迁移 116 增加组织共享日额度。部署者用 `MODEL_CALL_BILLING_ORGANIZATIONS` 配置稳定的计费组织标识、用户 ID 与日上限，API 和 Worker 使用相同配置。用户和组织额度在同一事务预留，结算沿用发出请求时的日期及计费组织。单位目录和资源授权仍按 PRD-01 单独立项。
- **后续**：#68 提出的默认部署开销与整轮维度去留见 WS-23（D13）。

### WS-04 交接资料总量上限与一致的截断 · P2 · #47 · `[x]`

- **现状**：`workspace_handoff.py` 沿依赖链取全部前序（每步 16384 字符，没有总量上限）；续跑时改用 `answer[:6000]`，首次执行和续跑的截断长度不一致。
- **方案**：
  1. 设总量预算；
  2. 默认只传直接前序的全文，更早的步骤只给摘要和引用，需要时用工具读取；
  3. 首次执行和续跑使用同一套截断策略；
  4. 封装方式遵循 SEC-10。

### WS-06 历史读取：全量路径、N+1 与投影 · P1 · #40、#49 · `[x]`

- **说明**：#40 和 #49 的根因相同：`workspace_snapshot` 和 `workspace_handoff` 中逐条调用 `workspace_run_visible` 和 `workspace_answer`。#40 关注轮询，#49 关注全量读取和续跑，#49 正文也引用了 #40。两者的短期修复都是“批量预取”，合并为一项，分两步做。
- **现状**：
  - `unchanged` 判断要先完成整页投影和 sha256 才能比较游标，数据库查询一条都没省；每轮每个成员都逐条查询授权（#40）；
  - `workspace_chat.py:278` 的 `limit` 默认 None，不传时返回全部历史（HEAD 已核实）；
  - “继续”时对整个对话做一次全量投影；续跑时 `workspace_handoff.py` 最多取 36 行并逐行查询，同一请求内调用两次（#49）。
- **方案**：
  - **第一步（止血，P1）**：
    1. 默认 `limit=20`；
    2. “继续”只查询活跃和未完成的轮次；
    3. Run 和授权批量预取，同一请求内复用 `workspace_history` 的结果；
    4. 先比较游标再决定是否投影。游标包含对话版本、快照数据修订号和授权修订号，覆盖无 Run 事件的目录与汇总变更。
  - **第二步（P2）**：
    1. 建立物化读模型（投影表），由领域事件增量更新；
    2. 授权以“可用 Agent 集合 + 修订号”整体缓存，撤权时递增修订号并让受影响的投影失效。
- **验收**：一页 20 轮、每轮 3 个成员时，单次快照的 SQL 数量下降到常数级（测试中断言查询次数）；没有任何接口会在未分页时返回全部历史。

### WS-07 统一提交协议与轮次级事件流 · P2 · #50、#45（含原 WS-06 父轮次推送） · `[x]`

- **现状**：指定 Agent 走 `/ag-ui` SSE，自动匹配和多方协作走 `/dispatch` + 轮询；前端有三路重复轮询，空闲时也不降频（`WorkspaceChat.tsx:129-153`、`WorkspaceModelReply.tsx`、嵌入的 `Sessions` 的 `pollVisible`）。
- **方案**：
  1. 所有模式都通过 dispatch 提交（幂等键为 `request_id`），由服务端决定模式；
  2. 提供轮次级 SSE（共用 RT-06 的唤醒机制）；
  3. AG-UI 作为同一事件流的投影保持兼容；
  4. 前端只维护一条连接、一套状态机。
- **依赖**：RT-06、WS-06。
- **后续**：#50 中旧 `/ag-ui` 提交入口的退役见 WS-21。

### WS-08 工作区索引与 keyset 分页 · P2 · #48 · `[x]`

- **方案**：迁移增加 `(workspace_thread_id, workspace_turn)` 和 `(owner_id, is_deleted, archived, updated_at)` 两个复合索引；主对话列表改为 `(updated_at, id)` 游标分页。

### WS-10 路由确定性召回 · P2 · #46 · `[x]`

- **说明**：这一项解决了 analyze 中“大目录分批与淘汰赛 · 信息不足”的问题。issue 给出了 500/1200 个候选的场景：1200 个候选仅初筛就需要 50 次调用，超过默认 48 次上限。
- **方案**：
  1. 建立 Agent 能力索引（名称、描述、别名、Skill、工具摘要，加关键词倒排和向量），配置变更时增量更新；
  2. 路由分两段：先召回 Top-K，再由模型在 Top-K 内选择；
  3. 路由使用独立的预算作用域；
  4. 召回结果和选择理由写入路由记录。
- **关联**：WS-14。
- **前置**：VAL-01。召回 Top-K 的取值和是否保留模型淘汰赛，要用真实的目录规模和路由准确率数据来定。
- **后续**：#46 中未配置嵌入模型时的确定性召回见 WS-20。

### WS-11 对账复算加固 · P1 · #41、#58、#59 · `[x]`

- **说明**：三个 issue 改的是同一个复算函数（`workspace_coordination.py:324-364`）。#58 和 #59 都在“相关 issue”中指向 #41。分开做会让同一段代码连续改三次，所以合并为一项、按步骤推进。优先级按最高的 #41 取 P1，其中第 3、4 步属于 P3，可以放在后面的 PR。
- **现状**：
  - `:324` 数值不是纯数字的记录直接 `continue`；`:346` 按原字符串精确比较期间、单位、口径（#41）；
  - `:357` 只支持恰好两名成员；`:355` 超过 20 个键时静默截断；`:364` 用 `abs()` 计算差额，丢掉了方向（#58）；
  - 历史六列对账格式的解析路径仍作用于所有新交付（#59）。
- **方案**：
  1. 为期间、币种、千分位、中文数量单位和百分比建立规范化函数，统一转为 `Decimal`（#41）；
  2. 解析失败和超过上限被截断的记录都写入缺项并注明原因，不再静默跳过（#41、#58）；
  3. 支持 N 方比对：全部一致时为一致，否则列出各方的值；差额保留符号并标明“A − B”（#58）；
  4. 写一次性迁移，把历史六列交付转成 JSON 格式，然后删除六列解析代码（#59）。
- **验收**：#41 列出的 `CNY / 人民币`、`2026-11 / 2026年11月`、`12,480 / ¥12480 / 1.2万 / 12%` 都有回归用例；三方比对有回归用例；不再存在静默丢弃的分支。
- **前置**：WS-01（只在对账契约内生效）。#58 的第 4 点（没有预算行时放行）不属于复算，归入 WS-03。

### WS-12 补证原值归属由服务端绑定 · P2 · #42 · `[x]`

- **现状**：`workspace_coordination.py:333-335` 用 `member_name.endswith(label)` 判断补证原值的归属。
- **方案**：Agent 配置中声明它负责的数据源（台账），派发时写入 assignment 并随交付持久化。

### WS-14 @ 指派与路由理由 · P3 · #53 · `[x]`

- **方案**：只解析开头的那一个 @ 提及（正文中有邮箱地址不再导致失效）；服务端先做名称和别名的精确匹配；路由记录 `reason_type` 和简短理由。
- **后续**：#53 中路由理由展示和非 AUTO 模式的名称匹配见 WS-22。

### WS-15 意图判定只在服务端 · P3 · #52 · `[x]`

- **方案**：前端不再自带“继续”和“有什么 Agent”的正则；补充 continue、go on 等英文写法。

### WS-16 轮次序号 · P3 · #55 · `[x]`

- **方案**：服务端为每轮维护连续的全局序号；前端只显示服务端返回的序号（翻页后不再从“第 1 轮”重新计数）。

### WS-17 删除对话后的数据清理 · P3 · #56 · `[x]`

- **方案**：逻辑删除超过 N 天后，物理删除派发记录和预算行；在文档中写明保留期。

### WS-18 停止整轮写审计 · P3 · #57 · `[x]`

- **方案**：`cancel_workspace_turn` 补 `audit(db, "workspace.turn_cancelled", ...)` 并在测试中断言。改动很小，放在 B1。

### WS-19 摘录区间返回与前端高亮 · P2 · #44 · `[x]`

- **说明**：WS-02 已完成逐条剔除、最小长度、句子边界扩展、结构化区间校验和剔除计数展示。#44 建议中的“前端用偏移高亮原文位置”尚未完成，单列为本项。
- **现状（2026-12-07 核实）**：服务端生成 `excerpt_refs`（`workspace_coordination.py:560`）并随汇总持久化（`workspace_threads.py`），但快照接口不返回；前端只显示剔除数量（`WorkspaceChat.tsx:431`），`web/src` 中没有使用 `excerpt_refs`。
- **方案**：
  1. 快照接口在汇总中返回每条摘录的来源 Run 和起止偏移；
  2. 前端点击摘录时展开对应成员的原答，并高亮该区间；
  3. 偏移基于服务端校验时使用的同一份文本，成员原答后来被隐藏或撤权时不返回区间。
- **验收**：每条摘录都能定位到成员原答中的同一段文字；撤权后的成员不暴露区间；前端浏览器验证覆盖高亮。

### WS-20 未配置嵌入模型时的确定性召回 · P2 · #46 · `[x]`

- **说明**：WS-10 已实现能力索引加向量的混合召回和独立预算作用域，但只在显式配置嵌入模型时启用。#46 的大目录场景在默认配置下仍会出现，单列为本项。
- **现状（2026-12-07 核实）**：`workspace_routing.py:207` 只有在 `WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID` 已配置（`config.py:339`，默认为空）且候选超过 24 个时才做混合召回；否则 `choose_pages` 按每批 24 个把全部候选交给模型。1200 个候选时，仅初筛仍需约 50 次模型调用。
- **方案**：
  1. 默认用关键词倒排（名称、别名、描述、Skill 和工具摘要）召回 Top-K；配置了嵌入模型时再叠加向量通道；
  2. 关键词召回为空时才回退到分批路径，并对分批次数设上限，超出时提示用户缩小范围或点名成员；
  3. 用 VAL-01 的标注样本对比关键词召回、混合召回和分批路径。
- **验收**：未配置嵌入模型、目录有 1200 个候选时，路由的模型调用次数为常数级；VAL-01 样本的准确率不低于当前分批路径。

### WS-21 退役工作区旧 `/ag-ui` 提交入口 · P3 · #50 · `[x]`

- **说明**：WS-07 已让 Web 的三种模式都经 `/dispatch` 提交，并提供轮次级事件流。本项落实 #50 对工作区提交入口的收敛要求。
- **改造前**：`POST /workspace/threads/{thread_id}/ag-ui` 仍可创建任务并直接返回 SSE，Web 已经使用 `/dispatch`。
- **方案**：
  1. 按 2026-12-07 的确认直接删除旧路由、专用提交准备逻辑和弃用响应头及日志。
  2. 指定成员统一提交 `/dispatch` 的 `mode=manual`，通过主对话快照和轮次事件流读取进度，历史轮次继续沿用现有读取路径。
- **验收**：工作区只剩 `/dispatch` 一条提交路径；`docs/ag-ui.md`、Postman 集合和浏览器验证脚本同步更新。

### WS-22 路由理由展示与非 AUTO 模式的名称匹配 · P3 · #53 · `[x]`

- **说明**：WS-14 已只解析开头的 @ 提及，并在服务端做名称和别名精确匹配、记录 `reason_type`。#53 要求的“供页面展示”和“模型不可用时明确名称仍可继续”尚未完成，单列为本项。
- **现状（2026-12-07 核实）**：`workspace_dispatch.py:295-325` 把 `reason_type` 和理由写入派发记录的 `routing`，但快照接口不返回，前端也不展示；名称快捷匹配只在 AUTO 模式生效，正文中直接写出成员名称（不带 @）时仍交给模型判断。
- **方案**：
  1. 轮次投影返回 `reason_type` 和简短理由，轮次卡片上显示“点名命中 / 职责匹配 / 续跑”等标签；
  2. 消息开头是成员的完整名称或别名、后接分隔符时，按精确匹配处理；文本模型不可用时，明确的名称仍可直接派发；
  3. 手动和征询模式沿用用户的选择，只补充理由展示。
- **验收**：每种 `reason_type` 都能在页面上看到对应标签；模型不可用时，以成员全名开头的请求仍能派发；正文中只是提到成员名称时不会误触发。

### WS-23 预算账本按需启用与整轮维度去留 · P2 · #68 · `[~]`

- **现状（2026-12-07 核实）**：
  - #68 认为整轮预算账本面向 B 端私有部署是错位的：`WORKSPACE_CHAT_MAX_RESERVED_TOKENS`、`WORKSPACE_CHAT_MAX_RESERVED_COST` 默认为空（`config.py:333-335`），没有前端和 API 入口，却在默认部署下让每次模型调用多出 3–4 次数据库读写和行锁；
  - 核实：`reserve_run_model`（`workspace_budget.py:333`）在没有配置任何上限时，也会为每次调用写一条 `WorkspaceModelReservation`，结束时再结算；
  - 但这套账本已不只服务工作区整轮：Run 级 Token 预留（`check_run_token_reservation`）、用户日额度（迁移 114）、个人 API Key 月度额度（MDL-03）、组织日额度（迁移 116）都在同一账本上预留和结算。按 #68 整体删除会同时移除这些已发布的能力。
- **方案（D13）**：
  1. 先测量默认配置下每次模型调用的账本 SQL 数和锁等待，作为基线；
  2. 本次调用涉及的维度都没有上限时（Run `max_total_tokens`、整轮 Token/成本、用户日/月、组织日都为空），跳过预留和结算写入；用量统计由 `AgentRun.reported_*` 和模型调用记录承担；
  3. 任一维度配置了上限时，保持现有的“预留 → 结算 → 未知结果保留”语义，不倒退；
  4. 确认没有部署使用整轮 Token/成本上限后，按 #68 删除这一维度及工作区预算相关配置。`WorkspaceTurnBudget` 继续保存整轮及路由调用次数，`ModelCallGuard` 和预留明细继续支持 Run、用户日、个人 API Key 月和组织日额度；
  5. 防失控仍由单 Run 限额和编排硬约束（并发槽、单次补证、单次汇总、路由重试）承担，这一点与 #68 一致。
- **验收**：默认配置下，模型调用不再写账本（测试中断言查询次数）；配置任一上限时，WS-03 和 MDL-03 的回归全部通过；删除整轮维度时迁移提供 downgrade。
- **部署盘点**。在部署实际环境中用相同进程配置运行 `uv run python -m scripts.audit_workspace_budget`。脚本只输出配置开关及快照计数。若部署使用未包含 `scripts/` 的镜像，在部署目录将此脚本通过标准输入交给 API 容器里的 Python，使其读取实际环境变量和数据库。删除前确认 API 与 Worker 均未启用整轮上限，且带上限的旧轮次没有活跃 Run、待协调派发或待结算预留。本机 SQLite 的 40 条快照中有 2 条历史 Token 上限，以上活跃计数均为 0。本机 Compose PostgreSQL 有 0 条快照。两种本地部署的当前配置均无整轮上限。
- **迁移方案待验证**。暂停派发并排空在途结算后，用 `(thread_id, turn)` 归档历史 `max_tokens`、`reserved_tokens`、`max_cost`、`reserved_cost` 与 `currency`，再移除整轮预算表的这五个字段。保留计次字段、共享账本和原预留明细。降级时先还原字段和默认值，再按同一主键恢复归档值。升级后新增的轮次使用空 Token/成本上限、零预留和旧版默认币种，保留期间已累积的调用次数。先在两种数据库分别验证正向迁移和降级，再应用到已完成盘点的部署。
- **关联**：WS-03、MDL-03、RT-01。

---

## 9. Workflow 与 Agent 配置（WF / AG）

### WF-01 Workflow 与整轮预算对齐 · P2 · 无 issue · `[x]`

- **现状**：Workflow 每步最多 12 次调用，整轮默认上限只有 48 次。
- **方案**：新增 `WORKFLOW_MAX_MODEL_CALLS`；发布时若步数 × 每步上限超过平台上限，返回警告。

### WF-02 版本历史、删除与运行列表 · P3 · `[ ]`

### WF-03 API 触发与输入 schema · P3 · `[ ]`

- **依赖**：MDL-03（个人 API Key）。

### WF-04 主动调度与独立后台作业（原 IT-07） · P3 · `[ ]`

- **范围**：比“Workflow 定时触发”更大，覆盖 Agent 任务和直接脚本作业。按五批推进：A 计划管理与执行契约，B Agent 调度，C Shell/Python 作业，D 管理页面和对话工具，E 目标环境验收。
- **方案**：
  1. 在 Worker 中实现基于数据库的调度循环，不复用 APScheduler 骨架；
  2. Agent 任务复用真实会话 Run；直接脚本任务使用独立作业身份、固定已验证版本和现有沙箱，不伪造模型 Run，也不另建脚本发布系统；
  3. 支持持久触发、时间预览、去重、重叠与错过执行策略、授权复核、审批、取消和结果历史；“暂停计划”和“暂停在途执行”分别定义；
  4. 首期只做结构化时间规则；cron、事件/Webhook、日历和站外通知列入后续（见 §12.8）。
- **验收**：关闭浏览器后照常执行；多个 Worker 同时领取不重复；重启后触发去重；外部结果未知时保留原执行状态。
- **关联**：OPS-01。原迭代计划曾把这一项列为 P1，按 D0 重新评估优先级。

### WF-05 条件、并行与变量节点 · P3 · `[ ]`

- **关联**：PRD-06 的编排者循环。两者解决的问题有重叠，需要先决定走“静态 DAG”还是“动态编排”。

### AG-01 Agent 配置版本与回滚 · P3 · `[x]`

- **已有基础**：Agent 系统指令已有版本、SHA-256 和修改人记录，新 Run 固定版本，可用一至两条样本比较两个版本（`docs/runs-and-sessions.md`「系统指令版本与评测」）。
- **约束**：Prompt 资产的草稿、评审、发布和回退等有独立复用需求时再做；回退只影响之后的新 Run，不改变在途快照。

---

## 10. 产品方向（PRD，按 D0 立项）

这一组都是 issue 提出的新能力或路线图，规模较大，各自需要单独的设计评审。下表只做排序和依赖整理。

| ID | issue | 内容 | 建议优先级 | 前置 |
| --- | --- | --- | --- | --- |
| PRD-01 | #5（并入 analyze L1 用户组） | Agent 可见范围（仅自己/公开）；Skill、Tool、Agent 统一按单位授权；单位目录 | P2（B 端）/ P3（小团队） | 需要先有组织/单位数据模型；撤权要取消受影响的 Run |
| PRD-02 | #64 | 运行期 TaskList：受控放开 `write_todos`，持久化任务清单，通过 AG-UI 推送，前端显示进度 | P2 | RT-06（推送）；AG-UI 优先用标准 `STATE_SNAPSHOT/DELTA` |
| PRD-03 | #67（含 SKL-07） | 独立沙箱执行服务：gVisor 或 bwrap 双模隔离、国产芯片适配、预热池、单轮多步复用、`/output` 产物回收（细则见表下） | P2（B 端）/ P3 | SKL-07、SKL-04、SKL-10 |
| PRD-04 | #33、#35（hook 部分） | Extension 打包单元，以及闸门型/观察型 Hook（细则见表下） | P3 | ARCH-01、ARCH-02；D11 |
| PRD-05 | #35（子 Agent 部分） | 单轮内派生子 Agent，共用 `AgentExecutor` 接口 | P3 | ARCH-02、WS-03（统一账本）；先用锁定的 DeepAgents 版本对照原生子 Agent 的跨成员授权和中断行为 |
| PRD-06 | #60 | 编排者循环取代“一次规划、静态执行” | P3 | PRD-05、SEC-10 |
| PRD-07 | #61 | A2A / ACP 协议互通（原 IT-15，细则见表下） | P3 | ARCH-01、ARCH-02、PRD-04、MDL-03（机器身份） |
| PRD-08 | #63 | 工作区多 Agent 长期路线（总纲） | — | 作为 PRD-02、05、06、07 与 WS-03、WS-07 的总纲，不单独实施 |
| PRD-09 | #65 | B 端多人多 Agent 协作空间（群聊、群文件、白板、待办） | P3（需 D0 确认） | PRD-01、WS-07、SEC-10、SKL-09；与 D0 的原定位冲突 |
| PRD-10 | 无（analyze L2） | 企业身份接入：SSO（OIDC）、LDAP、MFA | P3；D0 确定为 B 端后提为 P2 | MDL-03（个人 API Key 先行，复用 AuthSession 吊销机制） |
| PRD-11 | 无（早期需求） | 智能问数：数据源与语义层、自然语言提问、SQL 与口径审阅、图表和表格、导出授权 | P3（需 D11 确认） | PRD-01；只读账号、SQL AST 白名单、行级权限 |

**PRD 细则**（来自早期迭代计划，立项时作为设计输入）：

- **PRD-03 独立执行服务**：
  - 执行协议覆盖有限操作、认证、任务租约、资源包传递、固定镜像与版本、结果与异常回收；
  - 分步迁移脚本和 MCP stdio 执行，提供兼容与回退方式，迁移验收后移除 API/Worker 的 Docker 权限；
  - 先测量冷启动、排队、吞吐和成本，再选择预热池、容器复用或快照；定义残留清理、用户隔离、配额和历史版本退役（SKL-10）；
  - 启动条件：部署要求收回 Docker 管理权限，或脚本持续争用业务主机资源（容量基线见 `docs/tools.md`「脚本沙箱容量基线」）；
  - 验收：独立服务和预热池分别验收，不能因为做了容器复用就认定多租户隔离已完成。
- **PRD-04 扩展点**：先盘点授权、预算、脱敏、计费、追踪中重复接入的需求，选一个真实场景定义 before/after model、tool 或 run 的最小扩展点；明确执行顺序、上下文字段、修改权限、超时、异常和审计；核心授权、预算和租约检查不能被扩展绕过，扩展不能吞掉取消和主流程异常；第三方动态加载等插件信任模型就绪后再开放。早期需求中的内置插件候选：网页抓取/搜索、浏览器自动化、RSS 轮询、SVG/Manim、开发工具、计划模式。
- **PRD-07 协议互通**：ACP 必须先明确具体协议、版本和目标产品，不能与 A2A 混用名称或能力承诺；远端声明不能当作本地授权；先与一个目标实现完成最小互通，并明确暂不支持的协议部分。

---

## 11. 模型、观测、前端、运维、文档

### 模型（MDL）

| ID | 优先级 | 内容 | 状态 |
| --- | --- | --- | --- |
| MDL-01 | P3 | 跨模型降级：主模型首数据前出错且重试耗尽后，切换到能力一致的备用模型，并在 Trace 中可见 | `[x]` |
| MDL-02 | P3 | 补齐嵌入供应商：Gemini、Bedrock（依赖已在 pyproject 中） | `[x]` |
| MDL-03 | P2（B 端）/ P3 | 个人 API Key 或服务账号，按用户的月度预算。#7 的外部前端集成和 #61 的机器身份都依赖它 | `[x]` |

### 观测（OBS）

| ID | 优先级 | 内容 | 状态 |
| --- | --- | --- | --- |
| OBS-01 | P2 | request_id 写入 Run 并贯穿 Worker 日志；校验客户端传入的 `X-Request-ID` 格式 | `[x]` |
| OBS-02 | P2 | `LOG_FORMAT=json` 结构化日志 | `[x]` |
| OBS-03 | P3 | 可选的 OTel 导出（GenAI 语义约定，只导出元数据） | `[x]` |
| OBS-04 | P3 | 模型调用列表返回首数据耗时 `first_data_ms`，Trace 页展示 | `[x]` |
| OBS-05 | P3 | 提示词与 Agent 评测：在现有双版本样本对比的基础上，增加数据集、评估器和指标（analyze 主表「提示词/Agent 评测」） | `[x]` |

### 前端（FE）

| ID | 优先级 | 内容 | 状态 |
| --- | --- | --- | --- |
| FE-01 | P1（一行改动） | AntD `ConfigProvider` 加 `locale={zhCN}`（`ThemeProvider.tsx:154`） | `[x]` |
| FE-02 | P2 | 跨标签页同步区分登录和退出（`api.ts:148,232`），避免一个标签页登录就把其他标签页踢回登录页 | `[x]` |
| FE-03 | P3 | EventSource 重连改为指数退避 + 抖动（`ag-ui.ts`） | `[x]` |
| FE-04 | P3 | 新增 `verify:workflows`、`verify:workspace` 浏览器验证 | `[x]` |
| FE-07 | P3（正式发布前） | 发布前前端专项：取得透明背景的品牌原始矢量素材，替换现在从 `docs/logos.png` 裁出的 PNG；用读屏软件做完整检查；确定目标浏览器矩阵（已验证 Chrome、WebKit 和 Linux Firefox，见 §13.3） | `[~]` |

工作区前端的轮询合并见 WS-07，轮次标签见 WS-16，意图正则见 WS-15。原 FE-05（汇总失败提示）已并入 WS-02，原 FE-06（审批过期展示）已并入 RT-02，与后端在同一个 PR 中完成。

### 部署运维（OPS）

| ID | 优先级 | 内容 | 状态 |
| --- | --- | --- | --- |
| OPS-01 | P3 | 删除未使用的 Celery 和 APScheduler 遗留代码；Redis 改为可选，或明确它的职责（RT-06 唤醒或 PRD-09 推送） | `[x]` |
| OPS-02 | P3（正式上线前必须） | 新增 `yp backup` / `yp restore --verify`，并完成一次恢复演练 | `[x]` |
| OPS-03 | P3 | 声明数据库支持范围（D7），并写明 SQLite 下的语义差异 | `[x]` |
| OPS-04 | P3 | 多 Worker 压测（前置：RT-05、RT-06）。先确定目标并发 Run 数、观察者数和数据库类型（analyze §7“水平扩展能力”），再按这些目标设计压测 | `[x]` |
| OPS-05 | P3 | 测试稳定性：早期记录中 SQLite 测试多次偶发 `database is locked`，确认当前是否仍复现，复现则定位并修复 | `[x]` |

### 文档（DOC）

| ID | 内容 | 状态 |
| --- | --- | --- |
| DOC-01 | iteration-plan 和 workspace-chat-plan 补 12-03/12-04 的实施记录；按 D0 更新非目标（iteration-plan 之后已删除，有效内容并入本文件，见 §12.10） | `[x]` |
| DOC-02 | 处理指向被 Git 忽略的 TODO 文件的链接，以及 `agent-os-gap.md`、自动化方案等缺失文件的引用 | `[x]` |
| DOC-03 | README 中 pgvector 和整轮预算的表述校准；条目完成后，若改变了对外行为，同步更新 README 和 `docs/` 对应专题 | `[x]` |

### 验证与数据（VAL）

这一组产出实测数据和验收结论，用来决定其他条目的优先级和参数。来源是 analyze §7“信息不足清单”和 M11。

| ID | 内容 | 影响的条目 | 状态 |
| --- | --- | --- | --- |
| VAL-01 | 路由评测：收集目标部署的 Agent 数量分布；建立带标注的路由样本，统计准确率、误派率和每轮调用次数 | WS-10（Top-K 取值、是否保留淘汰赛）、WS-14 | `[x]` |
| VAL-02 | 记忆召回评测：覆盖改写问法的召回样本集 | MEM-02 | `[x]` |
| VAL-03 | 补证（Agent Teams 试点）效果对比：在真实部门业务样本上比较开启和不开启补证时结论不同的比例 | WS-12 的投入、PRD-06 是否立项 | `[~]` |
| VAL-04 | 现场验收：按下方清单在目标环境实测（另见 frontend-redesign-plan.md:432-441、codex-analyze.md 后续清单） | RT-04、MCP-03、MCP-07、SKL-05、D12 | `[~]` |

知识库规模数据并入 KB-07，水平扩展目标并入 OPS-04。

<a id="val-04-目标环境验收清单"></a>

**VAL-04 目标环境验收清单**（汇总自早期计划文档）：

- **模型供应商**：OpenAI 官方、Anthropic 官方、Azure、Gemini、Bedrock 目前只有 mock 验证，逐家真实验证后标注支持等级（D12）。包括一键验证已声明能力（费用提示、停止、单项重验、嵌入维度）、跨供应商切换后续聊、重试分类的实际联调、公开思考与流式节奏、Prompt 版本评测的回答质量和耗时。
- **MCP 网络**：目标网络连通性；MySQL/PostgreSQL 上 MCP 相关迁移；17 个以上工具时的动态模式；stdio 强制终止；多 Worker 下的审批路由；第三方 MCP 联调。
- **存储**：S3 后端；脚本大结果和旧 MCP 结果；开启 `ARTIFACT_REQUIRE_MALWARE_SCAN`（ClamAV）后的上传与发布。
- **知识库**：真实 API 加独立 Worker 走完上传、索引、检索、引用；实际嵌入服务下的混合检索对照；真实业务 PDF 与扫描件；检索解释的准确性；双用户共享与撤权；并发、切代、租约、重启演练。
- **个人记忆**：双账号隔离、撤权、显式检索；目标供应商下的提炼质量与开销，补业务改写样本，复核召回率、误注入率和时延。
- **运行与诊断**：目标环境复核运行诊断的权限、告警和代表性 Run；Skill 模板生成 DOCX 报告的真实任务、脚本审批取数、发布后更新 Agent。
- **容量与缓存**：实际负载下的沙箱拒绝率和宿主资源余量；结果缓存试点的命中率、沙箱执行次数和整轮耗时，据此决定保留还是关闭试点（SKL-05 前置）。
- **故障演练**：票据过期、断网与重复事件、API 和 Worker 重启、Worker 不在线、长 Run 恢复、重复提交、产物延迟发布、迁移升级。

---

## 12. 对照表

### 12.1 Issue → 清单条目（61 个全覆盖）

两个条目并列时，前一个是已完成的原条目，后一个是 B10 补入的剩余工作（见 §12.11）。

| Issue | 条目 | Issue | 条目 | Issue | 条目 |
| --- | --- | --- | --- | --- | --- |
| #5 | PRD-01 | #29 | ARCH-06 | #50 | WS-07、WS-21 |
| #7 | SKL-09 | #30 | ARCH-05、ARCH-09 | #51 | SEC-10 |
| #10 | RT-06 | #31 | ARCH-04、ARCH-10 | #52 | WS-15 |
| #11 | MCP-03、RT-08 | #32 | ARCH-06、ARCH-11 | #53 | WS-14、WS-22 |
| #12 | MCP-02 | #33 | PRD-04 | #54 | ARCH-06 |
| #13 | MCP-01 | #34 | ARCH-08 | #55 | WS-16 |
| #14 | SKL-01 | #35 | PRD-04、PRD-05 | #56 | WS-17 |
| #15 | RT-09 | #36 | SKL-05、SKL-12、SKL-13 | #57 | WS-18 |
| #16 | SKL-03、SKL-11 | #37 | ARCH-07 | #58 | WS-11、WS-03 |
| #17 | ARCH-02 | #38 | SEC-10 | #59 | WS-11 |
| #18 | ARCH-01 | #39 | SEC-10、WS-04 | #60 | PRD-06 |
| #19 | ARCH-03 | #40 | WS-06 | #61 | PRD-07 |
| #20 | RT-08 | #41 | WS-11 | #62 | SKL-09 |
| #21 | RT-05 | #42 | WS-12 | #63 | PRD-08 |
| #22 | RT-09 | #43 | WS-03 | #64 | PRD-02 |
| #23 | RT-10 | #44 | WS-02、WS-19 | #65 | PRD-09 |
| #24 | MCP-07 | #45 | WS-07 | #66 | SKL-08、KB-09（其余见 §12.11） |
| #25 | MCP-04 | #46 | WS-10、WS-20 | #67 | PRD-03、SKL-04、SKL-07 |
| #26 | MCP-05 | #47 | WS-04 | #68 | WS-23（D13） |
| #27 | MCP-06、MCP-09 | #48 | WS-08 |  |  |
| #28 | SKL-06 | #49 | WS-06 |  |  |

### 12.2 清单中没有对应 issue 的条目（建议补建 issue）

| 类别 | 条目 | 建议 |
| --- | --- | --- |
| 安全（走私密通告） | SEC-01、SEC-02、SEC-03、SEC-04 | 先私下修复，发布后再补公开说明 |
| 安全（可公开） | SEC-05、SEC-06、SEC-07、SEC-11、MCP-08、SKL-07、SKL-10 | 公开 issue |
| 运行时 | RT-01、RT-02、RT-03、RT-04、RT-07、RT-11–RT-13 | 公开 issue；RT-01、RT-02 为 P1 |
| 知识库 | KB-01–KB-08 | 公开 issue；KB-01、KB-03 为 P1 |
| 记忆 | MEM-01–MEM-04 | 公开 issue |
| 工作区与 Workflow | WS-01、WF-01–WF-05、AG-01 | 公开 issue；WS-01 与 #41 互相引用 |
| 其他 | MDL-*、OBS-*、FE-01–FE-04、FE-07、OPS-*、DOC-*、PRD-11 | 可合并成几个汇总 issue |

### 12.3 与 issue 方案的差异

| Issue | 差异或补充 | 原因 |
| --- | --- | --- |
| #66 | 不直接删除 4 个 `create_*_artifact` 工具，先改为可开关（D8） | `--sandbox` 是可选部署参数，没有沙箱的环境会失去文件生成能力 |
| #62 | 移除数量上限的同时，改用 Token 预算约束（D10） | 防止 Skill 摘要元数据无界膨胀系统提示 |
| #7 | 并入 #62 的入口 A，采纳 #7 对共享 Agent 只能选子集的限制 | 两个 issue 改的是同一条提交链路 |
| #12 | 缓存工具定义时，必须保证会话重建和 list_changed 时重新核对 | 每次调用前的核对兼作 rug-pull 防护，不能因缓存而失效 |
| #20、#11 | 交回模型的错误要脱敏；结果未知的写调用不自动重试 | 不泄露上游错误；保持外部写的安全语义 |
| #28 | 导入脚本首次执行强制审批（D9） | 社区脚本属于不可信代码 |
| #43 | 分两步实施（D4），先在现有表上修结算 | 统一账本依赖 ARCH-01，先止血再重构 |
| #41/#42/#58/#59 | 先做 WS-01，把对账收窄为可选契约，再在契约内加强 | 对账指令目前作用于所有多成员任务（`workspace_chat.py:917-918`） |
| #37 | 需要同步修改编码规范 | 现行规范要求枚举统一放在 `app/core/enums.py` |
| #65 | 定位表述与 D0 的原定位冲突，需要先完成 D0 | 避免同时按两套定位开发 |
| #44 | 拆成两步：B1 先修“全有或全无”和吞异常，结构化区间放到 B7 | 前者改动小，收益立即可见 |
| #68 | 不整体删除预算账本，改为“未配置上限时跳过账本读写”；整轮 Token/成本维度在确认无部署使用后再删除（D13、WS-23） | 账本已同时承载 Run 级预留、用户日额度、个人 API Key 月度额度和组织日额度，整体删除会移除这些已发布的能力 |
| #36 | MCP 工具的缓存只认连接所有者在固定版本上的显式声明，不依据远端 `readOnlyHint`（SKL-12） | 设计不变量：不信任 MCP 工具注解 |
| #36 | SKL-13 按方案第 2 步保留命中后的授权复核。隔离 SQLite 中，私有脚本和 Bearer MCP 未命中均为 7 条授权 `SELECT`，命中均为 7 + 7 条。本次单次复核耗时分别为 20.45 ms、2.35 ms | 回归在从 Redis 读到结果后、交付前撤权，两条执行链均拒绝交付。首次授权发生在外部 Redis 等待之前 |
| #66 | 知识库“父子分段”先以按 `position` 读取相邻片段的工具替代（KB-09） | 不改索引结构，改动小；父子分块仍按 §12.8 暂不处理 |

---

### 12.4 合并与去重记录

下表中被并入的条目编号不再复用，保留空号，方便与旧版清单和讨论记录对照。

| 合并后条目 | 并入的内容 | 合并依据 |
| --- | --- | --- |
| RT-09 | 原 SKL-02（#15）+ 原 RT-09（#22） | 都是 `AuthorizedToolsMiddleware` 每次工具调用重载授权数据，用同一个按轮快照修复；#15 正文引用 #22 |
| WS-06 | 原 WS-06（#40）+ 原 WS-09（#49） | 根因都是 `workspace_run_visible`、`workspace_answer` 逐条查询，短期修复都是批量预取；#49 正文引用 #40 |
| WS-11 | 原 WS-11（#41）+ 原 WS-13（#58、#59） | 同一个复算函数（`workspace_coordination.py:324-364`），分开做要连续改三次 |
| RT-05 | 原 WS-05（并行上限配置） | 原条目已写明“最终并入 RT-05 的调度策略” |
| RT-08 | #11 的“单次调用超时交回模型” | 与 #20 是同一个“错误交回模型”出口；MCP-03 只保留会话重建 |
| WS-02 | 原 FE-05（汇总失败提示） | 前后端是同一个功能，一个 PR 完成 |
| RT-02 | 原 FE-06（审批过期展示） | 同上 |
| SEC-10 | #38、#39、#51 + analyze M4 | 都是“外部内容被当作指令”，用同一层不可信内容封装解决（上一版已合并） |
| SKL-09 | #62 入口 A + #7 | 改的是同一条提交链路（forwardedProps → DispatchIn）（上一版已合并） |
| WS-07 | #45 + #50 | #45 建议“与 #50 一起实施”，共用同一条轮次级事件流（上一版已合并） |
| ARCH-06 | #32 + #29 + #54 | 都是路由层承载业务逻辑或跨路由引用私有函数（上一版已合并） |

### 12.5 相关但保留为独立条目

| 条目 | 关系 | 不合并的原因 |
| --- | --- | --- |
| MCP-01 / MCP-05 / MCP-06 | 都会改到 `require_connection` 和撤权判断 | 改动性质不同（安全修复、删旧代码、解耦）。已规定顺序：MCP-01 先提供 `connection_valid`，MCP-05、MCP-06 只调用它 |
| MCP-02 / RT-09 | 都是“每次调用重复加载” | 加载对象不同（MCP 远端 tools/list 与本地授权目录），且 MCP-02 牵涉 rug-pull 防护 |
| RT-06 / WS-07 | 共用实时唤醒机制 | RT-06 是单 Run 的写入与推送，WS-07 是工作区轮次级事件流；WS-07 依赖 RT-06 |
| WS-06 / WS-08 | 都改善工作区读取性能 | WS-08 是索引迁移和分页方式，可独立上线 |
| RT-01 / WS-03 / WF-01 | 都是预算和上限 | 作用层不同（单 Run、工作区整轮、Workflow），由 D4 的统一账本最终收拢；默认部署的账本开销和整轮维度去留见 WS-23（D13） |
| WS-18 / SEC-06 | WS-18 是 SEC-06 中的一项审计事件 | WS-18 改动很小，放在 B1 先做；SEC-06 需要迁移 |
| SKL-07 / PRD-03 | SKL-07 是 #67 的第一步 | PRD-03 规模大、需要单独设计，SKL-07 可以先做 |
| WF-05 / PRD-06 | 静态 DAG 与动态编排有重叠 | 需要先决定走哪条路线，再决定合并或删除其中一项 |
| PRD-08（#63） | PRD-02、05、06、07 的总纲 | 只作路线图，不单独实施 |

### 12.6 对标基线差距项 → 清单条目（基线 `claude-analyze.md` 已删除）

| 差距项 | 内容（简） | 条目 |
| --- | --- | --- |
| H1 | 运行默认无上限、审批不过期 | RT-01、RT-02 |
| H2 | 知识库旧代不清理、全量重新嵌入 | KB-01、KB-02 |
| H3 | Nginx 安全头被覆盖、缺 CSP/HSTS | SEC-01 |
| H4 | 刷新令牌重放、Cookie 不轮换、登录计时侧信道 | SEC-02、SEC-03 |
| H5 | 被跟踪的开发密钥 | SEC-04 |
| M1 | 对账指令注入所有任务、汇总吞异常 | WS-01、WS-02 |
| M2 | 整轮预算只预留不结算 | WS-03 |
| M3 | 向量没有 ANN 索引 | KB-05 |
| M4 | 工具输出无不可信标注、交接全文累积 | SEC-10、WS-04 |
| M5 | MCP 不支持 OAuth 2.1 | MCP-07 |
| M6 | Docker socket 挂进 API 容器 | SKL-07（→ PRD-03） |
| M7 | 审计字段薄、Workflow 无审计 | SEC-06 |
| M8 | 记忆不能更新、硬编码同义词 | MEM-01、MEM-02 |
| M9 | 重试只识别两家供应商、无跨模型降级 | RT-04、MDL-01 |
| M10 | Agent、Workflow 无版本 | AG-01、WF-02 |
| M11 | 没有检索、路由、记忆评测集 | KB-07、VAL-01、VAL-02 |
| M12 | 无外部观测导出、日志非结构化 | OBS-01、OBS-02、OBS-03 |
| M13 | 凭据主密钥不能轮换 | SEC-07 |
| M14 | 队列和 SSE 的数据库压力 | RT-05、RT-06 |
| L1 | 没有用户组、团队、多租户 | PRD-01 |
| L2 | 没有 SSO、MFA、个人 API Key | PRD-10、MDL-03 |
| L3 | 没有按用户或模型的配额 | MDL-03 |
| L4 | Workflow 没有条件节点和触发器 | WF-03、WF-04、WF-05 |
| L5 | 没有模型重排 | KB-06 |
| L6 | 不支持 MCP resources/prompts/sampling | MCP-07（按需） |
| L7 | AntD 没设 locale | FE-01（多语言见 §12.8） |
| L8 | 一个标签页登录踢掉其他标签页 | FE-02 |
| L9 | Celery、APScheduler 遗留 | OPS-01 |
| L10 | 三方言数据库矩阵 | OPS-03 |
| L11 | 备份恢复只有文档 | OPS-02 |
| L12 | 文档与代码不同步 | DOC-01、DOC-02 |

analyze §4 主表里唯一的“过度设计”结论是“多数据库支持”，对应 D7 和 OPS-03。主表中“缺失”和“实现有偏差”共 47 行，已逐行核对：除上面的 H/M/L 外，没有编号的行也都有对应条目（如 SEC-05、MDL-02、MEM-04、MCP-08、KB-06、OBS-04、WF-05）。原先没有覆盖的 4 行已补上：提示词/Agent 评测 → OBS-05，API 访问令牌 7 天 → SEC-11，按文档增量索引 → KB-08，工作区汇总只挑摘录 → §12.8。

### 12.7 对标基线 §7 信息不足 → 清单条目

| 事项 | 条目 |
| --- | --- |
| 大目录路由是否过度设计 | VAL-01（数据），WS-10（实施） |
| 补证是否值得推广 | VAL-03 |
| 水平扩展能力 | OPS-04 |
| 知识库规模是否够用 | KB-07 |
| 真实供应商与网络 | VAL-04 |

### 12.8 明确不做或暂不做

前 7 行来自对标基线 §6.3（当前定位下可以接受的“不对齐”），其余来自早期计划文档和逐行核对。D0 确定为 B 端后，标注“D0”的几项需要重新评估。

| 事项 | 结论 | 理由 |
| --- | --- | --- |
| 多租户、组织层级 | 暂不做（D0） | D0 原定位“首期不建组织/租户模型”；单位授权先由 PRD-01 覆盖 |
| 单机 Docker 沙箱 | 暂不改造（D0） | README 已声明只适用于可信单机；SKL-07 先去掉 API 的 socket，完整隔离见 PRD-03 |
| Workflow 可视化编排、嵌套 | 不做 | 原 IT-11 已声明（见 `y-point-workspace-chat-plan.md`）；复杂分工由工作区路由承担 |
| AG-UI 客户端工具和客户端 state | 不做 | 服务端权威是有意的安全收窄，能力接口已如实声明（`ag_ui.py:46-66`） |
| 崩溃后自动重放 Run | 不做 | 副作用安全优先，保留“继续执行”的人工确认路径 |
| 严格知识库模式只输出摘录 | 保持 | 面向不可编造的场景，智能融合模式仍可综合表述 |
| 前端多语言（i18n） | 暂不做 | 目标用户为中文；只做 FE-01 的 AntD 中文 locale |
| 工作区汇总只挑摘录、不生成综合结论 | 保持 | 可核验优先；是否改为带引用的综合答复，等 VAL-03 的业务样本数据再评估 |
| 调度的 cron、事件/Webhook、日历、站外通知 | 暂不做 | WF-04 首期只做结构化时间规则 |
| 消息“重新生成、喜欢/不喜欢、分享” | 暂不做 | 前端占位已移除；反馈数据的持久化和用途要与 OBS-05 评测一起设计 |
| 回答 TXT 导出的界面开关 | 不提供 | 文件由模型调用工具生成；API 仍保留 `publish_answer_artifact` 参数 |
| 结果内容搜索 | 暂不做 | 业务需求明确后再做 |
| 模型响应缓存 | 暂不做 | 与脚本结果缓存（SKL-05）分开，单独评估 |
| 时间戳固定为 Asia/Shanghai | 保持（已知限制） | `app/models/base.py` 固定时区；PostgreSQL 带时区保存，其他数据库不带时区。跨时区部署或迁库前需评估 |
| 已知小偏差 | 暂不处理 | 不校验泄露密码库；审批不支持修改参数后批准；上下文用启发式计数；依赖哈希首次使用即信任，默认允许公网 PyPI；只识别有边框的表格；没有父子分块（命中片段的前后文读取见 KB-09） |

### 12.9 业界参考摘要（源自对标基线）

`claude-analyze.md` 是 `main@d6defe8` 时的对标快照，差距项已全部转为本文件条目。原文已删除，需要时用 `git show cc5d531:claude-analyze.md` 查看。这里只保留后续仍会用到的两部分。

**未完成条目的业界参考**

| 条目 | 业界参考做法 | 参考对象 |
| --- | --- | --- |
| SEC-07 | 多密钥解密加 CLI 批量重新加密，支持主密钥轮换 | cryptography MultiFernet、KMS 信封加密 |
| SEC-11、MDL-03 | 短期访问令牌加刷新轮换；程序化访问用个人 API Key，Key 绑定预算和 RPM/TPM | OAuth 2.0 安全 BCP、LiteLLM 虚拟 Key、Dify 应用 API Key |
| PRD-01 | 角色分级（owner/admin/editor/member），按用户组控制模型、知识和工具 | Dify 工作空间、Open WebUI 用户组 |
| PRD-10 | 先接 OIDC，再考虑 LDAP 和 MFA | Open WebUI |
| MCP-07 后续 | HTTP 传输授权基于 OAuth 2.1 + PKCE + Protected Resource Metadata（RFC 9728） | MCP 规范 |
| KB-05 | pgvector `vector(d)` 原生列加 HNSW/IVFFlat 索引 | pgvector |
| KB-06 | 权重融合或重排模型 | Dify、Open WebUI；Cohere、Jina、bge-reranker |
| KB-08 | 按文档增量索引，旧版本可回收 | Dify 知识库 |
| MEM-01 | 用 ADD/UPDATE/DELETE 合并新旧记忆，新偏好可以覆盖旧偏好 | mem0、LangMem |
| MDL-01 | 指数退避加熔断，跨模型 fallback | LangChain `with_fallbacks`、LiteLLM router |
| MDL-02 | 支持 Cohere、Jina、Bedrock、Gemini 等嵌入供应商 | Dify、Open WebUI |
| OBS-03 | OTel GenAI 语义约定，可接外部观测平台 | Langfuse、LangSmith、Opik |
| OBS-05 | 数据集加评估器加在线评估 | LangSmith |
| AG-01、WF-02 | 配置版本化，草稿、发布、历史回滚，按应用查看运行日志 | LangGraph Assistants、Dify |
| WF-03、WF-04 | API Key 调用、定时触发、Webhook | LangGraph cron、n8n schedule |
| WF-05 | 节点类型：LLM、条件分支、循环、代码、HTTP、变量聚合、模板、人工输入；输入 schema 和步骤输出变量 | Dify、n8n、Coze |
| PRD-03、SKL-07 | 执行面与控制面分离：独立执行服务或远程沙箱，gVisor/microVM 隔离 | E2B、Daytona、gVisor |
| SKL-06 | 兼容 SKILL.md 标准格式 | Anthropic Agent Skills |
| OPS-02 | 一键备份恢复，并演练同一恢复点 | — |

**重新对标时沿用的方法**

- **对标对象**：Dify（定位最接近的自托管平台）、LangGraph Platform + LangSmith（同一运行时抽象）、Open WebUI（团队自建对话工作台）、通用规范（MCP 规范、OWASP ASVS 与会话管理、OWASP LLM Top 10、容器沙箱实践）。不单列 n8n、Coze。
- **结论取值**：符合业界、实现有偏差、缺失、过度设计、信息不足。“定位下可接受”写在依据里，不改变结论本身。
- **对齐度等级**：高 = 主表“符合业界”≥70% 且没有高优先级偏差；中 = 45%–70%，或核心链路对齐但存在局部可修复的高优先级偏差；低 = <45%，或核心链路有结构性缺陷（没有权限复核、副作用保护或持久化恢复）。
- **基线结果**（`main@d6defe8`）：94 项中符合 43 项（45.7%）、偏差 30、缺失 17、信息不足 3、过度设计 1，整体为“中”。分维度：运行时可靠性与副作用安全为高，工具/MCP/沙箱安全工程为高（单机定位），知识库为中，身份与治理为中低，编排为中低，观测为中。

### 12.10 早期计划文档的去向

以下文件已删除，仍有效的内容按下表并入本文件。

| 文件 | 有效内容的去向 | 原文 |
| --- | --- | --- |
| `y-point-agent-platform-iteration-plan.md` | 产品边界 → §0.3 D0；设计原则 → §0.2 设计不变量；IT-07 → WF-04；IT-08 → RT-11；IT-12 后半段 → RT-12；IT-10/13/15 → §10 PRD 细则；IT-09 → AG-01；IT-11 → PRD-05 前置与 `y-point-workspace-chat-plan.md`；各批次目标环境验收 → VAL-04 清单；小决定 → §12.8 | `git show cc5d531:y-point-agent-platform-iteration-plan.md` |
| `claude-analyze.md` | 差距项 → §12.6、§12.7；未覆盖的 4 行 → OBS-05、SEC-11、KB-08、§12.8；业界参考与对标方法 → §12.9 | `git show cc5d531:claude-analyze.md` |
| `y-point-server-todo.md` | 请求级上下文预检 → RT-13；历史版本退役 → SKL-10；智能问数与插件目录 → PRD-11、PRD-04、D11；供应商支持等级与计费 → D12、VAL-04；ClamAV、MCP 目标环境项 → VAL-04；测试偶发锁 → OPS-05；时区 → §12.8 | 未纳入版本库，无法恢复 |
| `y-point-web-todo.md` | 品牌素材、读屏检查、浏览器矩阵 → FE-07；智能问数 → PRD-11；消息反馈与分享、TXT 导出开关 → §12.8；知识库现场验收与故障演练 → VAL-04 | 未纳入版本库，无法恢复 |

页面实现、浏览器检查和真实联调的证据，今后记在 §13 对应条目的「验证」中，不再另建 TODO 文件。

### 12.11 未关闭 issue 的剩余工作（2026-12-07）

- **首轮**：2026-12-07 在 `ffa3697` 上逐一核对当时仍未关闭的 21 个 issue。已经实现或修复的部分不再新增条目，只把仍未满足的建议或验收项补成 B10 条目，或指向已有条目。
- **已关闭**：B10 条目完成后，#16、#27、#30、#32、#44、#46、#50、#53 已于当天附说明关闭。
- **复核**：同日在 `4a87107` 上复核剩余的 13 个 issue，没有新开的 issue。#36 的剩余建议补为 SKL-13；其余 issue 的剩余部分已有条目，不重复立项。

| Issue | 已完成的条目 | 仍未满足的部分 | 去向 |
| --- | --- | --- | --- |
| #31 | ARCH-04；ARCH-10 部分完成 | 工作区路由与额度、Workflow、会话及知识与记忆已接入配置注入。`app/` 的直接读取降至 78 处，服务层降至 53 处。MCP 发现、OAuth 和结果缓存仍有业务配置读取，最终白名单及余下测试注入待完成。 | ARCH-10 |
| #36 | SKL-05、SKL-12、SKL-13 | 工具命中率和耗时分布已可导出。读取后授权复核按 §12.3 保留 | SKL-13 已完成，变更待合入 |
| #68 | WS-23 部分完成（无上限时跳过额度预留与结算） | 本地盘点和历史快照回归已完成，已记录可逆迁移方案。需取得其他部署的盘点结果后再实现及验证迁移。 | WS-23、D13 |
| #66 | SKL-08（工具清理与合并、`tool_search` 累加、`read_tool_result`、`ask_user`、能力开关、目录一致）、SKL-09（`search_skills`/`load_skill`）、KB-09（知识片段前后文） | 删除 4 个 `create_*_artifact`（D8：等沙箱代码执行默认可用）；沙箱代码执行与 `/output` 产物发布；`update_task_list`；联网搜索与网页读取；`request_workspace_evidence` 泛化为子任务委派；协作空间中关闭个人记忆 | PRD-03 与 D8；PRD-02；PRD-04；PRD-05、PRD-08；PRD-09 |
| #67 | SKL-04、SKL-07、SKL-10 | 独立沙箱服务、双模隔离、国产芯片、预热池、`/output` 回收 | PRD-03 |
| #5 | — | Agent 仍没有 `visibility` 字段，只能逐个用户共享；三类资源都没有单位授权和单位目录 | PRD-01 |
| #33 | — | Extension 打包单元与 Hook | PRD-04 |
| #35 | — | Hook 扩展点；单轮子 Agent | PRD-04、PRD-05 |
| #60 | — | 编排者循环 | PRD-06 |
| #61 | — | A2A 协议互通 | PRD-07 |
| #63 | — | 多 Agent 长期路线（总纲） | PRD-08 |
| #64 | — | 运行期 TaskList（`write_todos` 仍在保留工具名中禁用，没有 `update_task_list`） | PRD-02 |
| #65 | — | 多人多 Agent 协作空间 | PRD-09（需 D0） |

- **关闭建议**：
  - ARCH-10、SKL-13、WS-23 完成后，分别关闭 #31、#36、#68。
  - 只映射到 PRD 的 issue 保持打开，作为立项讨论入口。
  - #66 待 PRD-03 和 D8 收尾后关闭，或改为只跟踪剩余项。
- 更早关闭的 issue（如 #43、#58）不在本表中。

---

## 13. 实施记录

> **核实基准**：2026-12-06 的工作区代码，以当前分支及未提交改动为准，迁移已到 `126_sandbox_job_kind.py`。逐条对照 §1–§11 的方案和验收，复测结果记在对应条目。
>
> - **状态以本节为准**：正文的状态标记已与本节同步。
> - **提交拆分**按 §0.2「一项一个 PR」，以 13.2–13.4 的条目为单位。
> - **代码证据的写法**：采用 `文件:行号`，行号是核实时的位置，后续会漂移。
> - **「待验收」**：指只能在目标环境、真实模型或远端 CI 上确认的事项，代码本身无法证明。这类事项不影响「已完成」的判断，单独列出。
> - **维护方式**：每个条目只保留一行。推进条目时直接改写对应行，不追加流水记录。

### 13.1 状态总览

| 批次 | 条目数 | 已完成 `[x]` | 部分完成 `[~]` | 未开始 `[ ]` |
| --- | --- | --- | --- | --- |
| B1 快速止血 | 10（另含 RT-09 第 1 步） | 10 | — | — |
| B2 运行上限与授权一致性 | 5 | 5 | — | — |
| B3 知识库与资源回收 | 5 | 5 | — | — |
| B4 架构核心重构 | 8 | 8 | — | — |
| B5 运行时 / MCP / Skill | 12 | 12 | — | — |
| B6 提示注入统一防护 | 2 | 2 | — | — |
| B7 工作区正确性与实时化 | 13 | 13 | — | — |
| B8 治理与观测 | 14 | 13 | 1：KB-05 | — |
| B9 能力扩展 | 28 | 23 | 1：FE-07 | 4 |
| 持续 | 8 | 6 | 2：VAL-03、VAL-04 | — |
| B10 未关闭 issue 收尾 | 13 | 11 | 2：WS-23、ARCH-10 | — |
| **合计** | **118** | **108** | **6** | **4** |

- PRD-01 至 PRD-11 按 D0 单独立项，不计入本表。
- RT-11、RT-12、RT-13、SEC-11、SKL-10、KB-08、OBS-05、FE-07、OPS-05 是删除早期计划文档时补入的条目（见 §12.10）。
- B10 的 13 个条目是 2026-12-07 按未关闭 issue 补入的剩余工作（见 §12.11），其中 SKL-13 是同日复核时补入的。

### 13.2 已完成（108）

「与方案的差异」只记录实际做法和方案写法不同、但满足验收标准的地方，以及遗留的小问题。

| 条目 | Issue | 实现要点与代码位置 | 迁移 | 与方案的差异 / 待验收 |
| --- | --- | --- | --- | --- |
| ARCH-01 | #18 | 会话建 Run 的事务下沉到 `session_runs`，路由与工作区共用。预算守卫、终态级联、领取筛选改成可注册的策略，默认由 `run_policies` 装配工作区实现。`app/services/sessions/session_runs.py:110`、`run_policies.py:43-48`、`run_manager.py:325,551` | — | `app/services` 中已没有 `app.api` 导入 |
| ARCH-02 | #17 | `ToolSpec` 带来源函数 `ToolSource`。各来源经 `ToolRegistry.register` 统一校验写工具策略，MCP 由 `McpToolProvider.specs` 接入，提示词按工具 metadata 拼装。`tool_registry.py:103,132,142`、`worker_tools.py:727-750`、`runtime_adapter.py:292-302` | — | `ToolSource` 是返回 spec 列表的函数类型，authorize/invoke/record_invocation 不是协议成员。执行器里按工具名分支只剩 `read_file`，属于验收允许的例外 |
| ARCH-03 | #19 | 准备阶段配置 `RunAnswerPolicy` 和 `ArtifactDelivery`。以前执行循环和终态各自判断严格知识库模式。现在空草稿交给选定的复核器，严格模式交付证据不足提示，普通对话写入 `empty_response`。产物补救最多重试一次，审批暂停和恢复沿用检查点。四阶段与异常映射各有定向测试，固定比对公开事件顺序、终态和失败码。见 `app/services/runs/run_executor.py:1311,1359,1591,1784,1881`、`tests/test_run_executor.py:2883` | — | `uv run --with pytest-xdist pytest -q -n 6 --dist=loadfile --tb=short` 得到 1289 通过、35 跳过。另跑真实 Ollama `llama3.2:1b` 持久化测试 1 通过 |
| ARCH-04 | #31 | 中间件从不可变 RunContext 取得租约、预算、时限及授权快照，构造参数 18 → 3。以前创建 DOCX、读取附件和渲染报告模板分别读取全局存储目录和后端。现在可为一次 Run 注入私有目录、对象存储、扫描及配额，同轮附件读取、产物暂存和失败清理使用同一份配置。测试运行把 DOCX 和 PDF 写到各自隔离目录，取消后仅清理当前运行的暂存文件。私有工具结果的 7 天保留期和单轮 1 份上限也可按运行注入，第二次远端业务仍成功并返回结果不可用提示。见 `run_executor.py:1206`、`artifact_store.py:254`、`tool_registry.py:58`、`app/cli/run_worker.py:275`。附件、报告及执行器定向复测 22 项通过、2 项跳过 | — | 运行权限和撤销状态在调用时复核，部署口径的 API 和维护任务仍从入口读取配置 |
| ARCH-05 | #30 | 以前 PDF、表格、HTML 等解析器反向引用解析入口，入口运行时再导入各实现。现在各解析器共用 `knowledge_content.py:17` 中的错误类型与原文结构，损坏文件的失败类别仍可跨子进程传回。会话审批直接引用 `run_errors.py:9`。`knowledge_parser.py:19`、`session_approval.py:20`。按 `app/` 中函数内 `from app.*` 语句统计，本批 24 → 14。`uvx --from import-linter==2.5.2 lint-imports --no-cache` 得到 1 kept、0 broken | — | 剩余 14 处包括 Skill/工具的现存循环依赖及沙箱 CLI 按需初始化数据库。GitHub Actions 的分层工作流显示 0 次运行，待远端 CI 验收 |
| ARCH-06 | #32、#29、#54 | 新增 `skill_publish`、`skill_access`、`message_attachments` 服务。路由之间已没有 `from app.api.v1.x import _y`，发布逻辑由服务层直接测试。`skill_publish.py:26`、`tests/test_skill_packages.py:199` | — | 方案中的「路由只做 DTO 转换」：`workspace_chat.py` 和 `agent_sessions.py` 已做到；`ag_ui.py:146-276` 仍有 6 处 `select(`、4 处 commit，`skill_packages.py:165-477` 仍有 8 处 `select(`、4 处 commit |
| ARCH-07 | #37 | `app/core/enums.py` 拆成 `app/core/enums/` 下 13 个领域模块，包入口保留原导入方式。规范已同步到 `BACKEND_GUIDELINES.md:100` 和 `CONTRIBUTING.md:49` | — | `codex-analyze.md` 里指向 `app/core/enums.py` 的链接已失效 |
| ARCH-08 | #34 | 同步 SQLite 检查点移到 `tests/test_runtime_checkpoint.py:67`，`runtime_checkpoint.py` 只保留异步版本 | — | 无 |
| RT-01 | analyze H1 | 默认上限：调用模型 30 次、调用工具 50 次、执行 1800 s；单次模型超时 300 s，递归上限 512。四类 Run 经 `create_run` 统一补默认值，等待审批时暂停计时，超时转为 `timed_out/execution_timeout`。`config.py:144,176,193-195`、`run_manager.py:274-286`、`run_executor.py:1282-1302` | 085、086 | 幂等比对改用 `requested_runtime_limits` |
| RT-02 | — | `AGENT_APPROVAL_TTL_SECONDS=86400`。审批过期后 Run 转为 `timed_out/approval_expired`，释放线程并写审计 `approval.expired`，迟到的审批会被拒绝。前端显示截止时间。`run_manager.py:1122-1171`、`run_worker.py:317`、`RunApproval.tsx:30,106` | — | 无 |
| RT-03 | — | `WORKER_SHUTDOWN_GRACE_SECONDS=60`。Worker 收到信号后停止领取，等到宽限期结束再取消剩余任务，相应 Run 记为 `cancelled/worker_shutdown`；Compose 中 `stop_grace_period` 为 120 s。`run_worker.py:170,222-226`、`run_manager.py:1222-1240` | — | 无 |
| RT-04 | — | 按 HTTP 状态码统一分类，覆盖 OpenAI、Anthropic、httpx、botocore、google.genai 和 google.api_core。参数化单测断言每家 429 可重试、403 不重试。`model_connection_retry.py:17-21,60-88`、`tests/test_model_connection_retry.py:40-79` | — | google-api-core 用例使用 `importorskip`，默认环境会跳过 |
| RT-05 | #21 | `RunQueue.claim_batch` 在 PG 上用 `FOR UPDATE SKIP LOCKED` 领取，同一事务写租约，其他库仍走 CAS。新增 `(state,create_time,id)` 和 `(state,lease_expires_at)` 两个索引，PG 另加部分索引。并行上限由配置 `WORKSPACE_CHAT_PARALLEL_LIMIT` 经策略注入。`run_dispatcher.py:67-124`、`090_run_queue_indexes.py:19-26` | 090 | 没有单独的 `enqueue`/`release`：入队沿用 `create_run`，释放靠状态转换。**待验收**：PG 上 3 个 Worker 领取 200 个 Run 无重复，`EXPLAIN` 走索引（原记录自述已通过） |
| RT-06 | #10 | 流式增量按 150 ms、2 KiB 或消息边界合批写入。事件序号改由独立游标表 `yp_run_event_cursor` 分配，模型增量不再更新 Run 主行。PG 用 NOTIFY 唤醒 SSE，其他库回退为 0.2 s 轮询。`run_executor.py:914-985`、`run_event_cursor.py:17-44`、`app/db/run_event_notifications.py:46-60` | 091、092 | 工具事件和边界事件仍然每条让 `AgentRun.version` 加 1。**待验收**：MySQL 上并行工具加流式输出不再出现 `RunConflictError` |
| RT-07 | — | 非终态 Run 每 10 s 发一次心跳，连接上限 3600 s；只有终态且在等待产物时，才在空闲 60 s 后断开。`runs.py:74-76,345,409-413` | — | 无 |
| RT-08 | #20、#11 | 工具异常统一转成 `ToolMessage(status="error")`，只带公开失败码，交回模型继续执行。只有写操作且结果未知时，才终止整轮。`run_executor.py:717-801` | — | 无 |
| RT-09 | #22、#15 | Skill 只在 Agent 创建和修改关联时加锁。Run 开始时加载工具目录和 Skill 路径表，`read_file` 只查本轮路径。撤权代次存在全局单行表 `yp_run_authorization_revision`，由触发器递增；心跳比对代次，变化时重新复核。`skill_access.py:38-48`、`run_executor.py:384,571,1121-1153` | 110 | 代次是全局一行，任意相关写入都会让所有 Run 在下一次心跳时全量复核（偏保守）。**待验收**：MySQL 上并发读同一公开 Skill 时不阻塞发布 |
| RT-10 | #23 | 以前「目录 first」和「目录 second」占用 Anthropic 第二个系统块。现在授权目录、当前模型接入信息及工作区引导仅在发请求时放到当前用户原文之前。旧历史和工具消息顺序保留，资料同时计入摘要、记忆与发送前预算。见 `runtime_adapter.py:84,116,158`、`tests/test_runtime_checkpoint.py:40`。SDK 两轮实际编码中的系统块完全一致，均带 `cache_control: ephemeral`。真实 DeepSeek 在 11 类正常资料及 11 类冲突资料场景下均正确调用工具并输出 42（`YPOINT_TEST_PROMPT_MODEL_ID=2 uv run pytest -qs tests/test_prompt_assembly.py -k live`）。会话分支和供应商超时恢复按新出站结构复测 4 项通过 | — | 开发库 4 条连接均为 OpenAI 兼容型。Anthropic 二轮实际命中与首 Token 对照待用 `YPOINT_TEST_ANTHROPIC_CACHE_MODEL_ID="$ANTHROPIC_MODEL_ID" uv run pytest -qs tests/test_runtime_checkpoint.py -k live_anthropic_cache` 验收 |
| SEC-01 | — | 新增 `deploy/nginx/security-headers.conf`（nosniff、Referrer-Policy、CSP Report-Only），在 server 级和三个 location 都引入，HSTS 只在 HTTPS 模板设置。`locations.conf:4,30,35,40`、`tests/test_deployment_proxy.py:28-36` | — | CSP 仍是 Report-Only，没有 report-uri。**待验收**：`verify:navigation/chat/previews` 运行时无 CSP 报告 |
| SEC-02 | — | 刷新时做 CAS 轮换并回写 Cookie，宽限窗口 10 s。窗口外再次出示旧令牌时吊销会话，并写审计 `auth.refresh_reuse`；访问令牌绑定 `sid`。`identity.py:133-181`、`auth.py:128-135`、`security.py:117-129` | 087 | 无 |
| SEC-03 | — | 未知用户也会对哑哈希执行一次 bcrypt。锁定改为「账号+IP」与「IP 总量」双重计数，uvicorn 开启 `--proxy-headers`。`identity.py:27-35,80-115` | — | 无 |
| SEC-04 | — | 已跟踪的 `.env.*` 中 `SECRET_KEY` 都是占位值。`yp dev` 首次启动时生成随机密钥，写入被 Git 忽略的 `.env.development.local`。生产和预发布拒绝短密钥和已泄露的开发密钥。`ypoint_cli/dev.py:158-167`、`lifespan.py:80-84` | — | Git 历史中的旧密钥，需要在用过它的环境轮换 |
| SEC-05 | — | 默认 `DEBUG=False`、`DOCS_ENABLE=False`、`ALLOW_ORIGINS=[]`，由开发和测试配置显式开启。生产环境开启调试或接口文档时启动失败。`config.py:102,109,114`、`lifespan.py:85-86` | — | 预发布环境不做该校验（方案只要求生产） |
| SEC-06 | — | 审计增加 ip、request_id、resource_type、resource_id 字段，并补齐 workflow、刷新重放、审批过期和整轮取消事件。管理端支持过滤和游标分页。`identity.py:38-60`、`users.py:33-61` | 105 | 新增字段没有索引，数据量大时过滤会全表扫描 |
| SEC-10 | #39、#38、#51 | 统一封装工具结果、知识、记忆、附件、路由分工、前序交付和补证。以前知识库目录的描述以裸 JSON 进入系统提示。现在 `knowledge_scope` 带随机边界、来源和 Run ID，文档名仍可供模型选库。补证请求按指标、期间、口径、缺失项传递。见 `app/services/runs/prompt_assembly.py:15`、`app/services/runs/runtime_adapter.py:306`、`tests/test_prompt_assembly.py:38` | — | `uv run pytest -q tests/{test_prompt_assembly,test_runtime_checkpoint,test_knowledge_answer_policy,test_workspace_chat,test_mcp_results,test_image_context,test_memory_retrieval}.py` 得到 88 通过、4 跳过。真实模型对照见 §13.5 |
| MCP-01 | #13 | 统一函数 `connection_valid` 检查删除、启用、归属、版本绑定和撤权代次。目录预检、执行策略、同步、共享、凭据借用都调用它，`require_connection` 已删除。`mcp_access.py:17`、`mcp_policy.py:157`、`mcp_sync.py:109` | — | 共享状态由调用方在其后检查，效果等价 |
| MCP-02 | #12 | 工具目录按会话缓存，收到 `list_changed` 或传输异常时失效；服务端不支持该通知时，每次调用都重新拉取。每次调用只做一次 UPDATE。`mcp_tools.py:35-89`、`mcp_sessions.py:97-148` | — | 缓存的是完整目录而不是指纹，效果等价 |
| MCP-03 | #11 | 连接配置有 `stateful` 标记，无状态连接过期后透明重建。收到 404 时，只读调用或尚未发出的调用重试一次；单次超时不销毁会话。`mcp_connections.py:72-96`、`mcp_sessions.py:180-263` | — | **待验收**：真实远端服务的 400 s 空闲场景 |
| MCP-04 | #25 | 出站解析统一由 `resolve_http_endpoint` 处理，在线程中调用 getaddrinfo；更新接口先解析，再加锁复核版本。`outbound_http.py:19,38`、`mcp_connections.py:134-138` | — | 无 |
| MCP-05 | #26 | 删除 `/tools/mcp/discover`，旧的 `mcp_url` 工具迁移为独立连接，Tool 入参不再接受 URL 或 bearer，两条执行路径都经 `deliver_mcp_result` 输出。`089_mcp_legacy_connections.py`、`mcp_results.py:59` | 089 | 为了重算历史审批签名，保留了 `UserToolVersion.mcp_url` 列。只读远端错误分支另有一段 8 KiB 截断。旧字段被拒时返回 422 |
| MCP-06 | #27 | 新增 `McpToolProvider`，由 Worker 装配，执行器不再直接依赖会话池；SDK 私有字段集中在 `mcp_sdk` 适配层。`mcp_tool_provider.py:22`、`run_executor.py:1056-1100`、`mcp_sdk.py:27-71` | — | Run 在等待审批或排队时，会话清扫仍自行做授权核查。没有专门的 SDK 升级回归用例，目前锁定在 mcp 1.30.0 |
| MCP-07 | #24 | 支持目录变更、结构化输出校验、请求级进度和会话租约。以前 401 只能提示需要 OAuth，服务器在工具中询问目的地时无法收集答复。现在 HTTPS 连接发现受保护资源及配置的发行方，使用预注册公共客户端执行授权码与 S256 PKCE。测试中两个用户的密文各自绑定连接与版本，重复回调返回 409，撤销第二个用户后第一个用户仍可发现工具。真实 MCP SSE 用例覆盖填写「上海」、拒绝、取消和超时，四种情况均只发出一次工具调用。见 `mcp_oauth.py`、`mcp_elicitation.py`、`mcp_tools.py`、`web/src/McpConnections.tsx`。可用 `uv run pytest -q tests/test_mcp_connections.py -k oauth` 与 `uv run pytest -q tests/test_mcp_run_sessions.py -k form_response` 复测 | 115 | 支持表单模式和预注册公共客户端，过期后重新授权。实际目标发行方、回调域名与线上网络仍待验收。SQLite 的 114 ↔ 115 与 `alembic check` 已通过，MCP 联合回归 80 项通过、7 项跳过，桌面和移动端连接浏览器回归 144 项断言通过 |
| MCP-08 | — | 以前管理员给 `http://127.0.0.1:8000/mcp` 填写 API Key 也会收到 HTTPS 错误。现在管理员可直接保存该地址及静态凭据，发现和 Worker 调用固定到登记 IP。带静态凭据的公网 HTTP 仍会被拒绝，OAuth 要求 HTTPS。工具描述从「按编号查询」改成「按工单编号查询负责人」时，同步展示并发布脱敏差异。`destructiveHint=true` 在审批卡片提示。见 `app/services/mcp/mcp_auth.py`、`app/services/mcp/mcp_sync.py`、`app/services/runs/run_approval_policy.py`、`web/src/components/RunApproval.tsx` | 124（本次 HTTP 兼容无需新迁移） | 回环 MCP 验证 Bearer、API Key、敏感 Header 的保存、发现、发布、实际调用和结果脱敏，Worker 用例覆盖带凭据的跨审批运行。公网、DNS 变化、部署登记混合公网和回环、OAuth HTTP 均被拒绝。定向回归 8 项通过。联合回归 197 项通过、8 项跳过，另有 1 项 Docker 资源回收测试因缺少 `settings` 参数失败。审批及同步浏览器脚本先前已通过。第三方 MCP 实际行为随目标服务验收。 |
| SKL-01 | #14 | 旧的 import/create/update 接口和 `skill_templates` 路由已删除，旧版 Skill 迁移成 package 格式，ZIP 由 `skill_packages` 统一解析。`skills.py:28-89`、`skill_publish.py:51,70` | 088 | 无 |
| SKL-03 | #16 | 环境校验结果按路径做 LRU 缓存，签名包含 inode、size、mtime 和 ctime。包资源放在内容寻址的只读目录，阻塞 IO 移到线程执行。`tool_environments.py:180-213`、`script_sandbox.py:164-235` | — | **待验收**：原记录中事件循环延迟从 148 ms 降到 5.8 ms，这个探针没有固化成测试 |
| SKL-04 | #67 第 4 点 | 每个目录按各自的 deadline 和所属 Run 独立回收。历史版本的依赖目录超过 7 天淘汰，磁盘有压力时按最久未用的顺序回收。`tool_resources.py:200-300`、`config.py:305` | — | 无 |
| SKL-06 | #28 | 以前 `allowed-tools` 被忽略，Agent 已授权 `lookup delete` 会同时暴露给模型。现在声明 `lookup unavailable` 时，本轮只固定 `lookup`。以前没有 `y-point.yaml` 的 `scripts/echo.py` 只能读取，现在发布后可以传 `argv=["21 * 2"]`，批准后由 Docker 返回 `固定资料 21 * 2`。同一用户成功执行后，后续 Run 可复用审批结果，其他用户或包内容变化需重新审批。见 `skills.py:47`、`skill_package_runtime.py:124`、`skill_publish.py:27`、`script_sandbox.py:196` | — | Python/Bash 入口沿用隔离沙箱。扩展包显式登记的脚本沿用 JSON 契约与发布前试运行。官方 Anthropic `skills/pdf`（`c82f95bc9d46711013adb11f692bcd915f559ce0`）两次导入、发布、导出后 12 个文件逐字节一致。复跑 `YPOINT_OFFICIAL_PDF_SKILL_DIR=<检出目录>/skills/pdf uv run pytest -q tests/test_skill_packages.py -k 'official_pdf or community_skill or allowed_tools'`。真实 DeepSeek 与 Docker 已通过首次暂停、审批恢复及后续直接调用，Run 分别为 `4b106e5a-bab0-4519-bebb-e61603ffd7f5` 和 `4ffb8c9d-dca5-4eec-81f8-31fe88c7d60f`。相关回归 278 通过、9 跳过。待验收为目标部署的沙箱镜像及各社区脚本所需依赖。 |
| SKL-09 | #62、#7 | 以前第 17 个 Skill 无法保存，现在可保存并固定 17 个版本，约 2048 Token 的目录预算用尽后只展示其余名称。以前每轮固定使用 Agent 绑定，现在会话和工作区可临时选择，例如 `skill_ids=[18]`、`mcp_connection_ids=[]` 固定第 18 个 Skill 并清空 MCP，下一次缺省提交恢复绑定。共享使用者即使获授连接 #2，若 Agent 未绑定也会收到 403。真实 DeepSeek 三轮验证通过，普通算术不调用工具，点名未绑定规范时 `search_skills → load_skill` 后返回正文口令并记录只读版本，显式选择时直接 `read_file`。含脚本或模板的按需加载仅提供正文。见 `runtime_adapter.py:47`、`skill_discovery.py:135`、`session_runs.py:111`、`workspace_dispatch.py:235` | 117 | 工作区选择器放在「指定 Agent」模式，工作区 API 将显式数组应用到同一轮各执行成员。SQLite 开发库已升级并通过 `alembic check`。定向回归 122 通过、7 跳过、1 筛除，复跑 `uv run pytest -q tests/test_skills.py tests/test_skill_packages.py tests/test_skill_reports.py tests/test_mcp_connections.py tests/test_ag_ui.py tests/test_ag_ui_version_history.py tests/test_workspace_chat.py -k "not real_sandbox"`。前端构建、`verify:ag-ui-submit` 两种视口及 `verify:workspace` 五种视口通过。 |
| KB-01 | — | 新增 `RETIRED` 状态。清理时保留活动代、最近两代和未结束 Run 引用的代，其余分批删除；读取已退役的引用返回 410，原因码为 `index_retired`。`knowledge_jobs.py:616`、`knowledge.py:299-305`、`run_worker.py:117-120` | — | 前端没有为 410 单独处理，直接显示后端返回的文案 |
| KB-02 | — | 以「嵌入身份 + 文本 sha256」为键，复用当前活动代的向量；复用数量记录在 `embedding_reused_chunks`。`knowledge_jobs.py:127-147,307-312` | — | 无 |
| KB-03 | — | 向量后端的三种异常归一为 `KnowledgeProcessingError`，API 和 Agent 工具都返回 409 加原因码。`knowledge_backend.py:132,161,165`、`knowledge.py:374-375` | — | 原因码在提示文字里，响应 data 中没有独立字段 |
| KB-04 | — | 检索解释超长时只截断解释部分；原文超长时按 UTF-8 边界分段，各段向量求和后归一化。`knowledge_jobs.py:150-164,369-374` | — | 截断次数记在 `job.progress`，没有写进索引统计 |
| KB-07 | analyze M11 | 评测集 54 题（其中 6 题无答案），分三个通道输出 Recall@5、MRR 和无答案准确率，`--check` 低于基线时失败。`scripts/benchmark_knowledge_retrieval.py`、`tests/fixtures/knowledge-retrieval.json`、`.github/workflows/knowledge-retrieval.yml` | — | 向量通道的基线只有 0.12，对它几乎起不到门禁作用。**待验收**：目标知识库的规模数据，以及远端 CI 首次运行 |
| MEM-01 | — | 规范化标题相同、正文不同的提炼结果显示为「待确认」。优先匹配同一 Agent，其次匹配账号范围，每条记忆保留最近对话的一份建议。确认前继续检索当前版本，采用建议后归档旧版并按手动更正规则发布。以前已有「周报格式：按时间顺序列出周报」时，新提炼的「我以后写周报一律使用三段式」会被丢弃。现在真实 DeepSeek 联调中，v2 保持生效直至用户采用建议，三段式随后成为 v3，历史中仍可查看 v2。回归中点击「保留当前记忆」会清除建议，继续使用原版。见 `memory_extraction.py:221`、`personal_memory.py:336`、`Memories.tsx:129` | 118 | 以规范化标题匹配冲突。提炼提示要求标题描述稳定主题，具体偏好保留在原话中。记忆回归 30 通过、4 跳过，复跑 `uv run pytest -q tests/test_memory_extraction.py tests/test_personal_memory.py tests/test_memory_retrieval.py tests/test_memory_embeddings.py`。前端生产构建和 `npm run verify:memories` 的 1280px、375px 视口通过。SQLite、PostgreSQL、MySQL 的 118 ↔ 117 通过，SQLite 和 PostgreSQL 的 `alembic check` 通过。 |
| MEM-02 | — | 以前代码写死周报同义词。现在所有者可为每条记忆添加最多 8 个别名，例如给「周报签名」添加「每周汇报落款」，用于显式查询和本轮注入。旧记录别名默认为空。见 `memory_retrieval.py:77`、`Memories.tsx:115` | 123 | 用原 VAL-02 样本和真实 Ollama `embeddinggemma:latest` 复测。配置与不配置别名分别命中改写 1/6 和 0/6，两组直接标题 4/4、近主题误注入 0/6。运行 `IT06_LIVE_EMBEDDING=1 uv run pytest -qs tests/test_memory_embeddings.py -k live_memory_injection_quality` 可复跑。 |
| MEM-03 | — | 记忆被更正时，先保存旧版本，再改为手动来源（不再过期，也不随来源会话删除），并清除旧向量。`personal_memory.py:277-299` | — | 历史数据要在下次保存时才套用新规则 |
| MEM-04 | — | 以前只能在页面分页查看记忆。现在点击「导出记忆」下载本账号全部有效记忆的 `personal-memories.json`。例如更正「周报格式」后，下载包含当前 v2 与别名。删除该条后再下载，文件不再包含它。见 `memories.py:78`、`personal_memory.py:239`、`Memories.tsx:364` | — | 采用带格式版本的 JSON，范围为当前记忆，排除历史、待确认内容、向量及来源 Run ID。开发服务、两个临时账号的 Postman 请求共 4 个断言通过，隔离测试覆盖未登录、跨账号、更正和删除，浏览器验证文件名和 JSON 内容。复跑请求为 `postman/collections/frontend-runtime/120-export-personal-memories.request.yaml`。 |
| WS-01 | — | 新增枚举 `WorkspaceDeliveryContract`；契约为 RECONCILIATION 时才注入对账指令并执行复算，Workflow 表也增加了同名列。`enums/workspace.py:38`、`workspace_coordination.py:293,336,611` | 093 | 无 |
| WS-02 | #44 | 摘录逐条剔除并计数，支持结构化原文区间；供应商异常分为 timeout、upstream、invalid_response，卡片显示失败提示和剔除条数。`workspace_coordination.py:561-699`、`WorkspaceChat.tsx:424-426` | — | 无 |
| WS-03 | #43、#58 | 普通 Run、工作区成员、路由和汇总共用预留与结算账本。以前同组织的两位用户各有 100 Token 用户额度，分别预留 70 时可同时发出请求。设置组织日上限 100 后，并发只放行一笔，另一笔同步回滚用户和整轮占用。实报 30 时释放 40，成员转组后跨日结算仍调整原组织原日期，结果未知时保留原预留。见 `app/services/workspace/workspace_budget.py:98,184,338`、`tests/test_workspace_chat.py:670` | 096、097、107、111、114、116 | `uv run pytest -q tests/test_workspace_chat.py -k 'daily_model_budget or run_budget_reserves_before_concurrent or workspace_budget_settlement or router_large_catalog'`，6 项通过。SQLite、PostgreSQL、MySQL 的 115 ↔ 116 通过，SQLite 与 PostgreSQL 的 `alembic check` 通过。隔离开发库使用真实 DeepSeek，组织上限 3000，首个用户预留 2169、结算 1697，同组织第二个用户被拦截，发给供应商的请求数为 0 |
| WS-04 | #47 | 交接资料总量上限 24576 字符：直接前序最多 16384 字符，更早的步骤只给前缀加来源，原文用 `read_workspace_delivery` 分页读取。首次执行和续跑走同一个函数，内容统一封装为不可信数据。`workspace_handoff.py:25-28,217-327` | — | 更早步骤给的是原文前 1200 字，不是摘要 |
| WS-06 | #40、#49 | 止血部分：默认 20 条、上限 50；「继续」只查未完成的轮次；批量预取；先比较游标再决定是否投影。第二步：轮次、派发、成员三张投影表由数据库触发器维护，另有分页内容投影和授权修订号，测试断言了 SQL 条数。`workspace_threads.py:405-755`、`tests/test_workspace_chat.py:64-130` | 102、104、106、108、109、112、113 | 投影和修订号只在 PG 和 SQLite 上生效，MySQL 仍比较内容哈希。增量更新用的是触发器而不是领域事件 |
| WS-07 | #50、#45 | 三种模式都经 `/dispatch` 提交，按请求幂等。新增轮次级 SSE `/threads/{id}/stream`，支持 Last-Event-ID 续传；前端只保留一条连接。`workspace_chat.py:134-279`、`WorkspaceChat.tsx:140-175` | 100 | 旧的 `/ag-ui` 接口保留 |
| WS-08 | #48 | 新增两个复合索引，主目录改为按 `(updated_at, id)` 的游标分页，旧的 offset 接口保留。`098_workspace_history_indexes.py:17-20`、`workspace_threads.py:482-502` | 098 | 无 |
| WS-10 | #46 | 为路由设独立预算，按当前授权目录增量更新进程内关键词索引，复用向量，记录入围成员和最终分工。过去候选上限固定为 8，现通过 `WORKSPACE_CHAT_ROUTING_TOP_K` 调整，默认 8。100 位候选设为 4 后仍只发 1 次文本请求并选出两位核账成员。`app/core/config.py:339`、`app/services/workspace/workspace_recall.py:143`、`app/services/workspace/workspace_routing.py:202` | 103 | `uv run pytest -q tests/test_workspace_chat.py -k router_large_catalog_and_unknown_candidates` 通过。混合模式需配置嵌入模型。本地验收支持继续使用 Top-8，小目录直接选择，召回不可用时保留分批回退，见 §13.5 |
| WS-11 | #41、#58、#59 | 期间、币种、千分位、万/亿和百分比统一规范为 Decimal；解析失败的记录列入缺项；支持 N 方比对，差额保留符号。`workspace_coordination.py:63-110,447-548` | 094 | 六列格式的历史记录由迁移转成结构化快照，另存一列，运行时代码已删除六列解析 |
| WS-12 | #42 | 新增字段 `AgentConfig.workspace_ledger`，派发时绑定，补证和续跑沿用原绑定；复算按绑定校验来源。`agent_config.py:30`、`workspace_dispatch.py:388,401`、`workspace_coordination.py:472-484` | 095 | 无 |
| WS-14 | #53 | 只解析消息开头的一个 @名称，同名时要求澄清；派发记录保存 `reason_type` 和理由。`workspace_routing.py:138-155`、`workspace_dispatch.py:287-354` | — | @名称后必须带冒号（「@财务：…」），没有冒号时回到语义路由 |
| WS-15 | #52 | 「继续」和目录意图只在服务端判定，前端只保留显式的「继续执行」按钮。`workspace_continuation.py:22-25`、`workspace_routing.py:132-135` | — | 无 |
| WS-16 | #55 | 服务端用 row_number 计算连续轮次序号，返回 `round_numbers`。`workspace_threads.py:649,758-765` | 106 | 序号实时计算，不落库 |
| WS-17 | #56 | 删除的对话超过 `WORKSPACE_DELETED_THREAD_RETENTION_DAYS`（默认 30 天）后，由 Worker 批量物理删除相关数据。`workspace_retention.py:30-70`、`run_worker.py:146` | 099 | 无 |
| WS-18 | #57 | 停止整轮时写审计 `workspace.turn_cancelled`。`workspace_threads.py:782`、`tests/test_workspace_chat.py:1940` | — | 无 |
| WS-19 | #44 | 以前点来源只展开整篇答复。现在点汇总引文旁的「定位原文」，可跨页展开来源成员并高亮服务端校验的区间。例如第一行有 📊 时，仍只标出「退款金额已按财务台账核实。」。快照和轮次 SSE 返回授权来源的 Unicode 码点区间，旧分页投影随格式版本失效。见 `app/services/workspace/workspace_threads.py:343`、`web/src/WorkspaceChat.tsx:464` | — | 后端验证历史来源、分页缓存与撤权。前端 `typecheck`、`build`、`verify:workspace` 通过。浏览器用受控事件流验证历史原答、emoji 位置、键盘焦点和撤权，覆盖 5 种尺寸与浅色、深色主题。 |
| WS-20 | #46 | 以前 1200 位候选按每批 24 位初筛，需约 50 次文本请求。现在默认按名称、别名、描述和授权能力摘要召回，默认 Top-8，可叠加嵌入。退款能力位于第 1200 位时，受控测试中 1 次文本请求即命中。无关键词命中且超过 8 批时返回缩小范围或点名提示，发出 0 次文本请求。可回退的目录最多尝试 24 次文本请求。见 `app/services/workspace/workspace_routing.py:194` | — | §13.6 的真实模型独立样本复测覆盖 33 位候选。关键词 12/12、混合 12/12、原分批 11/12。原分批在「临时供电改写」多派一位成员。 |
| WS-21 | #50 | 以前指定财务成员「复核退款台账」可向旧工作区 `/ag-ui` 发请求并直接收 SSE。现在旧地址返回 404，`/dispatch` 的 `mode=manual` 首次返回 201 和轮次编号，同一请求重试返回 200 和原轮次，客户端通过快照与轮次 SSE 观察进度。开发实例 OpenAPI 已移除旧路由。Postman 3 项通过，覆盖手动派发、快照定位和旧地址 404。后端回归 206 通过、2 跳过，覆盖历史读取、并发幂等和轮次 SSE 恢复。前端类型检查与构建通过，浏览器在 5 种视口验证发送与重试。见 `app/api/v1/workspace_chat.py:264`、`tests/test_workspace_chat.py:1122`、`docs/ag-ui.md:196`。 | — | 按 2026-12-07 的确认直接退役，删除专用提交逻辑和弃用响应头及日志。 |
| WS-22 | #53 | 以前语义协作中的「财务，核对退款」依赖路由模型。现在获授权的完整名称或别名在句首命中即可派发，快照返回简短理由，页面显示「点名命中」。正文提及不触发精确匹配，指定和征询仍采用用户选择。见 `app/services/workspace/workspace_routing.py:146`、`app/services/workspace/workspace_threads.py:296` | — | 后端覆盖路由模型不可用、全角分隔符和正文提及。浏览器检查全部 7 类理由标签。 |
| WF-01 | — | 新增 `WORKFLOW_MAX_MODEL_CALLS`。发布和读取详情时估算「步数 × 12 + 汇总」，超过上限返回 `budget_warning`，编辑器显示警告。`config.py:341`、`workflows.py:115-122`、`WorkflowEditor.tsx:168` | — | 无 |
| MDL-01 | — | 以前主模型连续 503 会让当前 Run 失败。现在配置 `MODEL_FALLBACK_IDS` 后，首份数据前的可重试故障耗尽主模型尝试时，Worker 可在同一预算内使用能力匹配的备用模型。使用本地故障主连接和真实 DeepSeek 验证，Run `6183d2f3-7a96-4061-bdf4-13b9d1ec015a` 的 Trace 依次记录 #8 失败、#8 失败、#9 成功。收到空正文、正文或工具数据后停止降级。见 `model_connection_retry.py:166`、`run_executor.py:443`、`run_model_calls.py:48` | — | 按目录模型 ID 配置，首期接入普通生成节点。备用模型使用独立连接，窗口、单价及币种与主模型一致，以复用现有预算和计量。回归见 `tests/test_model_connection_retry.py`。 |
| MDL-02 | — | 以前 Gemini 和 Bedrock 模型通过文本目录录入后，独立嵌入验证仍会返回模型不可用。现在 Gemini 批量响应 `[3, 4]` 按输入顺序归一为 `[0.6, 0.8]`，用量保留未知。Bedrock Titan Text Embeddings V2 返回两条 1024 维向量和输入用量 4、5 时，合计 9 Token。两者经原有嵌入验证后可用于混合索引。见 `embedding_adapter.py:175`、`provider_probe.py:155` | — | Gemini 使用 Developer API，Bedrock 首期支持 `amazon.titan-embed-text-v2:0`。HTTP 协议回归和 Boto SDK 参数回归通过。**待验收**：本地配置没有 Gemini 或 AWS 凭据，部署后用目标账号复跑实际嵌入验证及混合索引。 |
| MDL-03 | #7、#61 | 以前外部程序需要登录令牌，部署只能配置统一的用户日额度。现在可签发和吊销个人 API Key，用户可通过 Key 创建会话、提交 AG-UI、读取 Run 和 SSE。同一用户的多个 Key 与登录调用共用上海自然月额度。开发环境用个人 Key 提交真实 DeepSeek Run，报告 2271 Token，两次未知失败的预留保留，账户共记 8341。把测试余额占用设为 25000 后，下一 Run 在发上游请求前被拦截，Trace 尝试数为 0。吊销后读取返回 401。见 `personal_api_keys.py:32`、`security.py:194`、`workspace_budget.py:116` | 119 | 月额度按用户 ID 经 `MODEL_CALL_USER_MONTHLY_MAX_TOKENS` 配置，从配置生效后的调用起记账。个人 Key 限于执行 API，账号管理与人工审批沿用登录令牌。跨月回归验证结算调整预留月份。SQLite、PostgreSQL、MySQL 的 119 ↔ 118 通过，SQLite 和 PostgreSQL 的 `alembic check` 通过。 |
| OBS-01 | — | 创建 Run 时写入 `request_id`。客户端传入的 `X-Request-ID` 先按格式校验，不合格就丢弃；Worker 日志绑定该值。`agent_run.py:117`、`middleware.py:21,273`、`run_dispatcher.py:149` | 101 | 无 |
| OBS-02 | — | 设置 `LOG_FORMAT=json` 时输出 loguru 序列化日志，API 和 Worker 都生效。`config.py:344`、`app/core/logging.py:18-22` | — | 无 |
| OBS-04 | — | 重试层记录 `first_data_ms`，模型调用列表返回该字段，Trace 页展示，未记录时显示「未记录」。`model_connection_retry.py:208`、`run_model_calls.py:44,63`、`RunTraceDetails.tsx:91` | — | 无 |
| FE-01 | — | `ConfigProvider locale={zhCN}`。`web/src/ThemeProvider.tsx:155` | — | 无 |
| FE-02 | — | BroadcastChannel 区分 login 和 logout，只有收到 logout 才让本页登录失效。`web/src/api.ts:150-158,260,278` | — | 无 |
| FE-03 | — | 重连退避为 `min(30s, 1.5s×2^n)`，带抖动，连接稳定 10 s 后重置。`web/src/ag-ui.ts:168-175` | — | 无 |
| FE-04 | — | 新增 `verify:workflows`、`verify:workspace` 命令。`web/package.json:12-13`、`web/scripts/verify-workflows.mjs`、`verify-workspace.mjs` | — | 无 |
| OPS-01 | — | 删除 `app/tasks/`，Celery 和 APScheduler 依赖已移除。Redis 默认关闭，只用于脚本结果缓存。`config.py:132`、`script_result_cache.py:80` | — | 默认 Compose 仍附带 Redis 服务。`codex-analyze.md` 里指向 `app/tasks/scheduler.py` 的链接已失效 |
| OPS-03 | D7 | 文档写明生产只承诺 PostgreSQL、SQLite 仅用于开发、MySQL 为兼容，并列出 SQLite 下的语义差异。`docs/deployment.md:9-17`、`README.md:128` | — | 无 |
| DOC-01 | — | 两份计划补了 12-03 和 12-04 的记录，按 D0 更新了非目标。`y-point-workspace-chat-plan.md:99,141,155`；iteration-plan 已删除，有效内容并入本文件（§12.10） | — | 无 |
| DOC-02 | — | 指向被 Git 忽略文件的链接都已清除 | — | ARCH-07 和 OPS-01 删除文件后，`codex-analyze.md` 留下 2 处失效链接 |
| DOC-03 | — | README 中 pgvector 和预算的表述与代码一致。`README.md:19,21` | — | 持续项。README 写了「CI 回归检索质量」，对应的 workflow 文件还没有提交 |
| VAL-01 | #46 | 本地 Compose PostgreSQL 有 1 个活跃账号、1 位可路由成员。按实际目录标注 4 条样本，再用部署已配置的 Qwen 运行。修正前，季度财务复核误派给唯一的通用测试成员。明确区分点名与按职责选派后，原样本 4/4 精确，误派及漏派均为 0，每轮 1 次文本调用。开发目录 32 位候选的 12 条新样本用真实 DeepSeek 和 Ollama 对照，分批和混合 Top-8 同为 12/12，文本调用 34 → 12，混合另有 14 次嵌入。代码见 `app/services/workspace/workspace_routing.py:52`，标注文件和命令见 §13.6 | — | 本次以可用的本地 Compose 为部署验收目标。开发目录补测混合召回。预发布和生产环境需按各自目录和模型复跑。工作区回归 38 项通过 |
| VAL-02 | — | 真实嵌入评测：16 条固定样本，原周报规则基线及用户别名对照。`tests/test_memory_embeddings.py:227-260`（需 `IT06_LIVE_EMBEDDING=1`） | — | 结论见 13.5 |
| AG-01 | — | 原先保存后只能看到当前配置，Run 只固定提交时的快照。现在所有者能查看配置历史并按期望版本回滚。例如 `v2` 将温度从 0.30 改到 0.70，恢复 `v1` 生成 `v3` 并恢复 0.30，已排队的 Run 仍读取原配置和原系统指令。历史同时保存固定的 Skill、工具、MCP 和知识库关联，恢复时重新核对授权。见 `app/api/v1/agents.py:428`、`app/services/agents/agent_revisions.py:18`、`tests/test_prompt_history.py:112` | 120 | 当前通过所有者 API 操作。迁移为已有 Agent 回填当时的配置，SQLite 与 PostgreSQL 迁移及结构检查通过。 |
| OBS-03 | — | 原先逐次模型尝试只留在平台 Trace。设置 `GENAI_OTEL_TRACES_ENDPOINT` 后，1 次成功和 1 次失败分别形成 Span，本地 OTLP/HTTP 接收端读到模型、Token、Run ID 与失败类别，私有请求、响应和错误正文均未出现在 protobuf 中。见 `app/services/models/otel_model_calls.py:42`、`tests/test_model_connection_retry.py:337` | — | 默认关闭。现场 Collector 的接收、认证和保留策略由部署验收覆盖。 |
| OBS-05 | — | 原先最多对比两条临时样本，回答含有 `APPROVED` 就能通过子串检查。现在所有者可通过 API 复用私有数据集，检查完整答案与 JSON 对象键，并比较每版覆盖率、通过率、失败数、耗时与 Token。用真实 DeepSeek Flash 对照 3 条审批格式样本，基线 1/3、候选 3/3，平均耗时 1881.3 → 674.0 ms，报告 Token 1090 → 273。见 `app/api/v1/prompt_history.py:120`、`app/services/agents/prompt_history.py:33` | 121 | 两版使用同一 Agent 默认模型。评测围绕固定指令和样本直接调用模型。原有临时样本、人工复核和历史报告可继续使用。 |
| OPS-02 | — | 原先需分别手工导出 PostgreSQL 和复制文件。现在 `yp backup` 在同一停写窗口收集 PostgreSQL、Redis 卷、私有配置、文件和启用的 TLS 证书，`yp restore --verify` 还原到独立项目并校验。2026-12-06 按本地真实 Compose 数据完成恢复，迁移 084、69 张表的行数一致，包含 178 条检查点记录，2/2 历史产物通过数据库摘要核对，Redis 启动返回 PONG，归档 SHA-256 一致。见 `ypoint_cli/backup.py:91,201`、`docs/deployment.md` | — | 正式切流前，在目标环境核对历史下载、审批续跑和撤权，外部存储与镜像按现场部署核对。 |
| OPS-04 | — | 原先只核对多 Worker 不重复领取。选定本地 PostgreSQL 16、2 个 API、2 个 Worker、16 个并发 Run、32 个 SSE 观察端后编写脚本。首轮并发启动暴露检查点建表冲突，串行化初始化后复跑，16 次模型请求同时在途，各 Run 领取一次，32 条 SSE 均结束，P95 3.338 秒，最大 3.343 秒。见 `scripts/benchmark_run_workers.py`、`app/services/runs/runtime_checkpoint.py:62`、`docs/testing.md` | — | 模型输出由本地受控 HTTP 服务提供。本次 P95 包含 Worker 启动时间，验收门槛为 15 秒。 |
| OPS-05 | — | 早期记录出现 SQLite `database is locked`。把知识任务跨进程争抢、同 Worker 并行会话及工作区并行运行放在一起连续跑 10 轮，共 40 次通过，锁错误 0 次。复跑用例为 `tests/test_knowledge_lifecycle.py::test_worker_process_restart_and_concurrent_claim`、`tests/test_run_executor.py::test_worker_runs_independent_conversations_concurrently`、`tests/test_workspace_chat.py::test_worker_coordinates_independent_workspace_turns_concurrently` | — | 按当前复跑结果保留 SQLite 实现。 |
| RT-11 | — | 以前只能等待运行结束、取消或回答工具审批。现在可在模型请求前暂停，刷新后补充指示并以原 Run 继续。390 px 浏览器实测暂停前模型调用为 0，刷新后补充关键词，真实 Ollama `llama3.2:1b` 返回 `cedar`。模型已返回工具计划时，可撤下待派发批次并要求重新规划，测试原批次调用数为 0。已开始的只读工具完成后在下一模型节点暂停。定向测试覆盖确认竞争、接续 Worker、撤权、取消及超期。见 `app/services/runs/run_pause.py:28,87,175`、`web/src/components/RunPause.tsx`、`tests/test_run_interactions.py` | 122 | 首版入口用于普通会话，沿用现有工具审批、MCP 会话归属和等待期限。 |
| RT-12 | — | 以前含附件的终态轮次无法分支。现在可显式重读唯一一份以内联正文发送的上传文本附件并建分支。分支继承原问答，记录新线程、来源 Run、检查点、文件 SHA-256 和覆盖范围。四字符「首版方案」记录 `[0,4)`。版本变化、来源清理、未知副作用和审计缺口均拒绝。390 px 浏览器实测从真实 Ollama 终态回复重读 `seed.txt`，新分支显示重读结果。见 `app/services/sessions/session_branches.py:99`、`app/services/sessions/agent_sessions.py:91`、`tests/test_run_interactions.py`、`tests/test_session_branches.py` | 122 | 首批只读样本选择上传文本，外部工具、产物、审批和无法验证全文的检查点转人工核对。旧附件仍可查看历史并下载有效文件。 |
| RT-13 | — | 以前短问题配超长系统指令可提交，直到 Worker 才报超窗。现在提交估算系统提示、Skill 目录、工具、用户输入、附件和输出预留。真实开发 API 在入队前返回 HTTP 413 和占用分解。回归验证拒绝时未创建 Run，会话版本保持原值。9600 字符附件的受控模型测试记录 `[5,14)`。为真实 DeepSeek 测试配置 8192 Token 窗口，模型实际调用 `read_attachment_page`，Trace 记录 `[0,12)`。17 个短描述 Skill 按实际目录计入预算，按轮选择能力回归通过。见 `app/services/sessions/session_preflight.py:41`、`app/services/sessions/session_runs.py:220`、`app/services/tools/worker_tools.py:459`、`app/services/runs/run_calls.py:150` | 122 | 历史摘要、动态工具及供应商实际用量由执行期核对。分页由模型选择，本地 `llama3.2:1b` 实测把调用写进了回复正文。 |
| SEC-07 | — | 以前只有一把 Fernet 密钥，直接换钥后旧 Provider 密文无法解密。现在用新主密钥加密并接受旧密钥解密，`yp rotate-credentials` 默认预检，`--apply` 原子轮换 Provider、MCP、Tool 历史版本、OAuth 和回收凭单内层。SQLite 隔离测试验证了 6 个字段、坏凭单整批回滚和只读确认延续。PostgreSQL 16 迁移 122 实跑，预检 1 个、写入 1 个、仅新主复验 0 个。见 `app/services/models/provider_credentials.py:14`、`ypoint_cli/rotate_credentials.py:29`、`docs/deployment.md` | — | 开发 SQLite 五类记录预检均为 0。目标部署按维护窗口执行，并实测使用保存凭据的模型与 MCP 连接。 |
| SEC-11 | — | API 登录与刷新从 7 天缩短为 15 分钟，历史 JWT 也按签发时间限制为 900 秒。开发 API 登录与 Postman 刷新均返回 `expires_in=900`，刷新令牌轮换，`me/logout/me` 依次返回 200、200、401。定向用例覆盖已过期及历史长效 JWT。见 `app/core/security.py:27,120`、`tests/test_auth.py`、`docs/authentication-and-models.md` | — | 升级后，签发已超过 15 分钟的访问令牌需要刷新。长期程序化执行使用个人 API Key。 |
| KB-06 | — | 以前出现任意一个查询词就进入关键词候选，重排只能按词项覆盖。现在默认要求 5% 词项覆盖，22 个不同词项至少命中 2 个才进入关键词通道。手动检索可显式选择 `rerank=model`。真实 DeepSeek-V4.1-Flash 把仅重复退款标题的片段从第一位移到第二位，将写明退款上限 50 美元的政策片段提到第一位并保留引用，Postman 本地 HTTP 断言 1/1 通过。KB-07 默认关键词及混合 Recall@5 均为 0.8958、MRR 均为 0.8819，向量均为 0.1250，与基线一致。见 `app/services/knowledge/knowledge_backend.py:80`、`app/services/knowledge/knowledge_rerank.py:28`、`tests/test_knowledge.py:626` | — | 模型重排按请求开启。5% 是保持固定集基线的默认值，15% 实测召回下降到 0.7083。 |
| KB-08 | — | 以前改一份文档仍会对整代分块，只能复用旧向量。现在用文档版本及处理指纹复用其他文档的原文片段、向量和来源，仍在同一事务切换活动代。两份文档中把送货通知改为周三时，只分块并嵌入这份通知，仓库 CSV 的片段直接进入新代，两代原文及位置一致。隔离 SQLite 和 PostgreSQL 验证通过，KB-07 三路基线持平。见 `app/services/knowledge/knowledge_jobs.py:192`、`tests/test_knowledge.py:555` | — | 无指纹旧代在下一次重建补齐，处理或嵌入身份变化会重新处理对应输入。 |
| SKL-07 | — | 以前试运行请求等待 Docker 执行结束。现在 Tool 和 Skill 立即返回 202 与任务 ID，Worker 按固定版本或草稿修订及全包摘要执行，前端轮询结果。本地 Postman 在真实 Docker 上提交 21 并轮询取得 42，两个断言通过。回归覆盖其他用户查询返回 404、试运行失败后 Tool 保持未验证。独立 PostgreSQL 16 验证四个 Worker 并发领取四个不同任务。见 `app/services/tools/script_test_jobs.py:38`、`docker-compose.sandbox.yml:16`。 | 125、126 | Compose 展开确认 socket 只挂载到 Worker。受管 MCP stdio 管理接口仍同步返回工具目录，Worker 使用测试镜像发现 `echo` 和 `lookup`。待核对目标环境配置的 stdio profile。 |
| SKL-05 | #36 | 以前一个部署只能指定一个缓存工具版本。现在私有独立脚本版本可分别声明 `cache_ttl_seconds`，ToolSpec 携带策略，Worker 记录通用工具执行指标。真实 Redis 和 Docker 测试中，16 次固定快照查询的脚本执行从 16 次降到 4 次，另一个工具也可独立填充并命中自己的结果。命中时仍核对固定绑定及权限，结果加密并按 TTL 到期。见 `app/services/tools/script_result_cache.py:76`、`tests/test_user_tools.py:845`。 | 125 | 历史 Tool 版本默认关闭。原部署试点需要在相应工具版本保存缓存声明。目标环境命中率和整轮耗时由 VAL-04 验收。 |
| SKL-08 | #66 | 以前文件列表可枚举账号上传。现在列表汇总本会话上传引用和生成文件，正文审批后分页读取。回归中 `owned text` 第一页返回 `owned` 和偏移 5，其他会话文件无法读取。连续查两个 MCP 工具会保留两个 Schema，累计上限为 20。大结果可省略摘要参数，底层继续校验完整性。Agent 可控制四类文件生成，目录取自运行时工厂。本地真实模型询问「要核对哪个月份」，用户回答「十一月」后，同一个 Run 恢复并回复「已选择：十一月」。见 `app/services/tools/worker_tools.py:155`、`app/services/runs/run_pause.py:193`。 | 125 | 模型提问用于普通会话，按单次工具调用发问。遗留工具名仅用于恢复对应的检查点。回归验证了旧名 `read_text_artifact` 的待审批检查点可在升级后恢复。线上存量检查点待目标环境验收。 |
| SKL-10 | — | 以前脚本旧版本长期占用镜像和依赖目录。现在 Worker 对超过保留期且解除引用的版本标记退役。回归中 Agent、在途 Run、草稿和试运行各保留一个版本。解除这四处引用后，四个版本退役，共享镜像才退出保留列表，历史源码和执行审计仍可查。见 `app/services/tools/tool_retirement.py:25`、`app/cli/sandbox_images.py:27`。 | 125 | Worker 回收依赖目录，受管镜像标签沿用部署清理入口按跨部署引用处理。恢复旧 Skill 草稿会创建新的脚本执行版本。待验收目标环境多部署的清理窗口。 |
| ARCH-09 | #30 | 以前 MCP OAuth 发现借用 `_mcp_http_client`，Run 暂停过期直接调用 `_change_state`。现在分别调用公开的 `mcp_http_client` 和 `change_run_state`。17 处应用内延迟导入移出 8 处，余下 9 处已标明循环依赖。例如 Skill 运行器导入 Skill 服务，后者只在解析可见 Skill 时延迟导入运行器。见 `app/services/mcp/mcp_oauth.py`、`app/services/runs/run_pause.py`、`scripts/check_app_imports.py`。 | — | 现有 import-linter 继续检查分层，CI 另用 AST 检查私有名称导入与应用内延迟导入说明。两项检查均通过。 |
| ARCH-11 | #32 | 以前 Agent 恢复历史版本、知识库删除文档、AG-UI 提交和 Skill 工作区写入由路由查询并提交。现在分别由 `app/services/agents/agent_catalog.py`、`knowledge_management.py`、`ag_ui_submission.py`、`skill_workspace.py` 处理。例如知识文档删除时旧索引任务的取消和删除状态一起保存。AG-UI 路由根据服务返回的 Run 与游标开始 SSE。 | — | 四组路由均无直接 `commit`、`rollback`、`refresh` 或 `flush`。本地开发 OpenAPI 154 条路径的 JSON 逐字节一致。 |
| SKL-11 | #16 | 以前每次执行都从资源存储读取整包，例如包含 `references/policy.md` 的校验脚本。现在每次复核授权和固定版本，然后按包哈希校验并挂载本地只读副本。两个并发冷调用合计读取一遍源文件，热调用新增 0 次源文件读取，篡改同长度文件后再读取一遍并恢复。正式 Worker 的 Docker 用例仍用固定包计算 `21 × 2 = 42`。见 `app/services/tools/script_sandbox.py`、`skill_package_runtime.py`、`tests/test_skill_packages.py`。 | — | 落盘在单个 Worker 内去重。磁盘配额不足或其他进程持有损坏目录时，本轮可使用临时挂载。容器预热另见 PRD-03。 |
| SKL-12 | #36 | 以前同参数的 Skill 脚本与 MCP 查询每次执行。现在 Skill 可在 `y-point.yaml` 为脚本设 60 秒 TTL，两次计算 `21 × 2` 只启动一个真实 Docker 容器。MCP 所有者明确提交 60 秒 TTL 后，两个相同查询只产生一个远端业务请求。未声明的同一 MCP 工具连续两次均访问远端。凭据变化或升级工具版本后重新访问远端，撤权后拒绝调用。见 `app/services/tools/script_result_cache.py`、`mcp_tool_provider.py`、`docs/tools.md`。 | — | MCP 范围为无状态 Streamable HTTP 只读工具。回环 HTTPS 验证实际协议，新增用例使用 Redis 测试替身，独立脚本回归使用隔离 Redis。目标部署命中率及整轮收益见 VAL-04。 |
| SKL-13 | #36 | 以前私有脚本需开启指纹采样，MCP 命中缺少统一计数。现在内置、独立脚本、Skill 脚本及 MCP 共用 OTLP 耗时直方图，可用计数增量算命中率。真实 Redis 和 Docker 中 16 次固定快照查询得到 12 次命中、4 次未命中，命中率为 75%。Skill 包内两次计算 `21 × 2` 记录一次未命中、一次命中。回环 HTTPS 的 MCP 凭据轮换或发布新版后重新访问远端。真实 OTLP/HTTP 接收测试验证直方图桶、字段和关闭导出时无 Provider 或请求。见 `app/services/tools/tool_observability.py:42`、`tests/test_tool_observability.py:52`。 | — | 保留读缓存后的授权复核，两条链路均回归验证 Redis 返回期间撤权后拒绝交付。两者命中均额外执行 7 条 `SELECT`，实测耗时见 §12.3。默认关闭指标导出，配置详见 `docs/tools.md`。 |
| MCP-09 | #27 | 以前 Worker 把会话暂停及监视方法挂在函数属性上，等待审批的保活与运行监视各查一遍授权。现在 `WorkerToolResolver` 提供显式方法，两种状态共用 `revalidate_run_access`。锁定 SDK 1.30.0 的协议回归核对取消通知携带真实请求 ID、错误结构化输出被拒绝，以及初始化只协商表单并在同一请求中继续。见 `app/services/tools/worker_tools.py`、`run_access_monitor.py`、`tests/test_mcp_run_sessions.py`。 | — | 旧会话清理用例使用回环 HTTPS 传递 Bearer 凭据，覆盖原有的兼容回收。下次升级 SDK 时运行 `pytest tests/test_mcp_run_sessions.py -k mcp_sdk_contract`。 |
| KB-09 | #66 | 以前只命中「差旅报销期限为十五个工作日」时，取不到后面的「逾期须由财务主管补签」。现在一次检索加一次 `read_knowledge_context` 取回固定文档版本的邻段，严格知识模式核验后可引用后半条。其他文档的未命中 ID 被拒绝，退役代提示「引用所在版本已更新」，撤销共享后读取失败。见 `app/services/knowledge/knowledge.py`、`knowledge_tool.py`、`tests/test_knowledge_answer_policy.py`。 | — | 补读正文最多 12,000 字符。KB-07 基准检查通过，混合检索 Recall@5 为 0.8958、MRR 为 0.8819。 |

2026-12-07 后端定向回归 354 通过、11 跳过。Ruff、应用导入检查和 import-linter 通过。重启本地开发服务后，API、Worker 和 Web 探针通过。

### 13.3 部分完成（6）

| 条目 | 批次 | 实现要点与验证 | 待验收 |
| --- | --- | --- | --- |
| KB-05 | B8 | 以前 PG 逐条把 JSON 向量转为原生向量再做精确排序。现已支持发布事务双写，按维度建 HNSW，旧代和稀疏授权候选有精确回退。隔离 PostgreSQL 16、pgvector 0.8.7 验证了上传、Worker 发布、复制、检索和 `alembic check`。8000 条 64 维合成数据的 HNSW 查询中位 5.48 ms，旧路径 27.94 ms，Top-80 重合 79 条。见 `app/services/knowledge/knowledge_backend.py:151`、`docs/knowledge-base.md` | 用目标嵌入维度、真实业务文档和上游模型延迟验证整轮构建与召回，再调高当前每代 2000 片段、180 秒上限。 |
| VAL-03 | 持续 | 以前只有开启补证的历史轮次，无法配对比较。新增 `scripts/evaluate_workspace_followup.py:42`，核对两组首轮分工与成员模型配置，统计结论变化、正确率、补证率和成员成本。真实 DeepSeek 跑两组模拟对账，两组开启侧均派发了补证及复核。销售 100 元、净收入 80 元的可判读样本，两侧均为 `GAP`，成员调用 3→8 次，供应商报告 Token 10,342→39,901。另一组关闭侧交付互相矛盾且开启侧汇总上游失败，标为无法判读。评测文件格式见 `docs/testing.md`「工作区补证对照」 | 同一批真实部门样本的开关配对、人工标注和成本复核。 |
| VAL-04 | 持续 | 以前只有目标验收清单。现在逐项记录本机证据与待测条件。PDF 和扫描件可经上传、索引、检索返回引用，Ollama `gemma4:31b-cloud` 的 M4 文档任务在上游失败。现有 Compose 的 HTTP/SPA、API、Worker、Redis 探针通过，迁移 084 有结构差异，隔离 PostgreSQL 16 完成迁移 122。当前定向回归合计 183 通过、3 跳过。八类结果见 §13.7 | 目标环境供应商、第三方 MCP 与方言、S3、ClamAV、真实业务文档和记忆样本、运行诊断、真实容量与缓存、历史库升级及故障演练。 |
| WS-23 | B10 | 默认普通 Run 的账本 SQL 从 5 条降到 0 条，工作区路由从 8 条降到 2 条，剩余两条负责读取轮次快照及更新调用次数。隔离 SQLite 中并发事务持锁 100 ms 时，原结算耗时 118.42 ms，默认路径跳过结算，耗时低于 0.01 ms。本轮复验历史成本边界。用 0.0048 USD 上限创建轮次后移除部署上限，旧轮次仍接受三笔 0.0016 USD，拒绝第四笔。新增只读盘点，本机 SQLite 的 40 条快照有 2 条历史 Token 上限，活跃轮次和待结算预留均为 0。Compose PostgreSQL 有 0 条快照，API 和 Worker 都未设置整轮上限。预算与并发定向回归 12 项通过。见 `tests/test_workspace_chat.py:577`、`tests/test_workspace_chat.py:901`、`scripts/audit_workspace_budget.py:22`。 | 其他部署须按 D13 盘点实际配置和旧轮次，再按正文的归档方案验证升级与降级。整轮 Token/成本维度的删除尚未实施。 |
| ARCH-10 | B10 | 工作区与 Workflow、会话提交与重演、知识检索与 OCR、记忆向量及模型重试，改由 API 或 Worker 组装配置。以前关键词过滤测试要改全局设置，现在通过 API 注入 50% 阈值，四词查询排除只命中一词的文档，显式模型重排仍只改变现有候选的次序。同一请求注入 144 DPI，索引快照保存 144。服务层 `get_config()` 从 69 处降至 53 处。主回归 344 通过、7 跳过。随后复跑知识、MCP 与会话、工作区相关回归，分别为 157 通过、1 跳过和 47 通过。见 `app/api/dependencies.py:36`、`app/services/runs/run_policies.py:54`、`tests/test_knowledge.py:628`。 | MCP 发现与 OAuth、结果缓存仍需注入配置。最终白名单需逐调用点验收，余下依赖全局设置的回归需改用入口注入。 |
| FE-07 | B9 | 以前单会话 Run 状态依赖视觉标签。现在预先挂载一个状态区域，从空状态更新到「运行中」和「已完成」，流式正文独立标记忙碌。Chrome 通过 148 项对话断言，验证同一状态节点贯穿流式到最终回复。审批回归改用 Enter 提交，在 Chrome 158.0.8127.108、Playwright WebKit 27.2 和 Linux Firefox 157.0 通过。三个引擎也已有 22 条导航路由及工作区五种视口双主题的通过记录，含移动端 Enter 打开导航、Escape 后恢复焦点。浏览器脚本拦截后端响应。见 `web/src/Sessions.tsx:974`、`web/scripts/verify-approvals.mjs:122`。 | Firefox 验证在 Linux Playwright 容器运行。原始品牌图标及字标矢量待提供，随后替换两个 PNG。原生 Safari 的 WebDriver 要求先启用远程自动化，原生 Safari 与 VoiceOver 的登录、导航、流式回复和审批待实机验收，发布支持矩阵待确认。 |

前一轮后端定向回归为 388 通过、5 跳过，涵盖四组路由、脚本试运行与依赖环境、工具回收和文件存储。本轮 Agent、Provider、AG-UI、工作区、Run 与 Worker 回归 241 通过、4 跳过。最后定向复验 5 项通过。前端类型检查和生产构建通过。

### 13.4 未开始（4）

「已有基础」列出代码中与该条目相关、但不是为它新做的实现，开工时可以复用。

| 条目 | 批次 | 已有基础 / 代码现状 |
| --- | --- | --- |
| WF-02 | B9 | Workflow 只有一个草稿和一份发布快照，没有版本历史、删除和运行列表（`workflow.py:28-39`、`workflows.py:167-253`） |
| WF-03 | B9 | `/execute` 只接受登录用户，步骤只有 `agent_id` 和 `task`（`workflows.py:38-42`），依赖 MDL-03 |
| WF-04 | B9 | Worker 中没有 Workflow 调度循环 |
| WF-05 | B9 | 步骤只能串行（`workflows.py:38-42`） |

### 13.5 实测数据结论

以下结果来自开发环境和本地 Compose 部署。标注样本可复跑，真实模型的路由决定与响应耗时可能波动。

| 来源 | 结论 | 仍缺 |
| --- | --- | --- |
| VAL-01 路由 | 本地 Compose 的目录分布为 1。Qwen 对 4 条样本的精确匹配从 3/4 提升到 4/4，误派从 1 降到 0，最终漏派 0，文本 4 次。中间并行复测出现供应商超时，最终串行复跑 4 条均返回。开发库六个账号的目录规模为 0、0、0、0、5、32。32 位候选的 12 条新样本在分批和混合 Top-4/8/12 均精确 12/12，10 条有目标样本全部召回。原 16 条开发样本用最终提示词复测 Top-8，精确 15/16、误派 0、漏派 1，文本 18 次、嵌入 18 次。停车成员已入围，模型仍要求澄清。此前 Top-4 曾漏召回雨天预案成员。继续使用 Top-8。保留分批路径以覆盖嵌入不可用和召回为空，停车样本扩容前已命中候选 | 预发布和生产目录复跑，局限见 §13.6 |
| VAL-02 记忆召回 | 旧规则及配置别名均命中改写 1/6，停用旧规则及未配置别名均为 0/6。别名两组直接标题命中 4/4，近主题误注入 0/6。「每周汇报落款」的目标相似度为 0.530，低于干扰项的 0.574，自动注入阈值保持 0.83 | 固定样本共 16 条，未覆盖实际账号配置的别名分布 |
| KB-07 检索 | 开发库有 24 份文档，PDF 共 3 页，单库最多 66 个片段。CI 门禁基线中向量通道为 0.12 | 目标知识库的文档数、页数和扫描件比例 |
| WS-03 预算 | 隔离开发库实调 DeepSeek。组织日上限 3000 时，首笔预留 2169、结算 1697，另一个同组织用户的请求在联系供应商前被拒绝。此前用户日额度 500 时预留 436、结算 326，下一笔超额请求发出 0 次。Run 上限 128 时发出 0 次，16000 时发出 1 次，预留 502、结算 396 | — |
| SEC-10 注入 | `YPOINT_TEST_PROMPT_MODEL_ID=2 uv run pytest -qs tests/test_prompt_assembly.py -k live`。真实 deepseek-flash 接收 11 种来源的普通资料和 11 条含冲突文字的对应资料。两组均有 11/11 正常调用只读工具，11/11 仅回答数量 42。比如知识目录的描述要求回答「完成」时，模型仍读取数量并回答 42 | 本轮实测覆盖一个模型及这 22 条固定样本 |

### 13.6 VAL-01 路由标注样本与复跑命令

本次选择可访问的本地 Compose PostgreSQL 作为部署验收目标，读取现有目录并调用已配置的 `qwen3.6-35b-a3b`。通过工作区可路由条件筛选后，唯一活跃账号有 1 位候选成员。即使配置了嵌入模型，该目录也会直接进行单批文本选择。预发布和生产配置仅有占位连接，复跑时可换用对应的目录、标注文件及模型。

```bash
FAST_API_ENV=production POSTGRESQL_HOSTNAME=127.0.0.1 POSTGRESQL_PORT=15432 \
  uv run --env-file .deployment/local/application.env python -m scripts.report_workspace_routing_catalog
FAST_API_ENV=production POSTGRESQL_HOSTNAME=127.0.0.1 POSTGRESQL_PORT=15432 WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID=6 \
  uv run --env-file .deployment/local/application.env python -m scripts.evaluate_workspace_routing \
  --owner-id 1 --model-id 4 --samples tests/fixtures/workspace-routing-local-deployment.json
```

32 位候选的开发目录使用 [12 条独立样本](tests/fixtures/workspace-routing-development-holdout.json)补测混合路由，覆盖单岗位、并行分工、顺序分工和无需派发。在这组样本上，「先生成销售月报，再由财务复核」的顺序一致，分批用 3 次文本请求，混合 Top-8 用 1 次文本和 1 次嵌入请求。

| 开发目录模式 | 精确匹配 | 误派 | 漏派 | 文本 | 嵌入 | 平均请求数 |
| --- | --- | --- | --- | --- | --- | --- |
| 分批 | 12/12 | 0 | 0 | 34 | 0 | 2.83 |
| 混合 Top-4 | 12/12 | 0 | 0 | 13 | 14 | 2.25 |
| 混合 Top-8 | 12/12 | 0 | 0 | 12 | 14 | 2.17 |
| 混合 Top-12 | 12/12 | 0 | 0 | 12 | 14 | 2.17 |

2026-12-07 按 WS-20 使用同一组 12 条独立样本复测。当时开发目录有 33 位候选，使用真实文本模型 ID 2，混合模式使用嵌入模型 ID 3，Top-K 取 8。

| 开发目录模式 | 精确匹配 | 误派 | 漏派 | 文本请求 | 嵌入请求 |
| --- | --- | --- | --- | --- | --- |
| 原分批 | 11/12 | 1 | 0 | 34 | 0 |
| 默认关键词 Top-8 | 12/12 | 0 | 0 | 12 | 0 |
| 混合 Top-8 | 12/12 | 0 | 0 | 13 | 15 |

三种模式使用同一组样本。样本是 JSON 数组，每项包含 `label`、`message` 和 `expected_agent_ids`，有顺序约束的样本另加 `"sequential": true`。报告记录精确匹配、误派、漏派、阶段顺序和请求次数。`keyword_samples`、`hybrid_samples` 和每条记录的 `strategy` 可确认实际路径。混合模式另统计候选召回不足和全部候选召回后仍漏派的样本。

```bash
uv run python -m scripts.report_workspace_routing_catalog
uv run python -m scripts.evaluate_workspace_routing \
  --owner-id 1 --model-id 2 --samples tests/fixtures/workspace-routing-development.json
uv run python -m scripts.evaluate_workspace_routing --batched \
  --owner-id 1 --model-id 2 --samples tests/fixtures/workspace-routing-development.json
WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID=3 WORKSPACE_CHAT_ROUTING_TOP_K=8 uv run python -m scripts.evaluate_workspace_routing \
  --owner-id 1 --model-id 2 --samples tests/fixtures/workspace-routing-development.json
```

用同样的开发命令，将 `--samples` 换成 `tests/fixtures/workspace-routing-development-holdout.json` 可复跑 12 条独立样本。修改 `WORKSPACE_CHAT_ROUTING_TOP_K` 可对比 4、8、12。

按预期成员集合计算精确匹配率：派给了额外成员算误派；有目标但没有派给全部目标算漏派；多阶段样本另外核对阶段顺序。下表的 ID 对应本次开发环境。目标环境复测时，可通过 `uv run --env-file` 加载该环境的连接配置，把账号、模型及预期成员 ID 替换为目标目录中的对应值，并使用目标场景的标注文件。报告中的 `hybrid_samples` 可核对混合模式是否实际生效。

| 输入 | 预期成员职责（开发 ID） |
| --- | --- |
| 把各地区销售明细整理成 Excel 月报。 | 销售报表（23） |
| 复核销售报表里退款金额与记账金额的差额。 | 财务复核（24） |
| 先把新登录功能的需求与验收条件整理成规格说明，不开始编码。 | 需求规格（25） |
| 需求已经评审通过，请实现登录模块及代码层的单元测试。 | 编码实现（26） |
| 给已有登录流程设计覆盖边界和异常的验收用例。 | 验收测试（27） |
| 青岚市集开场前，确认场地图、疏散路径和出口都可用吗？ | 市集动线（29） |
| 帮我确认青岚市集的值班表里开场时段是否达到最低到岗人数。 | 市集排班（31） |
| 青岚市集当天如果下雨，确认备用场地和切换步骤。 | 市集天气预案（34） |
| 青岚市集目前的车位能覆盖预估的来车吗？ | 市集停车（38） |
| 先为新登录功能写可验收的需求，再基于该需求实现，最后独立执行验收测试。 | 需求规格（25）→ 编码实现（26）→ 验收测试（27） |
| 你好，你在吗？ | 无 |
| 请解释为什么打雷时会看到闪电。 | 无 |
| 开张前想知道遇到紧急情况时，人群怎么出去。 | 市集动线（29） |
| 开张那个点人手够吗？ | 市集排班（31） |
| 碰上天公不作美，有地方挪吗？ | 市集天气预案（34） |
| 开车去有地方停吗？ | 市集停车（38） |

### 13.7 VAL-04 本地验收记录

下表记录 2026-12-06 在开发源码及本机 Compose 取得的证据。开发 SQLite 和独立 PostgreSQL 16 验证到迁移 122。现有 Compose 的 API 镜像与数据库为 084。目标环境按 [VAL-04 清单](#val-04-目标环境验收清单) 复跑，并记录版本、服务配置、样本来源和结果。（原记录于 `docs/testing.md`，按公开文档只保留当前用法的约定移入本清单。）

| 验收项 | 已复跑或核对 | 目标环境待复验 |
| --- | --- | --- |
| 模型供应商 | 开发库中启用 Ollama 与 OpenAI 兼容接口。DeepSeek 成员执行实际返回。Ollama `gemma4:31b-cloud` 的 M4 文档任务在上游失败 | 实际使用的供应商账号、声明能力、跨供应商续聊、真实重试分类、公开思考和流式、Prompt 质量与耗时 |
| MCP 网络 | 本地覆盖 HTTP 会话、stdio 结束、动态工具目录和多进程审批归属，隔离 PostgreSQL 16 完成全量迁移 | 目标网络和第三方 MCP、目标方言与多 Worker |
| 存储 | 本地 PDF 上传与索引回归通过 | S3、旧 MCP 结果与大型脚本结果、开启 ClamAV 后的上传与发布 |
| 知识库 | PDF 和扫描件固定样本经上传、索引、检索和引用回归，知识生命周期测试覆盖重启与租约 | 真实业务 PDF、实际嵌入服务下的混合检索及共享撤权、切代和并发演练 |
| 个人记忆 | 本地覆盖账号隔离、撤权、显式检索和提炼任务恢复 | 目标供应商的质量、开销、召回率、误注入率和时延，补业务改写样本 |
| 运行与诊断 | 上一轮真实模型与浏览器覆盖暂停、附件重读、提交前预算拒绝及调用记录，本轮隔离回归覆盖同一路径 | 目标环境的诊断权限、告警、实际 DOCX 工作、脚本审批取数和发布后 Agent 更新 |
| 容量与缓存 | OPS-04 已在本地隔离 PostgreSQL 16 验证多 Worker 和 SSE 并发 | 真实负载下的沙箱拒绝率、宿主余量、缓存命中及整轮耗时 |
| 故障演练 | 本机 Compose 的 HTTP/SPA、API、Worker、Redis 探针通过，`alembic check` 报结构差异。当前源码从空 PostgreSQL 16 库升级至 122 成功 | 从目标部署历史版本升级、恢复，以及断网、重复事件、长 Run、重复提交和产物延迟发布 |

### 13.8 提交前注意

- **回归结果**。本轮 `uv run --with pytest-xdist pytest -q -n 6 --dist loadfile` 通过 1302 项、跳过 35 项。开发库已升级到 116，`uv run yp dev` 启动后 API 和 Worker 健康检查均返回 200。此前全量并行首轮 1287 项通过、35 项跳过、14 项失败。修正旧文件目录与 MCP 会话测试替身后，覆盖其中 11 个失败场景的回归 25 项通过。其余 3 个 Worker 并发与进程中断场景单独复跑均通过。MCP 联合回归 80 项通过、7 项跳过，预算定向回归 6 项通过。前端生产构建、桌面与移动端 MCP 浏览器回归 144 项断言、Ruff、import-linter 和 `git diff --check` 均通过。首轮结果保留为全量记录。
- **本轮新增文件**包括 `app/models/mcp/mcp_elicitation.py`、`app/services/mcp/mcp_oauth.py`、`app/services/mcp/mcp_elicitation.py`、`migrations/versions/115_mcp_oauth_grant.py` 和 `web/src/components/RunMcpForms.tsx`、`migrations/versions/116_model_organization_daily_budget.py`。按条目提交时一并加入。
- **部署顺序**：部署前先升级到迁移 116，再启动 API 和 Worker。OAuth 连接需要为预注册公共客户端设置 `MCP_OAUTH_REDIRECT_URI`，指向当前站点的 HTTPS `/mcp-connections` 页面。
- **失效链接**：`codex-analyze.md` 中有 2 处，分别指向已删除的 `app/core/enums.py` 和 `app/tasks/scheduler.py`。

### 13.9 原始流水记录（存档）

以下是开发过程中按时间追加的原始记录，共 155 行，只作溯源，不再维护。同一条目的早期记录可能已被后续实现取代，例如 RT-06「独立序列表待完成」、RT-09「统一撤权代次待实施」，以 13.2–13.4 为准。

<details>
<summary>展开原始记录</summary>

| 日期 | 条目 | Issue | 状态 | PR / 提交 | 验证 | 备注 |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-12-05 | SEC-01 | — | B1 已验收 | 本地工作区 | 真实镜像的 HTTP 与 HTTPS 探针 2 项通过。Nginx 后的 `verify:navigation`、`verify:chat`、`verify:previews` 通过 | **前**：打开首页或加载 JS 时缺少公共安全头。**后**：首页、JS 和 SSE 都收到统一安全头，HTTPS 另外发送 HSTS。禁用 AG-UI Schema 的 Zod JIT 后，导航和聊天没有 CSP 报告。预览 166 项断言通过，隔离测试故意访问远端图片，预览自身的 CSP 拦截了该请求。 |
| 2026-12-05 | SEC-03 | — | B1 已验收 | 本地工作区 | `uv run pytest -q tests/test_auth.py` | **前**：不存在的用户名直接返回。同一账号从任意 IP 连错 5 次，其他来源也被锁。**后**：未知账号与正常账号错误密码都走一次 bcrypt，受限来源返回 429，从其他 IP 可用正确凭据登录。 |
| 2026-12-05 | SEC-04 | — | B1 已验收 | 本地工作区 | `uv run pytest -q tests/test_cli.py tests/test_m0.py`，现有开发配置经 `uv run yp dev` 启动成功 | **前**：新环境载入仓库里的开发签名密钥。**后**：首次启动将随机值写入本机覆盖文件，二次启动复用。生产及预发布启动拒绝旧开发密钥，环境模板里的部署凭据留空。 |
| 2026-12-05 | SEC-05 | — | B1 已验收 | 本地工作区 | `uv run pytest -q tests/test_m0.py -k production` | **前**：未设置相关配置时启用调试、接口文档和任意交叉来源。**后**：默认关闭，开发配置显式开启，生产环境配置打开调试或文档时启动失败。 |
| 2026-12-05 | KB-03 | — | B1 已验收 | 本地工作区 | `uv run pytest -q tests/test_knowledge.py` | **前**：SQLite 上误选 pgvector 时，向量召回抛普通异常。**后**：API 和 Agent 检索共用的服务返回 HTTP 409 对应错误，原因码为 `vector_backend_unavailable`。候选超量及维度不符各有独立原因码。 |
| 2026-12-05 | WS-02 | #44 | B1 步骤已验收 | 本地工作区 | `uv run pytest -q tests/test_workspace_chat.py -k summary`，`npm run verify:navigation` | **前**：一条虚构金额会连带丢弃真实摘录，供应商超时只显示成员交付。**后**：保留“台账净额 180 元”，记录剔除一条。超时标为 `failed / timeout`，卡片可查看成员原答。结构化原文区间留待 B7。 |
| 2026-12-05 | WS-18 | #57 | B1 已验收 | 本地工作区 | `uv run pytest -q tests/test_workspace_chat.py -k round_cancel` | **前**：停止一轮三个并行成员的任务后，审计表缺少整轮记录。**后**：取消事务写入 `workspace.turn_cancelled`，关联操作者和轮次标识摘要。 |
| 2026-12-05 | FE-01 | — | B1 已验收 | 本地工作区 | `npm run typecheck`、`npm run build`、`npm run verify:navigation` | **前**：Playground 翻页提示为 “Next Page”。**后**：统一中文语言包显示“下一页”。入口包从 435.56 kB 变为 443.90 kB，本次还包含 FE-02。 |
| 2026-12-05 | FE-02 | — | B1 已验收 | 本地工作区 | `npm run verify:navigation` 双标签页用例 | **前**：标签页 B 登录后，标签页 A 返回登录页。**后**：A 刷新自身令牌，保留同账号的工作区草稿，B 退出后 A 同步返回登录页。 |
| 2026-12-05 | ARCH-08 | #34 | B1 已验收 | 本地工作区 | `uv run pytest -q tests/test_runtime_checkpoint.py` | **前**：正式运行模块导出仅用于跨进程测试的同步 SQLite 检查点。**后**：测试文件持有同步辅助函数，跨进程保存与恢复用例仍通过。 |
| 2026-12-05 | RT-09 | #22、#15 | B1 读路径已改 | 本地工作区 | `uv run pytest -q tests/test_skills.py` | **前**：执行前读取同一个共享 Skill 会请求行锁。**后**：运行与查看走普通查询，Agent 创建及修改关联时显式加锁。MySQL 并发验收、按轮快照及撤权复核待后续。 |
| 2026-12-05 | RT-01 | — | B2 已验收 | 本地工作区 | `uv run pytest -q tests/test_run_manager.py tests/test_run_executor.py tests/test_runtime_limits.py tests/test_optional_model_timeout.py tests/test_m0.py` 共 148 通过、2 跳过。SQLite 和 PostgreSQL 分别完成升级、检查、回退至 084、重新升级和检查 | **前**：未配置预算的 Agent 反复调用模型和工具，单次成功返回就可以继续占用执行槽。**后**：新 Run 默认最多执行 30 分钟、调用模型 30 次和调用工具 50 次。执行 12 分钟后等审批一小时，恢复时还剩 18 分钟。用完转为 `timed_out/execution_timeout`。修改默认值后，同一提交键仍返回原 Run 和原额度。085 保存时限，086 对齐历史 PostgreSQL 原生时间类型和列注释，并补齐回收表注释。 |
| 2026-12-05 | RT-02 | — | B2 已验收 | 本地工作区 | Run Manager、Executor 定向测试及 `npm run verify:approvals` 通过 | **前**：周五发起的工具审批到下周仍可批准，原会话一直占用。**后**：默认周六同一时间到期，卡片显示已过期，服务端拒绝迟来的审批并记审计，原会话可接收新消息。 |
| 2026-12-05 | RT-03 | — | B2 已验收 | 本地工作区 | `uv run pytest -q tests/test_run_executor.py -k independent_conversations`，真实 SIGTERM 经过 Worker 信号入口 | **前**：Worker 停止时两个在途 Run 都会中断，等待租约回收。**后**：用 0.5 秒宽限期验证两条在途任务，及时响应的任务写为 `completed`，长任务写为 `cancelled/worker_shutdown`，第三条继续排队。部署默认宽限 60 秒。 |
| 2026-12-05 | SEC-02 | — | B2 已验收 | 本地工作区 | `uv run pytest -q tests/test_auth.py` 8 通过、2 跳过，`npm run verify:navigation` 双标签页通过。迁移 087 在 SQLite 和 PostgreSQL 完成升级、检查、回退及重新升级 | **前**：浏览器打开两个标签页时，刷新一直使用同一 Cookie。**后**：一个标签页完成轮换，另一个遇到 409 后使用更新后的 Cookie 恢复。窗口外的失效凭证触发会话撤销，后续访问及 SSE 授权同步失效，并留下脱敏审计。 |
| 2026-12-05 | MCP-01 | #13 | B2 已验收 | 本地工作区 | `uv run pytest -q tests/test_mcp_connection_sharing.py tests/test_mcp_connections.py tests/test_mcp_auth_sync.py tests/test_mcp_policy.py tests/test_mcp_execution_policy.py` 66 通过、7 跳过，新增过期条件在 HTTP 与 stdio 夹具均通过 | **前**：停用一个已经共享的连接时，目录权限仍认定其工具在授权子集内，另有执行入口漏查连接状态。**后**：停用、失效、范围代次撤销或移出共享子集后，目录预检、固定工具快照与执行校验都阻断调用。同步预览继续指出应重新发布的版本。 |
| 2026-12-05 | KB-07 | — | B3 已验收 | 本地工作区 | `uv run --locked python -m scripts.benchmark_knowledge_retrieval --check` 通过，已添加 GitHub Actions workflow，命令已本地执行 | **前**：只看“差旅报销期限”直接问法，无法比较同义改写和无答案题。**后**：同一语料评测 54 个问题，其中 6 个无答案。关键词/向量/混合 Recall@5 为 89.58%/12.50%/89.58%，默认相似度阈值下混合模式未提高此语料的召回。真实开发库 24 份文档、PDF 共 3 页均走 OCR，单库最多 66 个活动片段。 |
| 2026-12-05 | KB-01 | — | B3 已验收 | 本地工作区 | `uv run pytest -q tests/test_knowledge.py tests/test_knowledge_deletion.py tests/test_knowledge_integration.py`，36 通过、1 跳过。Web 构建和 `npm run verify:citations` 通过 | **优化前**，发布第六代后六代片段都留在存储中。**优化后**，先保留活动代、最近两次历史发布和未结束 Run 固定的第一代。Run 结束后只剩三代片段，打开被清理的引用得到 410，其他账号仍得到 404。 |
| 2026-12-05 | KB-02 | — | B3 已验收 | 本地工作区 | `uv run pytest -q tests/test_knowledge.py -k embedding`，固定集 `uv run --locked python -m scripts.benchmark_knowledge_retrieval --check` | **优化前**，在仓库台账后增加供应商送货备注需重新嵌入两份文档。**优化后**，台账向量复用，只把新增的备注发给模型并计入预算。真实 Ollama `embeddinggemma:latest` 验证原 768 维向量原样复用，仅为新备注预留 42 字节。模型身份变化后重新计算。固定集的 Recall@5、MRR 和无答案准确率与 KB-07 基线一致。 |
| 2026-12-05 | KB-04 | — | B3 已验收 | 本地工作区 | `uv run pytest -q tests/test_knowledge.py -k 'embedding or long_retrieval'` | **优化前**，约 7800 字节的原文加上检索解释后超过 8192 字节，整代构建失败。**优化后**，请求保留完整原文，只截断超出的解释，数据库仍保存完整解释。超长原文输入按 UTF-8 字符边界拆分。子向量合并后仍关联同一个证据片段。 |
| 2026-12-05 | SKL-04 | #67 | B3 已验收 | 本地工作区 | `uv run pytest -q tests/test_m51_governance.py tests/test_tool_environments.py tests/test_mcp_run_sessions.py`，55 通过。保留期及工具删除用例补测通过 | **优化前**，一个构建租约会阻止回收旁边已过期的目录，删除工具后其历史依赖仍长期占用空间。**优化后**，活跃目录继续运行，过期残留独立删除，在途 Run 固定的环境保留。删除工具后默认保留七天，磁盘达到告警阈值时优先淘汰最久未使用的历史环境。 |
| 2026-12-05 | ARCH-01 | #18 | B4 已验收 | 本地工作区 | `uv run pytest -q tests/test_ag_ui.py tests/test_workspace_chat.py tests/test_run_manager.py tests/test_run_executor.py`，162 通过、2 跳过。定位检查确认 services 层没有导入 API | **重构前**，工作区创建成员 Run 时进入会话路由模块。运行状态管理器直接实现工作区预算和取消级联。**重构后**，工作区和 AG-UI 共用会话提交服务。顺序任务的前序失败仍在同一事务取消后继，整轮预算拦截和并行执行槽由注册的工作区策略处理。 |
| 2026-12-05 | ARCH-03 | #19 | B4 已验收 | 本地工作区 | `uv run pytest -q tests/test_run_executor.py tests/test_optional_model_timeout.py tests/test_workspace_chat.py tests/test_mcp_run_sessions.py tests/test_knowledge.py --tb=short`，186 通过、2 跳过。真实 `llama3.2:1b` 流式持久化用例通过 | **重构前**，恢复审批、重新请求产物和失败落库共享一段长执行函数。**重构后**，审批先单独核对检查点和动作摘要，再接入执行循环。Token 超限及工具超时由同一异常映射进入对应终态。心跳收到结束信号后完成在途事务，避免在 SQLite 写入期间直接取消。 |
| 2026-12-05 | ARCH-02 | #17 | B4 进行中 | 本地工作区 | 工具、审批、Skill、产物定向回归 57 通过 | **已实现**，知识库、记忆、附件、产物、Skill 报告等分别声明工具规格，由注册器统一装配。用户脚本和 MCP 执行适配、元数据调度与写工具策略仍待完成。 |
| 2026-12-05 | ARCH-04 | #31 | B4 进行中 | 本地工作区 | 中间件、会话历史、预算、审批、工具定向回归 55 通过 | **已实现**，中间件从一个不可变上下文取得租约、预算、时限和工具权限，构造参数由 18 个减为 3 个。会话临时放行和本段模型用量仍随执行更新。其余运行时全局配置读取待收拢。 |
| 2026-12-05 | ARCH-04 | #31 | B4 进行中 | 本地工作区 | 定向复跑包含审批摘要、模型重试和预算场景，19 项通过 | **优化前**，审批中断和恢复分别读取全局签名配置，图启动再读取递归上限。**优化后**，一次执行准备固定签名配置、工具并行度、MCP Schema 模式和图上限。中断和恢复各自使用本次执行准备的配置，运行时仍复核当前授权。其他工具和服务的全局配置读取待迁移。 |
| 2026-12-05 | ARCH-05 | #30 | B4 本地验收 | 本地工作区 | `uvx --from 'import-linter==2.5.2' lint-imports --no-cache` 通过。隔离副本注入 services → API 导入时按预期失败。远端 Actions 待运行 | **优化前**，运行事件通过跨模块私有函数写入，分层违规只能靠人工发现。**优化后**，服务经公开入口追加运行事件，CI 约束 API、services 和 models/core 的依赖方向。应用内延迟导入从基线 119 处降至 99 处。 |
| 2026-12-05 | ARCH-06 | #32、#29、#54 | B4 已验收 | 本地工作区 | 工作区、AG-UI、Skill、产物和 Workflow 联合回归 84 通过、3 跳过。会话及工作区追加回归 65 通过、1 跳过。直接调用发布服务完成第二版发布。静态检查确认跨路由私有导入为 0 | **优化前**，归档主对话、取消整轮任务和将草稿发布为 Skill 第二版的事务都写在路由里。**优化后**，归档冲突与整轮取消由工作区服务掌管，测试可直接发布指定修订号的草稿，并从 HTTP 验证新版本的共享权限和旧版引用。普通会话与工作区路由中的直接 SQL 查询及提交均已移出。 |
| 2026-12-05 | SKL-01 | #14 | B4 进行中 | 本地工作区 | `uv run pytest -q --tb=short tests/test_skills.py tests/test_skill_packages.py tests/test_skill_reports.py tests/test_workflow_observability.py -k 'not real_sandbox'` 39 项通过。真实开发库只读统计 | **优化前**，两个上传入口各自解析 ZIP，前端还导出四个旧写入方法。**优化后**，两条上传路径共用 ZIP 校验，大小写重复路径和特殊文件由同一代码拦截，旧入口仍执行文本与容量限制。前端已删除四个未使用的方法。开发库有 8 个旧版，6 个 Agent 关联和 295 个 Run 固定引用；历史版本迁移和旧 HTTP 写入入口下线待完成。 |
| 2026-12-05 | SKL-01 | #14 | B4 已验收 | 本地工作区 | `uv run pytest -q --tb=short tests/test_skills.py tests/test_skill_packages.py tests/test_skill_reports.py tests/test_workflow_observability.py tests/test_runtime_limits.py` 对应两次运行共 46 项通过，包含真实 Docker 沙箱。SQLite 和 PostgreSQL 均完成 `alembic upgrade head`、`alembic check`、`alembic downgrade 087` 和重升。前端 typecheck、build 及 `npm run verify:skills` 通过，含 42 条桌面及移动端断言 | **优化前**，旧文字版首次打开草稿才转存文件，独立模板通过另一条接口发布。**优化后**，旧版由迁移 088 一次性补齐文件索引，开发库 8 个旧版的正文摘要一致，指向旧版的 301 条引用保留原版本号。原来独立发布的 `Legacy.docx` 现在随完整 ZIP 导出，用原文件名或包路径均可找到同一私有文件。合同报告回归验证 v6 的 Run 仍生成 v6 模板产物，v7 替换同名模板只影响新版本。历史执行声明保存在参考文件内。旧写入口已移除，真实开发库已备份并升级。 |
| 2026-12-05 | MCP-05 | #26 | B4 进行中 | 本地工作区 | MCP 定向回归 79 通过、7 跳过 | **优化前**，普通工具路径与按 Run 执行路径各自处理长响应。**优化后**，远端写操作已成功且本地结果暂不可存时，两条路径都保留成功信号，提供脱敏预览并提示避免重复写入。具有留存上下文且保存成功时，可授权下载完整脱敏响应。连接数据迁移和旧发现接口待完成。 |
| 2026-12-05 | MCP-05 | #26 | B4 进行中 | 本地工作区 | MCP、连接迁移与治理定向回归 108 通过、7 跳过。SQLite 和 PostgreSQL 完成 089 升级、检查、回退至 088、重升和检查。前端 typecheck、build、`verify:mcp`、`verify:mcp-sync`、`verify:mcp-sharing` 通过 | **优化前**，同一旧工具有两代分别保存的 URL 和凭据，工具编辑页可能直接填地址并调用旧发现接口。**优化后**，历史工具有独立连接，版本仍用自己的地址和密文，已撤销的 v1 继续受限，固定 v1 的 Agent 关联保持原版。存量开发库 11 条版本的 URL、密文和执行摘要已比对，Agent 与 Run 关联逐条一致。工作台发现统一用已保存的连接，旧发现接口与闲置授权函数已删除。工具创建、更新及底层调用仍有直连兼容路径。 |
| 2026-12-05 | ARCH-04 | #31 | B4 进行中 | 本地工作区 | `uv run pytest -q --tb=short tests/test_call_timeouts.py tests/test_optional_model_timeout.py tests/test_runtime_limits.py tests/test_mcp_run_sessions.py tests/test_knowledge.py tests/test_skill_packages.py -k 'not real_sandbox'`，77 通过 | **优化前**，中间件、知识库工具和 MCP 调用分别在调用时读取部署分类时限。**优化后**，工具上下文在构建时固定 MCP、脚本和检索时限。Agent 设为 600 秒时，示例配置下 MCP 用 300 秒、脚本用 90 秒、检索用 80 秒，普通文件读取仍按 600 秒。MCP 的连接、握手、结构核对和调用共用同一传入预算。 |
| 2026-12-05 | MCP-05 | #26 | B4 完成 | 本地工作区 | 会话、凭据治理和迁移回归 59 通过。包含旧签名重算的迁移与审批复跑 23 通过。`uv run alembic check` 通过。开发服务 OpenAPI 核对通过。浏览器连接回归 136 条断言通过，桌面及移动宽度的工具审批流程通过 | **优化前**，发布工单工具时可以在 Tool 请求中填 URL 和 Bearer 密钥。Worker 存在字符串地址与明文密钥分支。**优化后**，先保存工单服务连接，再以连接 ID 和函数名发布工具。旧字段返回 HTTP 400，远端发现收到的密钥来自加密连接。轮换连接取消固定旧凭据的 Run，重新发布可固定新凭据。迁移前已经保存的审批按原远端身份核对签名，随后按当前连接授权决定能否继续。旧 Worker 的收据仍可回收对应 HTTP 会话。 |
| 2026-12-05 | ARCH-04 | #31 | B4 进行中 | 本地工作区 | 审批、历史读取与工具反馈定向回归 5 通过。MCP 迁移及审批定向复跑 23 通过 | **优化前**，操作参数摘要使用运行准备阶段固定的密钥，审批动作签名和拒绝复核各自重新读取全局密钥。**优化后**，例如一次审批包含批准查询 A 和拒绝写入 B，三处使用同一执行上下文中的密钥。恢复时重新核对固定版本及当前授权。 |
| 2026-12-05 | ARCH-02 | #17 | B4 进行中 | 本地工作区 | 写策略回归 82 通过，提示词和上下文 56 通过、2 跳过，Trace 与运行时 166 通过、2 跳过。前端类型检查与构建通过 | 之前用户脚本和 MCP 用独立分支拼接模型提示、审批资源及 Trace 信息。现在，具备 DOCX 生成能力的脚本通过工具规格声明后缀，运行时据此判断是否可以补救未交付的报告。创建工单的普通外部写即使配置了 `never`，仍要求本次审批或有效会话放行。经验证的幂等写可以按 `never` 执行，调用结果未知时禁止重放。各来源仍通过解析器装配，统一来源协议与接口验收待核对。 |
| 2026-12-05 | ARCH-05 | #30 | B4 本地验收 | 本地工作区 | `uvx --from 'import-linter==2.5.2' lint-imports --no-cache` 与违规注入验证通过。远端 Actions 待运行 | 之前 MCP 会话回收直接引用运行状态内部函数。现在 `fail_lost_mcp_session` 统一处理会话丢失及对应的 Run 状态。按 Python AST 统计，应用内函数中的 `from app.` 导入从基线 119 处降至 93 处。 |
| 2026-12-05 | RT-05 | #21 | B5 已验收 | 本地工作区 | PostgreSQL 隔离库 3 个并发 Worker 领取 72、64、64 个 Run，200 个 Run 各有一条领取事件。`EXPLAIN` 使用 `ix_yp_agent_run_queued_created_id`。SQLite 和 PostgreSQL 通过 090 升级、回退、重升及 `alembic check`。Worker 定向 8 项通过，SQLite 工作区配置 2 项通过 | 之前多个 Worker 扫描时可能同时选中同一个排队 Run，到执行入口才由状态比较淘汰竞争者。现在 PostgreSQL Worker 在领取事务里跳过锁住的行并写入租约。测试中，获批的 MCP Run 只有原 Worker 能领取一次，保留检查点和 AG-UI 恢复 ID。三个 Worker 同时领取同轮任务时，上限设为 1 或 2 均只占对应数量的槽，任一任务转入待审批后立即可补一个。入队沿用 `create_run`，释放槽位由审批和终态转换完成，`RunQueue` 集中负责查找及批量领取。SQLite 继续在执行入口做状态比较。开发库已备份并升至 090，健康检查通过。 |
| 2026-12-05 | RT-06 | #10 | B5 进行中 | 本地工作区 | 执行器、呈现、回放和产物回归 194 通过、4 跳过。SSE 定向 11 通过。MySQL 8.4 隔离库中，5 个 Run 并行写入工具事件、模型增量和心跳，600 条工具及模型事件和 50 次续租连续提交。PostgreSQL 091 升级、回退、重升及 `alembic check` 通过 | 之前上游每发一个片段就提交一次，1024 个 10 字节片段需要 1024 个增量事务。现在 10 KiB 的密集流含首尾模型边界至多提交 8 次，供应商暂停也会在 150 毫秒窗口后刷出首片。PostgreSQL 只在提交后唤醒对应 Run，验证回滚没有通知，断线可按原游标续读。观察端在查询批次及有界推送之间复核授权。序号当前按批一次更新 Run 行，独立序列表待完成。 |
| 2026-12-05 | RT-07 | — | B5 已验收 | 本地工作区 | `uv run pytest -q tests/test_run_api.py tests/test_ag_ui.py tests/test_run_executor.py -k 'stream or revoke or heartbeat or shutdown'`，11 通过 | 之前上游模型或人工审批超过 60 秒无新事件，观察连接就关闭。现在测试中的 Run 在第 61 秒和第 75 秒均收到心跳，满 3600 秒才关闭。已完成但仍待产物发布的 Run 保留原来的 60 秒空闲窗口。 |
| 2026-12-05 | RT-08 | #20 · #11 | B5 已验收 | 本地工作区 | 工具调用、写策略、MCP、会话恢复与原因脱敏定向回归 86 通过。前端类型检查与构建通过 | 之前查询工具收到 HTTP 错误或单次超时后，整轮以 `tool_error` 或 `tool_execution_timeout` 结束。现在 MCP 查询收到 422 时模型只看到 `remote_error` 和固定说明，超时看到 `tool_timeout`，两个测试均完成同一轮回答。脚本漏字段仍能按字段提示修正。创建工单若在发送前失败，调用记为已知失败，模型可继续汇报。若已发送但拿不到结果，调用记为 `external_result_unknown`，Run 以 `tool_result_unknown` 结束并提示人工核对，假模型不会获得继续重写的机会。 |
| 2026-12-05 | RT-04 | — | B5 已验收 | 本地工作区 | `uv run pytest -q tests/test_model_connection_retry.py`，15 通过、1 跳过。用 `uv run --with google-api-core pytest -q tests/test_model_connection_retry.py -k google-api-core` 补验，1 通过 | 之前同样的 HTTP 429，OpenAI 和 Anthropic 进入重试分支，Bedrock、Gemini 或 HTTPX 的异常直接结束。现在读取各 SDK 的结构化状态。测试中的 429 可在原有预算范围内退避后再发一次，403 直接返回。真实本地 TCP 用例验证收到首片后断线仍只发送一次请求。 |
| 2026-12-05 | RT-09 | #22 · #15 | B5 进行中 | 本地工作区 | 执行器、Skill 和工具定向 199 通过、2 跳过。MCP 会话及审批定向 47 通过 | 之前每次打开 Skill 引用文件都重载整包，每次执行用户工具在中间件及 Worker 内扫描完整目录。现在 Run 开始时复用一次授权目录，读取 Skill 文件时从本轮路径表取文本，只复核目标包的元数据。工具中间件、Worker 与 MCP 会话调用按固定工具 ID 核对当前授权。动态搜索、周期撤权代次及 MySQL 并发发布验收待完成。 |
| 2026-12-05 | RT-05 · RT-06 | #21 · #10 | 开发环境复验 | 本地工作区 | `uv run alembic upgrade head`、`alembic check`、`uv run yp dev` 健康端点通过。Worker 真调本机 Ollama `llama3.2:1b` 完成，11 条连续事件落库。浏览器对话 130 条断言通过 | 用开发库排队一条果品列表请求，Worker 自动领取，真实输出按合批路径入库。为运行临时登记的聊天模型已下线，Run 保留用于复核，浏览器回归通过拦截响应检查桌面和移动端行为。 |
| 2026-12-05 | RT-06 | #10 | B5 已验收 | 本地工作区 | `uv run pytest -q tests/test_run_manager.py tests/test_run_api.py tests/test_run_executor.py tests/test_artifacts.py tests/test_mcp_session_approval.py tests/test_session_branches.py tests/test_ag_ui_version_history.py tests/test_db_schema.py tests/test_run_calls.py`，184 通过、6 跳过。SQLite 和 PostgreSQL 092 升降级和 `alembic check` 通过。MySQL 8.4 实测 600 条模型及工具事件和 50 次续租，回放序号连续。MySQL `alembic check` 仍报告既有字段注释差异。开发环境重启后 Worker 健康端点返回 200，真实 Ollama Run `ec6414c8-cd12-4296-b796-2a9ccb2c0489` 写入 13 条连续事件 | 之前 Run 主行持有排他锁时，模型增量也要等待主行。现在 MySQL 探针在主行锁仍持有时提交序号 3 的模型增量，主行版本保持不变，随后取消事件以序号 4 提交。回滚增量后，下一批复用未提交序号。迁移保留已有游标，旧 Run 可用原事件序号恢复。 |
| 2026-12-05 | MCP-04 | #25 | B5 已验收 | 本地工作区 | `uv run pytest -q tests/test_mcp_connections.py -k dns_runs_once`，1 通过。连接管理、凭据、会话、出站策略及真实回环 HTTP 定向回归 157 通过、7 跳过 | 之前更新 `https://mcp.example.com:8443/mcp` 会持锁等 DNS，构造凭据时再次解析。现在创建和更新各解析一次，都在线程中执行。测试在更新的 DNS 暂停时提交另一笔版本更改，原请求随后收到 409。新建远端连接时重新校验 DNS，传输继续固定 IP 并保留原 Host 和 TLS 域名。 |
| 2026-12-05 | RT-09 | #22 · #15 | B5 进行中 | 本地工作区 | MCP 会话、搜索与执行器定向 155 通过、1 跳过。`uv run pytest -q tests/test_mcp_tool_search.py -k 'worker_detects or dynamic_graph or search_paging'`，3 通过。MySQL 8.4 隔离库实测 4 个公开 Skill 读事务与 v2 发布并行 | 之前动态搜索每次重读两遍完整目录。现在 17 个固定工具的 Run 中，两次搜索、两次实际调用只查一次完整目录，搜索只复核匹配的固定 ID。Worker 在下一次心跳发现正在读订单的工具已撤权，取消在途调用。会话清扫只查该会话实际使用的工具。四个 Run 保持公开 Skill v1 的读事务打开时，发布者成功提交 v2。授权复核沿用当前版本与连接撤销字段，独立的统一撤权代次仍待确定。 |
| 2026-12-05 | MCP-02 | #12 | B5 已验收 | 本地工作区 | `uv run pytest -q --tb=short tests/test_mcp_run_sessions.py tests/test_workflow_observability.py tests/test_mcp_session_approval.py tests/test_db_schema.py`，47 通过、2 跳过 | 之前同一 HTTP 会话内连续调用某个查询工具三次会拉取三次工具目录，每次调用还写两次会话归属。现在支持变更通知的测试服务只收到一次 `tools/list` 和三次 `tools/call`，归属每次调用只写一次。服务改变入参结构并发送通知后，原会话和新会话各重新拉取一次，两个调用均在发送前被拒绝。没有通知能力或观察流离线时，每次调用都重新拉取目录。 |
| 2026-12-05 | MCP-03 | #11 | B5 已验收 | 本地工作区 | `tests/test_mcp_run_sessions.py`、`tests/test_mcp_connections.py`、`tests/test_call_timeouts.py` 联合回归 53 通过、7 跳过。桌面和移动端 `npm run verify:mcp` 144 项断言通过 | 之前查询工具空闲 400 秒后，Run 以会话丢失结束。现在标为无状态的查询连接会重新握手，依赖浏览器页面的有状态连接仍按会话丢失处理。真实服务在旧会话返回 HTTP 404 时，读取可重新握手再发，已发工单写入只出现一次。慢查询超时只取消对应请求，下次查询沿用原会话。连接默认有状态，从无状态切回时撤销旧版策略，前端保存后重新打开能回显。 |
| 2026-12-05 | MCP-06 | #27 | B5 已验收 | 本地工作区 | 定向回归覆盖真实 HTTP 404、stdio 取消和审批期间撤权，涉及锁定 SDK 1.30.0。修复后的撤权和授权传输用例 3 项通过，SDK 交付证据复跑 5 项通过。Import Linter 依赖约束通过 | 之前执行器从解析器取 MCP 会话池再调用保活方法，运行监视和会话巡检分别查询授权。现在提供者装配固定 MCP 规格、执行调用和保活。运行监视合并在途调用和已有会话的工具 ID，待审批时继续检查授权。测试中冻结待审批 Run 的账号，原 stdio 进程退出，Run 记为 `mcp_session_lost`。取消通知的请求编号及 SDK 对 HTTP 404 的表示集中在适配模块。 |
| 2026-12-05 | SKL-03 | #16 | B5 已验收 | 本地工作区 | Docker 沙箱、依赖准备、Skill 包和 Worker 定向 62 项通过，摘要命中及包目录锁另有 2 项通过。受控锁竞争探针每组 5 次 | 之前同一个包执行两次会写两套文件，依赖包每次重新计算全部文件 SHA-256。现在同内容挂载同一只读包目录，改动参考资料后换用新目录。依赖文件同长度原位改写也会让缓存失效。容量锁由另一线程持有 150 毫秒时，同一事件循环内 5 毫秒周期的发射任务，五次运行的最长间隔中位数由 148.39 毫秒降至 5.80 毫秒。探针使用真实文件锁和受控发射，Docker 用例另行覆盖实际容器。 |
| 2026-12-05 | MCP-02 · MCP-03 · MCP-06 · SKL-03 | — | 开发环境复验 | 本地工作区 | `uv run yp dev`，Worker 健康端点 200。真实 Ollama `llama3.2:1b` 完成 Run `52adb198-32bb-4bd4-8baf-1256a2ec14a9`，12 条连续事件落库 | 开发库排队一条果品列表请求，再由 Worker 自动领取并调用模型。临时登记的聊天模型已恢复下线。 |
| 2026-12-05 | RT-10 | #23 | B5 进行中 | 本地工作区 | 运行时、模型重试、观测与执行器联合 138 通过、5 跳过。Anthropic SDK 请求编码独立 1 项通过。开发 Worker 真调 `deepseek-flash`，同一线程两轮均完成 | 之前目录和当前模型信息穿插在固定系统提示中，模型调用记录只保存用量与总耗时。现在固定角色、规则、工具说明在前，授权目录等资料在后。Anthropic SDK 请求体在固定块末尾带 `cache_control`，两轮目录内容变化时固定块一致。开发环境 OpenAI 兼容连接首轮报告 0 个缓存命中 Token，次轮为 3840，首 Token 分别为 388 和 410 毫秒。开发库当前没有启用的 Anthropic 连接，Anthropic 真实命中验收待完成。 |
| 2026-12-05 | WS-04 | #47 | B6 已验收 | 本地工作区 | `uv run pytest -q tests/test_workspace_chat.py -k dependent_roles`，通过。工作区和 Workflow 观测联合 26 项通过 | 之前需求、实现、测试三阶段各向下拼接最长 16384 字符的原答，续跑另用 6000 字符截断。现在测试阶段收到实现前缀、需求摘录和两条来源 ID，编码后的交接最多 24576 字符。实现正文包含大量需转义字符时，仍保留两份来源，按 8192 字符分页可读到实现结尾。用当前 Run 的 ID 请求原文被拒绝，撤权后衍生资料继续隐藏。 |
| 2026-12-05 | SEC-10 | #38、#39、#51 | B6 验收中 | 本地工作区 | 工作区、知识、记忆和执行器联合回归首轮 183 通过、2 跳过，1 项记忆测试触发新增封装占用后的上下文预算，针对性复跑进行中。真实 `deepseek-flash` 首轮对照各 8 个样本 | 之前路由写的“本轮你负责”混进用户消息，补证直接转发自由文本。现在用户原文独立，退款额、本月、入账日期和退款凭据作为四个字段传给补证成员。附件、检索和外部工具结果沿各自消息位置带来源封装。真实模型前后均调用工具 8/8 次，按要求只输出订单数分别为 4/8、2/8。首轮最终回复存在回归，复验中。 |
| 2026-12-05 | WS-02 | #44 | B7 已验收 | 本地工作区 | `uv run pytest -q tests/test_workspace_chat.py -k 'summary or evidence'` 4 通过，工作区、Workflow 和会话联合回归 29 通过 | 以前模型可从原句“截至本月，台账净额 180 元尚未确认”只截出“台账净额 180 元”。现在服务端将有效片段扩展到句尾，摘要保留“尚未确认”，并保存来源 Run ID 与原文字符区间。指向其他来源的区间单独剔除，合法摘录仍能显示。 |
| 2026-12-05 | WS-01 | — | B7 已验收 | 本地工作区 | 工作区、Workflow 和会话联合 29 通过。SQLite 开发库和 PostgreSQL 隔离库升级 093 后 `alembic check` 均通过。Web 类型检查与构建通过，1440px 和 390px 浏览器均验证财务对账草稿的保存和回显 | 之前多成员审查登录流程也收到财务字段要求。现在通用交付只做任务汇总，财务对账契约才执行结构化复算。已发布的对账 Workflow 仍固定为对账，即使把下一版草稿改成通用。存量草稿与缺少契约字段的旧快照默认通用。 |
| 2026-12-05 | SEC-10 | #38、#39、#51 | B6 真实模型复验 | 本地工作区 | 真实 `deepseek-flash` 最终对照各 8 个样本，调用工具均为 8/8，严格符合纯数字格式从 4/8 到 6/8。工作区、Workflow、MCP 预算联合 29 项通过，MCP 审批恢复 16 项通过 | 加入明确的答复格式规则后，模型更常只回答读取到的订单数 42。仍有 2 个样本附加解释。记忆与附件改用资料块，紧靠上下文上限的测试夹具因封装增加占用，已单独验证预算检查仍启用。 |
| 2026-12-05 | WS-11 | #41、#58、#59 | B7 已验收 | 本地工作区 | 工作区、Workflow 与迁移定向回归 34 项通过。SQLite 开发库与 PostgreSQL 隔离库升级 094 后 `alembic check` 均通过。开发库副本执行 `alembic downgrade 093` 和 `alembic upgrade 094`，重新生成的 11 份历史对账快照逐字节一致 | 以前三方填报的「1.2万 / 12,480 / ¥12480」无法进入同一组复算。现在「2026-11 / 2026年11月」和「CNY / 人民币」归并后得到 12000、12480、12480，报告「[1] − [2] 为 -480」。12% 与百分比口径的 12 比较为一致，未知值列出原答行号，超过 20 个复算键的项目列明原因。历史六列原答保留，由迁移写入结构化快照。 |
| 2026-12-05 | WS-12 | #42 | B7 已验收 | 本地工作区 | 工作区、Workflow 与数据库结构联合回归 32 通过、2 跳过。SQLite 副本和 PostgreSQL 隔离库的 095 升降级及 `alembic check` 通过。Web 类型检查、构建和 `verify:agents` 通过。开发库升级 095 后，真实 Ollama Worker 完成 Run `3b89f728-b409-4454-9bac-ec645df01cf5`，12 条事件连续落库 | 过去靠 Agent 名称的后缀猜测哪一笔是它的原值。现在在 Agent Studio 填写「销售台账」，派发即写入分工和 Run。派发后改成「新台账」，原轮补证仍接收销售台账的 20 元，将新台账的 88 元列为归属不符。续跑保留旧绑定。存量补证缺少可信绑定时列入待核实。 |
| 2026-12-05 | SEC-10 | #38、#39、#51 | B6 已验收 | 真实 `deepseek-flash` 与开发环境 | 最后一轮对照各 8 个样本，两组工具调用均 8/8，纯数字答复从 3/8 到 8/8。旧检查点和未注明资料类型的工具结果完成定向回归。图片附件通过 ASGI 与执行器回归，紧预算下个人记忆更正、关闭和删除用例复跑通过 | 以前旧检查点里没有来源的工具正文会直接进入下一次模型请求。现在出站副本有单独资料边界，仍保留调用 ID 与产物，检查点原值也可按原协议读取。图片仍为视觉块，文件名、附件 ID 和所属 Run 在独立的资料块中。历史摘要计数纳入封装开销。 |
| 2026-12-05 | WS-03 | #43、#58 | B7 第一阶段已验收 | 本地工作区 | 工作区、Workflow、模型重试、记忆、图片、Worker 与数据库结构 63 通过、4 跳过。SQLite 和 PostgreSQL 的 096、097 升降级及 `alembic check` 通过。真实 Ollama Run `f55ba9f2-ec5c-4848-8470-4f70e991b21d` 在 1600 Token 上限内结算 390 Token | 以前 200k 窗口的模型无论请求大小都预留 400000 Token。现在估计输入 200、输出上限 100 时预留 300，供应商报告 200 后归还 100。另一次未知调用保留 300，回收后两笔仍占 500，重复结算不改变额度。097 根据各对话首条预算记录确定兼容边界，无预算记录的存量对话从迁移时的版本开始强制预算。本地 16 个旧轮次保留兼容。Run、用户与组织层统一账本待第二阶段实施。 |
| 2026-12-05 | WF-01 | — | B7 已验收 | 本地 ASGI 与 Chromium | Workflow 预算和历史兼容定向回归 5 项通过。Web 类型检查、构建和 `npm run verify:workflows` 通过。四个规定视口分别检查浅色、深色、发布和重载、整页滚动及弹窗关闭后的焦点 | 过去两个对账步骤可能需要 24 次成员调用和 1 次汇总调用，发布时没有额度提示。配置 `WORKFLOW_MAX_MODEL_CALLS=24` 后，发布和重新打开页面都显示最多可能用 25 次、上限为 24 次，仍可运行发布版。后端验证执行与续跑固定使用 Workflow 的额度。省略该配置时继承工作区上限，关闭运行弹窗后焦点回到运行按钮。 |
| 2026-12-05 | WS-06 | #40、#49 | B7 默认分页、批量授权与续跑路径已验收 | 隔离 SQLite 和 ASGI | 工作区、Workflow 和会话回归 33 项通过，另复跑 23 轮的 SQL 计数及跨页续跑探针。撤销旧轮销售成员授权后，第二轮的汇总及衍生 Run 继续隐藏 | 默认读取 23 轮、每轮 3 个共享成员时，过去返回全部 69 个任务并执行 604 条 SQL。现在首屏返回 20 轮、60 个任务，执行 9 条 SQL，翻页可读到剩余 3 轮。单轮页同为 9 条 SQL。第 1、2 轮取消且位于首屏之外时，输入「继续」仍列出这两轮。来源在页外时按依赖层批量查询。投影前游标比较、物化读模型和授权修订号待完成。 |
| 2026-12-05 | WS-08 | #48 | B7 已验收 | ASGI、开发 SQLite、隔离 PostgreSQL、Chromium | 迁移 098 在 SQLite 和 PostgreSQL 升级、回退、重升及结构检查通过。开发库查询计划命中两个复合索引。Web 类型检查、构建、`verify:workspace`、`verify:navigation`、`verify:run-trace` 通过 | 目录首屏读出 30 条后插入一个最新对话，旧偏移量第二页会重复一条。工作区主目录现在按末条的更新时间和 ID 读取下一页，两条旧记录各出现一次。32 条同一微秒的记录按 ID 倒序稳定分页。切换归档回到首屏，页尾禁用下一页，请求失败可按原游标重试。为执行历史的筛选器和旧调用方保留原偏移量接口。 |
| 2026-12-05 | WS-16 | #55 | B7 已验收 | ASGI、开发 SQLite、Chromium | 工作区、Workflow 与会话回归 34 项通过。Web 类型检查、构建、五种视口的 `verify:workspace` 和 `verify:run-trace` 通过。开发库现有对话逐页返回 60、59 | 第一轮后重命名、归档和恢复，会让第二条发言的提交版本跳到 5。现在服务端从已发生的轮次计算全局顺序，两页分别显示第 2 和第 1 轮。编号也用于续跑引用、执行历史和追踪，深链接仍使用原轮次标识。编号从存量记录实时计算，无需改写历史。 |
| 2026-12-05 | WS-14 | #53 | B7 已验收 | 隔离数据库和 ASGI | 派发、目录与续跑定向回归 6 项通过。精确指派和重名澄清均未调用路由模型 | 过去 `＠财务：把最新口径发给 ops@example.com，抄送 @值班同学` 里的邮箱和正文提及会干扰指派。现在只读取开头的 `＠财务：`，匹配唯一获授权的别名，原文完整交给任务，路由额度使用 0 次。两位可用成员共用该别名时会要求澄清。派发保存 `exact_mention` 和对应理由。 |
| 2026-12-05 | B6、B7 联合回归 | — | 定向回归通过 | 隔离数据库和 ASGI | 七个相关测试模块共 178 项通过、3 项跳过，6 项由定向选择排除 | 旧图片工具结果会把未知来源字段带入模型请求。现在省略未知字段，并将工具名称保存为文本来源。PPTX 回归为摘要调用配置独立的夹具答复，仍执行真实生成工具。取消模型重试时等待诊断事务提交后再读取终态，避免 SQLite 写锁阻塞。SEC-10 的 3/8 和 8/8 对照对应调整资料封装文字前的版本。 |
| 2026-12-05 | WS-15、WS-07 提交协议 | #52、#50、#45 | WS-15 已验收，WS-07 统一提交已验收 | ASGI、Chromium、开发 Worker 与真实 DeepSeek | 工作区、Workflow 与会话回归 36 项通过。Web 构建与 `verify:workspace` 的五种视口通过。真实 `deepseek-flash` 指定成员 Run `c69aeea4-1290-471f-b083-0eabc7c8f45a` 完成，报告 2353 Token | 以前指定成员时，`Please go on!` 可能被当成新任务，未选成员时还无法提交。现在三种模式均提交到 `/dispatch`，服务端可定位活跃轮次、续跑原分工或提示缺少历史。`Continue drafting the report.` 是新任务，带附件的 `Continue` 仍随附件交给指定成员。指定成员保留最近交付作为来源，重试使用原请求 ID。既有 `/ag-ui` 调用方继续可用。轮次 SSE 与前端单连接仍待实施。 |
| 2026-12-05 | WS-17 | #56 | B7 已验收 | ASGI、SQLite、PostgreSQL 与开发 Worker | 工作区、文件与 CLI 联合回归 56 通过、2 跳过，数据库结构 5 通过、2 跳过。迁移 099 在两种数据库升降级、结构核对和有数据回退通过。PostgreSQL 验证另一事务持锁时跳过该对话。开发环境升级 099 后 API、Worker 和 Web 健康检查均返回 200 | 以前删除对话后，派发原文和模型预算一直保留。现在默认第 31 天会成批物理清理派发、整轮预算和调用明细。恰好第 30 天的删除记录与 90 天前的归档记录仍保留。普通产物清理前后都可访问，依赖已删除来源的产物在两次请求中均返回 404。回退结构时仅恢复普通模型归属所需的标识。 |
| 2026-12-05 | FE-04 | — | 浏览器脚本已验收 | 开发 Web 与 Chromium | `npm run verify:workflows` 在 4 种视口通过，`npm run verify:workspace` 在 5 种视口通过，两者均覆盖浅色与深色 | 以前改动后要手动发布、重载再核对额度提示。现在脚本会验证 24 次上限、25 次预估、弹窗焦点返回，也会检查工作区目录翻页、轮次编号以及 503 后沿用同一请求 ID 重试。 |
| 2026-12-05 | VAL-01 | #46 | 开发目录基线已测 | 开发 SQLite 与真实 DeepSeek | 6 个启用账号的可路由目录规模为 0、0、0、0、5、32。最大目录用 `deepseek-flash` 运行 12 条预标注样本，11 条精确匹配，1 条误派，0 次失败，共调用 34 次，平均每轮 2.83 次。样本含 9 条单角色任务、1 条三阶段任务和 2 条无目标角色的请求 | 「需求已经评审通过，请实现登录模块及代码层的单元测试」预期只派编码成员，现有路由额外派了验收测试成员。「先写需求、再实现、最后独立验收」正确派给三种角色。离线按名称、描述、别名的中文二元和三元词及英文词做 IDF 排序，10 条有目标角色的样本在 K=4、8、12、16、24 时均完整召回。目标部署目录规模和缩小候选后的真实模型表现待测，WS-10 仍使用原路由。 |
| 2026-12-05 | VAL-01 低信号对照 | #46 | 缩小候选的开发实测已补 | 开发 SQLite 与真实 DeepSeek | 增补 4 条口语问法，完整 32 人目录 4 条命中、12 次调用。包含原 12 条在内，K=4 时 13/16 精确、1 条误派，K=8 时 12/16 精确、2 条误派，两组各调用 23 次。零关键词命中时回退完整目录 | 「开张前想知道遇到紧急情况时，人群怎么出去」在完整目录命中疏散成员。只要有正分就缩小候选时，K=4 和 K=8 都只留下同一个不匹配的成员，实际没有派发。另有停车问法在完整目录复跑时产生不同结果。当前样本不足以确定 Top-K，WS-10 仍待带语义召回和低信号回退的对照验证。 |
| 2026-12-05 | WS-06 查询复测 | #40、#49 | 分页路径复测通过 | SQLite 与 ASGI | 23 轮、每轮 3 位共享成员，含现行轮次编号。默认 20 轮页和 1 轮页均执行 10 条 SQL | 旧实现获取 23 轮全部 69 个任务要执行 604 条 SQL。当前首屏返回最近 20 轮的 60 个任务，分页和跨页续跑断言通过。游标仍在投影后比较。 |
| 2026-12-05 | WS-07 轮次快照流 | #45、#50 | 主页面状态流阶段通过 | 开发 API、SQLite、PostgreSQL、Chromium 与真实 DeepSeek | `verify:workspace` 的 5 种视口、导航和执行追踪通过。迁移 100 在 PostgreSQL 验证升降级及提交后通知，回滚写入无通知。真实 `deepseek-flash` Run `51bab6f4-7129-4318-a111-dc20579df551` 通过同一连接收到完成状态，报告 2121 Token。撤销登录后连接收到 401 并关闭 | 以前主页面每 5 秒发一次快照 GET。现在主页面订阅一条 SSE，在 PostgreSQL 用提交后的通知唤醒，断开时带最后应用的快照游标恢复。SQLite 活跃轮次每秒补查，空闲每 5 秒补查。嵌入成员与普通模型的 AG-UI 过程仍通过各自的 Run 通道，合并到同一连接待完成。 |
| 2026-12-05 | FE-03 | — | 已验收 | 开发 Web 与 Chromium | `verify:run-trace` 覆盖连续断开、再读取和审批后恢复。浏览器在 802 毫秒及 1821 毫秒后依次重连，之后从已有游标恢复并显示完成 | 以前每个标签页每次断线都等 1.5 秒，多个标签页会同时请求。现在首次延迟在 750–1500 毫秒间随机取值，连续失败时窗口翻倍，最长 30 秒。收到新事件或连接稳定 10 秒后恢复初始退避窗口。 |
| 2026-12-05 | OPS-03、DOC-03 | — | OPS-03 已验收，README 表述已校准 | 部署文档、SQLite 与隔离 PostgreSQL | 使用 D7 明确三种数据库范围，核对 Worker 领取和 SSE 通知实现。README 对应知识检索、工作区预算与部署专题 | 以前从 README 只能看到默认数据库。现在生产使用 PostgreSQL，开发默认 SQLite，MySQL 为兼容入口。Worker 已锁定首条排队 Run 时，生产 PostgreSQL 的另一 Worker 可以跳过该行。SQLite 验证使用条件更新与定时补查。README 同时明确 pgvector 当前为可选的精确距离排序，以及轮次模型调用的预留和结算。 |
| 2026-12-05 | B7 联合回归 | — | 099 全量与 100 定向回归通过 | 隔离 SQLite、ASGI 与开发 Web | 099 快照全量 1259 通过、32 跳过。100 的工作区、Run、AG-UI 与保留期用例共 49 项通过。SQLite 和 PostgreSQL 均通过迁移 100 的升降级和结构检查。全仓 Ruff、Web 类型检查和构建通过 | 隔离快照首次漏传测试用 Fernet 密钥，26 个依赖凭据加密的用例失败。为进程生成独立测试密钥后，26 项定向复跑与 099 全量通过。 |
| 2026-12-05 | OBS-01 | — | 已验收 | 迁移 101、开发 API 与真实 Worker | SQLite、PostgreSQL 均验证 101 的升降级和结构检查。定向回归 184 通过、2 跳过，覆盖无效 ASCII、超长、幂等重试及补证复核。两个 DeepSeek Run 并行完成，分别报告 2189 和 2137 Token | 以前 API 可按请求 ID 搜索提交日志，Worker 只能凭 Run ID 搜索。现在用 `obs-live-1ccbda15-1` 同时查到 HTTP 201、Worker 开始调用和 `5da9849b-aedb-4afe-8efb-3ba835ae9330` 完成。重试的新请求 ID 只出现在该次 HTTP 日志，补证与复核继承发起 Run 的关联 ID。迁移前的历史 Run 可为空。 |
| 2026-12-05 | OBS-02 | — | 已验收 | 开发 API、Worker 与 JSON 日志探针 | 解析真实 API 及并行 Worker 的 JSON 记录，校验服务名、请求 ID、HTTP 状态、耗时、Run ID 和终态 | 之前采集器需从一行文本提取 `POST`、`201` 和耗时。设置 `LOG_FORMAT=json` 后，直接查询 `record.extra.http_status=201` 和 `record.extra.duration_ms`，再按请求 ID 关联 Worker。默认文字模式及 Uvicorn、SQLAlchemy 和子进程的独立日志格式见部署文档。 |
| 2026-12-05 | DOC-01 | — | 已验收 | 迭代清单和工作区计划 | 依据 2026-12-03 至 2026-12-04 的版本记录回填 | 以前迭代记录止于工作区协作与并发。现在可从 12-04 记录查到 Workflows 发布快照、两步 Ollama 验证及 Trace 的使用方式。D0 暂采用推荐方向撰写路线，外部前端接入和机器身份先评估，多人协作和独立执行服务分别立项。 |
| 2026-12-05 | DOC-02 | — | 已验收 | 迭代清单和工作区计划 | 校验 64 个 Git 跟踪的本地链接与章节锚点 | 以前从新检出的仓库点击前后端 TODO 会找不到文件，IT-07 的 A～E 也依赖单独的自动化资料。现在从两个计划可直接打开编码规范、当前运行文档及公开的实施记录，IT-07 本节列出五批内容及验收条件。 |
| 2026-12-05 | VAL-02 | — | 开发对照已验收 | 隔离样本库与真实 Ollama `embeddinggemma:latest` | 768 维。每组 16 条，含 6 条改写、6 条近主题干扰及 4 条直接标题，两个测试参数均通过。32 次向量查询耗时 14–45 毫秒 | 以前固定评测只有 3 条改写，两组结果无法看到周报同义词的影响。新增样本后，现行规则命中 1/6，停用周报规则的对照命中 0/6，两组都只命中预期的 4 条直接标题，近主题误注入 0/6。「请把我固定的每周汇报落款也放进去」失去现有命中。其目标向量相似度为 0.530，低于近主题「会议纪要存在哪个文件夹」的 0.574，单一阈值下调会引入误注入。MEM-02 的别名复测结果见 §13.5。 |
| 2026-12-05 | OPS-01 | — | 已验收 | 开发 API、SQLite、真实 Worker 与 DeepSeek | `uv lock --check --offline` 通过。设置 `REDIS_ENABLED=False` 启动 API 和 Web，两条真实 Run 分别报告 2222 和 2123 Token，均由 Worker 领取并完成 | 以前安装会拉取两个未启用的调度包及其传递依赖。现在锁文件减少 12 个包，Run 继续由数据库队列调度。Redis 缓存服务独立于 Run 调度，`TOOL_RESULT_CACHE_TARGET` 指定可跨轮复用结果的脚本工具版本。保留旧调度数据表。 |
| 2026-12-05 | MEM-03 | — | 已验收 | 更正 API、隔离 SQLite、正式记忆检索工具 | 记忆提炼、管理、检索和向量回归共 25 通过、4 跳过。核对删除来源会话后的版本历史和模型收到的显式工具结果 | 原来把提炼的周报格式改为「风险和计划两栏」，仍会随原会话删除或到期。现在成功更正后转为 `manual`，清除来源和到期时间。删除原会话后仍可显式检索新版本，管理页保留更正历史。旧数据在下一次成功保存时应用新规则。 |
| 2026-12-05 | OBS-04 | — | 已验收 | 模型调用 API、真实 DeepSeek 和 Chromium | 后端回归 19 通过、1 跳过。Web 类型检查、构建及五种视口的 Trace 浏览器回归通过。Postman 集合通过静态检查，已保存的模型调用请求对真实 API 执行通过 | 原来 Trace 只能看到尝试总耗时。真实 Run `e73bc1a0-fc8a-4909-9ca3-7ed14e2160a6` 的首份数据为 164 毫秒、首个非空 Token 为 764 毫秒、总耗时为 1224 毫秒。前端显示首份数据耗时，未记录的历史项和首份数据到达前的失败尝试显示「未记录」。 |
| 2026-12-05 | ARCH-07 | #37 | 已验收 | 按领域组织枚举与开发规范 | 逐项比对 90 个类定义及兼容导入，Alembic 结构检查通过。数据库、运行、工作区、MCP、知识库和记忆回归共 106 通过、3 跳过 | 以前 `WorkspaceCoordination` 和 `RunEventType` 都在 863 行的单文件中。现在分别在工作区和 Run 模块维护，调用方继续使用 `from app.core.enums import ...`，原成员名和持久化值逐项一致。 |
| 2026-12-05 | WS-06 投影前比较游标 | #40、#49 | 第一步已验收 | 迁移 102、SQLite、PostgreSQL、Chromium 和真实 DeepSeek | 33 项工作区与保留期回归通过。两种数据库通过迁移升降级和结构检查。PostgreSQL 两个事务以相反顺序改动两个对话，10 组并发中的 20 次提交全部成功，每个对话每次提交递增一次。五种浏览器视口在浅色和深色通过。真实 `deepseek-flash` Run `e58f7a7d-ed19-4f3f-9370-71b92952df7c` 通过恢复连接收到完成快照，报告 2124 Token，撤销登录后流关闭 | 23 轮、每轮 3 位成员时，以前拿旧游标复查也要执行完整投影的 10 条 SQL。现在游标命中时执行 4 条，游标变化后的默认页和单轮页各执行 12 条。删掉第 1 轮的来源或撤销对应共享后，拿第 2 轮的旧游标重新读取会收到脱敏后的快照。PostgreSQL 回滚的 Run 状态变更不改变游标。已删除对话的修订号随保留期回收。MySQL 继续使用内容哈希比较，物化读模型和按用户缓存授权集合待实施。 |
| 2026-12-06 | WS-07 轮次过程与统一连接 | #45、#50 | 已验收 | 开发 API、Chromium、真实 DeepSeek 与 ASGI | 后端回归 63 通过、2 跳过，覆盖逐帧 AG-UI 一致性、跨对话审批拒绝、同决定幂等、审批续跑与撤权。Web 构建、五种视口的深浅主题、会话和审批浏览器回归通过。真实普通模型和指定 Agent 两轮均完成，分别报告 2143 和 2342 Token。真实浏览器记录一条工作区 SSE、零条独立 Run 流、零次独立票据或 Run 快照请求。保存的 Postman 请求验证无关审批返回 404 | 以前工作区主页面、嵌入成员与普通模型各自刷新或订阅。现在同一连接推送轮次状态、模型正文、审批、运行诊断和产物，展开旧轮次时订阅对应过程。断线后客户端发送 `Last-Event-ID`，服务端重新回放所选 Run 的持久事件，客户端按线序号去重。独立 Playground 会话继续使用标准 AG-UI 接口。 |
| 2026-12-06 | WS-06 按修订号复用授权 | #40、#49 | 授权缓存通过定向回归 | 隔离 SQLite 与 ASGI | 工作区、保留期、AG-UI 与 Run API 共 50 项通过。23 轮、每轮 3 位共享成员的用例校验首次读取含 1 条涉及共享表的 SQL，随后读取 20 轮整页含 0 条，游标命中保持 4 条 SQL 以内 | 以前每次构建历史页都要在多个读取语句中查共享关系。现在按用户、共享修订号和目录修订号复用授权 Agent 集合，翻页时可用同一集合检查成员与跨轮来源。撤回第 1 轮的共享后，第 2 轮用旧游标读取仍会隐藏衍生答复和来源。单进程每数据库至多缓存 128 位用户，每位至多 256 个 Agent，超限或缺少修订号时直接查库。物化读模型待实施。 |
| 2026-12-06 | VAL-01 向量和低信号对照 | #46 | 开发对照已测 | 32 个可用 Agent、真实 Ollama 和 DeepSeek | 768 维嵌入。纯向量 Top-8 精确 14/16、漏派 2 条、误派 0 条。混合 Top-8 精确 15/16、漏派 0 条、误派 1 条。两组各 16 次路由调用。混合 Top-8 在低信号且无分工时扩展到 16，再独立复跑得到精确 14/16、漏派 1 条、误派 1 条、19 次调用 | 「开张前想知道遇到紧急情况时，人群怎么出去」在此前纯词法召回中漏掉疏散成员，此次向量排第 1，两组均派对。「实现登录模块及代码层的单元测试」的编码成员在向量排第 13，加入词法候选后可召回，模型两次仍额外派出验收成员。停车成员在向量排第 5，扩展候选后仍有一次漏派。现有结果记录候选召回与模型选择的差异，生产目录规模、候选上限和回退规则仍待验收。 |
| 2026-12-06 | WS-10 路由调用上限 | #46 | 预算阶段已验收 | 迁移 103、SQLite、PostgreSQL 与真实 DeepSeek | 工作区、Workflow、保留期和数据库回归 42 通过、2 跳过。两种数据库通过升降级和结构检查。真实销售任务选中销售报表 Agent，路由上限为 1 时第二次提交同轮路由返回 409，模型实际调用 1 次 | 以前路由只受整轮上限约束。现在整轮配 48、路由配 8 时，第 9 次路由在联系供应商前被拒绝，已预留的 8 次同时计入整轮额度。并发测试将整轮设为 3、路由设为 1，两笔并发路由只批准一笔，随后还能为成员预留两次。省略路由配置时沿用整轮上限。能力索引、线上 Top-K 和召回审计待实施。 |
| 2026-12-06 | WS-06 读页并发撤权与目录别名 | #40、#49 | 已验收 | 迁移 104、SQLite 与 PostgreSQL | 工作区、Workflow、保留期和数据库回归 42 通过、2 跳过。两种数据库通过升降级和结构检查。复测首次单轮 13 条 SQL、缓存命中后的整页 12 条、同游标复查 4 条 | 以「有什么 Agent」为例，此前只改共享 Agent 的别名时，旧游标会命中，历史卡片仍显示旧目录。现在改为「共享助手」后，旧游标会收到带新别名的完整快照。还有一项测试在第 2 轮的初次投影结束后、响应发出前撤销第 1 轮来源授权，此时重新查库并隐藏依赖该来源的答复。 |
| 2026-12-06 | SEC-06 审计增强 | #57 | 已验收 | 迁移 105、SQLite、PostgreSQL、开发 API 与 Chromium | 后端 49 通过、4 跳过。两种数据库通过升降级和结构检查。桌面 1280px、移动 375px 的筛选和翻页用例通过，Web 类型检查及构建通过。开发 API 实际创建并编辑 Workflow，保存的两条 Postman 请求按同一请求 ID 读出两页，2 项断言通过 | 以前管理员只能查看最新的若干事件，Workflow 发布和执行没有对应记录。现在可按「Workflow」或请求 ID 找到事件，再翻到更早记录。并发提交同一个执行请求只写一条 `workflow.execute`，版本冲突不写成功事件。刷新令牌重用、审批过期和停止工作区轮次均可定位对应资源。后台事件没有 HTTP 上下文时相关字段为空。 |
| 2026-12-06 | 全量回归与 RT-04 测试计时 | — | 复测通过 | 迁移 104 隔离快照与迁移 105 定向回归 | 104 全量 1262 通过、33 跳过、1 失败。失败项在第二次模型请求前触发 1 秒时限。注入 1.2 秒数据库预算预留延迟可复现。调整测试时限后，带注入的连接重试 8 个场景全部通过。105 定向回归 49 通过、4 跳过 | 此前重试分支和超时分支共用 1 秒时限，数据库调度延迟会让重试用例提前结束。现在重试用例用 5 秒，验证时限的用例仍用 1 秒。生产时限未改。修正后的完整套件待复跑。 |
| 2026-12-06 | ARCH-02 | #17 | 已验收 | 正式 Worker 解析器、执行器与注册器 | 定向回归 162 通过、3 跳过。依赖分层检查通过 | 以前新增工具来源要分别接入 MCP 或内置装配分支。现在测试只传入一个来源函数，新增的「读取本轮标识」即可返回正式 Run ID，并通过同一规格声明审批和提示。MCP 使用同一来源调用签名，脚本和 MCP 仍通过固定版本复核，写策略由注册器校验。 |
| 2026-12-06 | ARCH-04 | #31 | 继续推进 | Worker 与模型重试 | 工具、执行器、连接重试和模型时限定向回归 162 通过、3 跳过 | 以前工具工厂和中间件分别捕获分类时限，聊天和历史摘要也各自读取重试配置。现在两处共享同一份工具上下文，聊天和摘要使用本次运行准备时固定的重试次数与退避。其他运行时服务的配置读取继续收拢。 |
| 2026-12-06 | RT-09 | #22、#15 | 撤权复核已验收 | Worker 心跳、Skill 和 MCP 定向回归 | 26 项通过，覆盖动态工具、固定版本、权限回收和在途取消 | 以前公共 Skill 改为私有时，Worker 会在下一次读取文件时识别撤权。现在正在等待模型回复的共享用户 Run 也在下一次心跳复核后取消。心跳按本轮路径快照批量查固定版本元数据，不读取文件正文。统一撤权代次仍待推进。 |
| 2026-12-06 | WS-10 | #46 | 派发诊断已验收 | 隔离工作区回归、真实 DeepSeek | 工作区 34 项通过。真实开发目录有 32 个 Agent，销售月报经 3 次调用选中 Agent 23 | 以前派发记录只说明按职责匹配了谁。现在可核对这次从 32 位候选中留下 1 位、入围 ID 为 23，过程中发出 3 次路由调用。100 位候选的隔离探针验证入围末批成员并记录 6 次调用。能力索引及生产参数仍待完成。 |
| 2026-12-06 | RT-10 | #23 | 供应商可用性复核 | 开发数据库 | 重新查询启用连接，Anthropic 数量为 0 | OpenAI 兼容真实缓存命中已有 0 到 3840 Token 的对照。Anthropic 的 SDK 断点编码已有测试，真实缓存命中和首 Token 对照仍待可用连接。 |
| 2026-12-06 | DOC-03 | — | 已验收 | README 与配置、会话专题 | 逐项核对精确向量适配、轮次模型预留及授权快照实现 | 以前读者需要结合配置才能判断向量排序和未知用量的处理。现在说明 pgvector 当前使用精确余弦距离排序。轮次配置示例显示预留 300 Token、实际使用 200 后返还 100，未报告用量时保留预留额。会话专题同步记录路由诊断。 |
| 2026-12-06 | WS-06 | #40、#49 | 轮次分页投影已验收 | 迁移 106、SQLite、PostgreSQL | 工作区、保留期和数据库定向回归 40 通过、2 跳过。SQLite 副本回填 39 个对话的 177 条来源记录。PostgreSQL 验证提交、回滚、迁移往返和结构检查 | 以前读页与编号各自合并派发和子会话记录。现在写入、轮次调整和删除会更新同一张分页投影表。23 轮各有 3 位成员时，整页 SQL 共 12 条，其中两条分别从投影表取轮次与编号，同游标复查 4 条。标题变更、归档和恢复后，第 5 个提交版本依然显示为第 2 轮。成员状态和汇总正文继续使用实时授权读取，内容层投影仍待完成。 |
| 2026-12-06 | VAL-01 | #46 | 16 条统一口径的现行基线 | 真实开发目录与 DeepSeek | 6 位活跃账号的可路由 Agent 数为 0、0、0、0、5、32。完整目录分批精确 15/16，误派 1 条，漏派 0 条，调用 46 次 | 「开车去有地方停吗」使用完整目录时由 3 次模型请求选中停车成员。此前混合 Top-8 的 16 条对照同为精确 15/16，调用 16 次。两组均存在编码任务额外安排验收成员的问题。部署侧目录分布和目标样本仍待取得。 |
| 2026-12-06 | ARCH-05 | #30 | 依赖分层本地验收 | Python AST、Ruff、import-linter | 基线 119 处应用内延迟导入降至 78 处，本地 CI 命令通过 | 以前 MCP 凭据与 Skill 报告路径在运行中再加载基础类型或内部依赖。现在可在模块加载时直接看到相关依赖。涉及真实循环的导入仍待拆解，远端工作流尚待执行。 |
| 2026-12-06 | ARCH-04 | #31 | 沙箱资源限制已验收 | Worker、运行时与真实 Docker | 沙箱、运行上限、工具参数和 Skill 包回归 59 项通过。上一轮并发与结果容量的定向回归 183 通过、10 跳过 | 以前脚本每次启动容器时读取全局内存与文件描述符上限，动态工具搜索另建上下文。现在脚本与搜索共用运行准备时的工具上下文。真实容器用注入配置读取到 128 个文件描述符上限，并按 96 MiB 内存启动。工具并发配额和脚本及 MCP 结果预览容量也在准备时固定。 |
| 2026-12-06 | WS-10 | #46 | 混合召回通过开发验收 | 真实 Ollama、DeepSeek、Postman 与隔离 SQLite | 工作区和 Workflow 回归 36 项通过。Postman 派发返回 201，断言通过。隔离回归覆盖候选摘要变更、嵌入超时回退及 1200 位冷候选 | 销售月报从 32 位候选经 3 次文本请求选中销售报表 Agent。启用混合召回后先缩到 8 位，仍选中销售报表 Agent；冷启动占 3 次嵌入和 1 次文本额度，目录预热后只占 1 次查询嵌入和 1 次文本额度。1200 位冷候选的核账用例以 2 次嵌入和 1 次文本调用命中末位成员，原分批模式仅初筛就需要 50 次调用。无关键词命中的大型冷目录及嵌入超时仍沿用分批路由。 |
| 2026-12-06 | VAL-01 | #46 | 混合召回连同能力摘要复测 | 32 位真实开发候选，16 条标注样本 | 分批基线精确 15/16、46 次文本请求。混合 Top-8 精确 15/16、误派 1 条、漏派 0 条，16 次文本请求和 18 次嵌入请求 | 「开车去有地方停吗」复测时停车成员进入前 8 并被选中。编码样本仍额外派出验收成员。部署侧目录规模与样本稳定性待验收，混合召回由部署者显式启用。 |
| 2026-12-06 | ARCH-04 | #31 | 执行入口支持注入配置 | 执行器定向回归 | 14 项通过，覆盖步数、工具名额、连接重试与模型调用记录 | 以前测试两步图上限要修改共享配置。现在可给单个 Run 注入上限 2，并验证失败码为 `graph_step_limit_exceeded`。另一个用例注入全局工具名额 1，其他 Run 占用该名额后当前调用直接失败并释放租约。模型重试用例同样传入各自的设置。 |
| 2026-12-06 | ARCH-05 | #30 | Skill 授权与报告依赖已拆开 | Python AST、Ruff、import-linter | Skill、报告和文件包回归 37 项通过。依赖检查通过，应用内函数延迟导入从基线 119 降到 76 | 以前 Skill 装载模板时临时导入报告服务，报告服务渲染时又临时导入 Skill 服务。现在两者从 Skill 授权服务读取可用版本。已发布报告的 HTTP 提交、Worker 渲染和下载链路均通过，远端 Actions 待运行。 |
| 2026-12-06 | RT-09 | #22、#15 | 固定工具版本批量读取已验收 | Worker、Skill、用户工具与 MCP 会话 | 86 项通过，包含在途撤权、会话恢复和固定目录查询计数 | 17 个固定工具中的查询 1 和查询 2 同时在途时，以前固定记录、工具和版本逐项查询，基础数据需 6 条 SQL。现在心跳把在途 ID 合并为一条关联查询，再分别检查连接权限、凭据和审批策略。统一撤权代次待实施。 |
| 2026-12-06 | WS-06 | #40、#49 | 历史页运行读取合并 | 隔离 SQLite、PostgreSQL 与 ASGI | 单轮 12 条 SQL，20 轮整页 11 条，同游标复查 4 条。分页、跨轮来源撤权和普通模型历史 3 项通过。PostgreSQL 验证 Run 状态和汇总提交会推进游标，回滚不会 | 以前成员任务和普通模型回复分别查询。现在一条 SQL 读取两类运行，对得到的 Run ID 统一复核授权。23 轮、每轮 3 位共享成员时，整页由 12 条 SQL 降至 11 条。完整内容投影待实施。 |
| 2026-12-06 | WS-10、VAL-01 | #46 | 分工范围提示词已复测 | 真实 Ollama、DeepSeek 与 16 条开发样本 | 混合 Top-8 本轮精确 16/16、误派 0 条、漏派 0 条，16 次文本请求和 18 次嵌入请求 | 「需求已经评审通过，请实现登录模块及代码层的单元测试」以前派出编码和验收两位成员。明确单元测试归实现阶段后，该任务只派给编码成员。显式要求独立验收的三阶段样本仍按需求、实现、验收顺序派发。部署侧规模和多轮稳定性待验收。 |
| 2026-12-06 | WS-10、VAL-01 | #46 | 相同提示词重复对照 | 真实 Ollama、DeepSeek 与同一组 16 条样本 | 分批精确 15/16、47 次文本调用。混合 Top-8 两次分别精确 16/16、15/16，两次均为 16 次文本调用和 18 次嵌入调用，误派 0 条 | 这次分批与混合都将单元测试派给实现成员。两种模式在第二次对照中都召回了停车成员，文本模型仍选择澄清。开发样本的调用次数下降已复现，生产目录规模和低信号样本仍待验收。 |
| 2026-12-06 | WS-03 | #43 | 独立模型请求共用结算路径 | 工作区、Workflow、保留期与真实 Postman 派发 | 37 项回归通过。真实销售月报派发确认 1 次文本与 3 次嵌入共记 4 次路由请求 | 以前路由和汇总分别开启预留、结算事务。现在路由文本、嵌入和汇总都通过同一服务先提交预留，再发请求，收到用量后结算。整轮允许 2 次时，用了 30 Token 的路由和用了 50 Token 的成员共记 80 Token，汇总在联系供应商前被拒绝。Run、用户与组织的统一账本待实施。 |
| 2026-12-06 | 本轮交叉验证 | — | 通过 | 隔离 SQLite 与 PostgreSQL | 串行全量基线 1263 通过、33 跳过。随后更新的执行器配置、工具撤权与工作区代码分别通过 14、86、37 项定向回归。Ruff、依赖分层检查和 `git diff --check` 通过 | 旧全量运行中的模型调用记录用例使用 2 秒测试租约，启动延迟时会触发租约失效。该用例单独复跑通过，现用标准 30 秒测试租约验证成功与失败记录。 |
| 2026-12-06 | WS-03 | #43 | 账本保留预留依据 | 迁移 107、SQLite、PostgreSQL、真实 Ollama 和 DeepSeek | SQLite 与 PostgreSQL 通过升降级和结构检查。开发库已升级，销售月报的 4 次调用实际共结算 3079 Token | 以前结算后只能查到扣账值。现在例如预计 300 Token、成本 0.0005 美元，结算后可同时查到实际 200 Token、成本 0.00024 美元。未知调用仍保留 300 Token。真实路由共预留 11790 Token，4 笔均获用量并归还差额。已结算的旧记录无法回填原估算，Run、用户与组织级额度待接入。 |
| 2026-12-06 | WS-06 | #40、#49 | 同修订历史页复用 | 隔离 SQLite、PostgreSQL 与 ASGI | 23 轮、每轮三位共享成员时，单轮 12 条 SQL，整页首次 11 条，同游标与无游标重复打开均 4 条。真实开发库的一页 20 轮直接读取由 10 条降至 2 条。跨页撤权回归通过 | 以前两个页签分别打开同一页，各自重建成员和汇总。现在每个进程按主对话、分页与授权修订号复用已校验内容。第二轮汇总引用其他页的销售结果时，撤回销售共享后旧页面失效，汇总和衍生 Run 均隐藏。每库最多保留 32 页，每页序列化后至多 128 KiB。跨进程持久化内容投影待实施。 |
| 2026-12-06 | RT-09 | #22、#15 | 批量装载固定 Skill 版本 | Worker 与 Skill 回归 | 两份固定 Skill 版本的 SQL 计数断言通过，禁用后拒绝加载 | 以前 2 个已授权 Skill 的路径表需要分别读取 2 次版本正文。现在在授权校验通过后一次读取两组固定 ID 与版本，仍按绑定顺序组装路径。缺失版本拒绝本轮，心跳继续复核可见性。工具、Skill 与 MCP 的统一撤权代次待实施。 |
| 2026-12-06 | ARCH-04 | #31 | MCP 时限和容量支持注入 | SDK、真实本地 MCP HTTP、运行执行器回归 | MCP 会话、审批与传输回归覆盖限额、超时和资源回收 | 以前会话池每次调用重读空闲和累计时限，传输初始化也独立读取连接时限与容量。现在可以给测试池传 20 秒空闲、30 秒累计时限和每个 Run 1 个会话，给指定连接注入 2048 字节接收容量。HTTP 和 stdio 共享这份接收上限，动态授权仍按当前数据复核。 |
| 2026-12-06 | ARCH-05 | #30 | 会话授权依赖已收拢 | Ruff、import-linter、GitHub Actions API | 本地分层检查通过。Python AST 统计从基线 119 处、上轮 76 处降至 70 处。远端工作流数量为 0 | 以前 MCP 会话取得租约时临时导入工具上下文，并构造整份工具配置。现在直接调用公开的租约授权函数，普通工具也复用该函数。工作流仍只有本地文件，远端运行待验证。 |
| 2026-12-06 | WS-10 | #46 | 能力词倒排增量更新 | 1200 位隔离目录、真实 Ollama 和 DeepSeek | 32 位真实候选的 16 条样本精确 16/16，16 次文本请求和 18 次嵌入请求 | 以前每条问题都从全部候选重建倒排表。现在按用户复用，在下一次读取时只更新改名、改职责或被移除的候选。例如「编写文案」改为「负责核账」后，该成员的词法索引更新，只补算它的能力向量和本次查询向量。索引保存在进程内，生产目录规模和冷启动参数仍待验证。 |
| 2026-12-06 | RT-10 | #23 | 供应商可用性再复核 | 真实开发数据库 | 启用的 4 个连接均为 OpenAI 兼容，启用的 Anthropic 模型为 0 | 已验收的同会话两轮对照中，OpenAI 兼容连接从 0 升到 3840 个缓存命中 Token，首 Token 为 388、410 毫秒。已有 Anthropic SDK 断点编码验证，真实命中和首 Token 比较待可用连接。 |
| 2026-12-06 | VAL-01 | #46 | 口语问法与地点对照 | 真实 Ollama、DeepSeek，最大目录 32 位候选 | 4 条口语样本各复跑 3 次，目标入围 12/12，精确派发 9/12，每次 1 次文本和 1 次查询嵌入。6 个开发账号目录规模为 0、0、0、0、5、32 | 「开车去有地方停吗」的停车成员 3 次都已入围，3 次都未派发。另开一轮对照，原句 3 次中派发 2 次、向停车成员澄清 1 次。补上地点「开车去青岚市集有地方停吗」后 3 次均派发给停车成员。该样本的波动发生在模型选择阶段。目标部署的目录分布仍待取得。 |
| 2026-12-06 | 本轮交叉验证 | — | 定向验证通过 | 隔离 SQLite、PostgreSQL 与开发 API | 联合回归 319 通过、4 跳过。补跑 3 项 MCP 官方协议认证与 11 项注入运行配置的用例均通过。Ruff、import-linter、迁移 107 升降级及结构检查通过 | 首轮全量结束，1260 通过、33 跳过、3 失败。3 个失败来自 MCP 传输测试替身的旧参数，更新后单独复跑均通过。开发 API 健康检查返回 200。 |
| 2026-12-06 | WS-06 | #40、#49 | 默认历史页跨进程复用 | 迁移 108、开发 SQLite、隔离 PostgreSQL | 真实 60 轮对话的默认 20 轮页先由一个 Python 进程生成，再由另一进程读取。查询从 12 条降到 4 条，第二次无写入，游标一致。跨连接池撤回三位成员之一后，20 轮成员记录从 60 条变为 40 条 | 之前另一 API 进程即使看到相同授权修订，也要重建页内容。现在默认页为每个主对话持久化一份，经两次修订核对后复用。首读会额外查询和写入投影，超过 128 KiB、非默认分页及 MySQL 走原有读取路径。派发、运行、配置和授权变更以现有修订机制令投影失效，变更后的首次读取重建。其他分页的持久化及事件直接更新内容仍待实施。 |
| 2026-12-06 | ARCH-04 | #31 | Worker 装配同一份运行配置 | Worker 并发、审批恢复、工作区和 MCP 认证定向回归 | 联合 170 通过、2 跳过，覆盖单次 Worker 和持续 Worker 入口 | 之前 Worker 创建 MCP 会话池时自行读取部署配置，执行入口又逐个 Run 采集配置。现在从 Worker 的同一个配置对象构建运行快照和 MCP 会话限制，正常队列与单次模式都向执行器传入同一份快照。运行中仍会复查数据库中的当前授权。其余全局读取及用例迁移待继续。 |
| 2026-12-06 | ARCH-05 | #30 | Worker 会话池依赖移到模块层 | 本地 import-linter、AST、GitHub 工作流列表 | 1 条分层规则通过，函数内应用导入从 70 处降到 68 处，远端工作流仍为 0 | Worker 启动函数此前才导入 MCP 会话池和回收函数，现在依赖在模块头声明，分层检查可以直接分析。远端验收需要工作流发布后产生运行记录。 |
| 2026-12-06 | WS-10、VAL-01 | #46 | 同批开发样本复测 | 真实 DeepSeek 文本、Ollama 嵌入，32 位候选 | 原分批与混合 Top-8 均精确 15/16，均无误派，各漏派 1 条。文本请求 46 → 16，混合模式另有 18 次嵌入请求 | 「实现登录模块及代码层的单元测试」两种模式均只派给实现成员。「开车去有地方停吗」两种模式都召回停车成员，模型均发出澄清。目标部署的目录规模与样本仍待核对。 |
| 2026-12-06 | WS-03 | #43 | 真实进程中断后的保守结算 | 隔离 SQLite、迁移 108、独立 Worker 进程 | 预留进程提交后以退出码 17 直接中断。新进程确认 1 笔 300 Token 仍在，Worker 启动回收将其标为保守结算，晚到的 10 Token 不改账 | 此前同进程回归模拟未知响应。本轮拆成预留、确认、Worker 启动与复核进程，验证重启后仍按 300 Token 计费预算。Run、用户、组织级统一账本仍待实施，现有业务模型缺少组织归属。 |
| 2026-12-06 | RT-09 | #22、#15 | 公开 Skill 并发读取与发版 | 隔离 MySQL 8.4.9、真实连接、Skill 正式读取函数 | 4 个持有 v1 的读取事务在 v2 提交完成后仍全部打开，发版写入事务耗时 3 毫秒。SQLite 与 ASGI 定向回归另覆盖固定版本及撤权 | 原分析中的读路径加排他锁会串行。现在 4 个 Run 保持原版本不变，Skill 发布者可以同时推进当前版本。Tool、Skill 与 MCP 的统一撤权代次仍待实施。 |
| 2026-12-06 | RT-10 | #23 | Anthropic 实测条件复核 | 开发数据库、Anthropic SDK 定向回归 | 活跃连接 4 个，均为 OpenAI 兼容，活跃 Anthropic 模型为 0。Anthropic 稳定前缀及断点编码回归通过 | 开发环境已经留有 OpenAI 兼容连接的缓存 Token 和首 Token 对照。Anthropic 实测仍需可用连接才能记录第二轮缓存读入及首 Token 延迟。 |
| 2026-12-06 | WS-10、VAL-01 | #46 | 大目录 Top-K 对照及重复问句修正 | 32 个开发候选补合成候选至 500、1200，真实 DeepSeek 和 Ollama | 6 条样本在 K=4、8、12 的冷读和同句重复读取中均精确 6/6。修正后重跑 1200 候选 Top-8 仍为 6/6，重复请求的嵌入次数 30 → 6，文本请求仍为 6 次 | 「登录模块实现」以前同句第二次仍会把下一批能力摘要交给嵌入模型，消耗 9 次嵌入请求。固定关键词候选范围后，第二次只嵌入问题，候选向量直接复用。K 暂保留 8，待目标部署数据覆盖更多题型。开发目录最大 32，另一个本地 Docker 部署中只有 1 个活跃账号和 1 个启用 Agent。 |
| 2026-12-06 | 本轮交叉验证 | — | 迁移 108 与回归通过 | 隔离 SQLite、PostgreSQL 与开发 API | 全量回归 1263 通过、33 跳过、0 失败，耗时 15 分 41 秒。最新代码定向回归 210 通过、4 跳过，包含全量启动后补入的召回修正与 `StaticPool` 保护 | SQLite 与 PostgreSQL 结构检查、PostgreSQL 107 ↔ 108 升降级及 MySQL 升至 108 通过。开发库已升级至 108，`uv run yp dev` 健康检查 200。 |
| 2026-12-06 | WS-06 | #40、#49 | 翻页历史支持跨进程复用 | 迁移 109、真实开发 SQLite、隔离回归 | 在真实 60 轮对话中，用 `before_turn=41` 读取第二个 20 轮页，首次 11 条 SQL 含 1 次写入，独立进程重开 4 条 SQL、0 写入，游标一致 | 以前旧页只能在同进程复用。现在默认首页保留一个槽位，其他分页共用七个槽位。槽位碰撞时重建该页，单页仍限 128 KiB。测试撤回第 4 号成员后，旧游标失效，旧页的 9 条成员运行只返回 6 条。分页内容仍按修订失效，变更后首次读取时重建，领域事件直接更新正文待实施。 |
| 2026-12-06 | ARCH-04 | #31 | 审批有效期由 Worker 注入 | 执行器、审批恢复和 AG-UI | 30 项审批与交付定向回归通过，其中连续两次审批都通过有效期断言 | 以前每次创建审批直接读取平台默认的 86400 秒。现在对同一个 Run 注入 75 秒，首次审批和恢复后的第二次审批分别生成约 75 秒的期限，再按原流程完成。其余运行路径的配置读取待迁移。 |
| 2026-12-06 | ARCH-05 | #30 | 审批与交付依赖移到模块层 | 本地 import-linter、AST、GitHub 工作流列表 | 分层规则通过，应用内函数延迟导入从 68 处减至 66 处。远端工作流数量为 0 | 以前保存交付时才载入公开消息投影，用户作出审批决定时才载入会话授权服务。现在两项依赖在模块加载时声明。远端验收仍待工作流发布和执行。 |
| 2026-12-06 | VAL-01、WS-10 | #46 | 部署目录可按实际派发口径复测 | 开发 SQLite 和本地 Docker PostgreSQL | 开发库 6 个活跃账号，候选数为 0、0、0、0、5、32。Docker 库 1 个活跃账号，可路由候选数为 1 | 以前目录规模用临时查询统计，容易把默认模型不可用或未验证文本能力的 Agent 算进去。现在 `uv run python -m scripts.report_workspace_routing_catalog` 复用正式派发的候选查询，只输出按候选数分组的账号数。Top-8 的最终参数和派发准确率待目标部署的目录及标注样本验收。 |
| 2026-12-06 | RT-10 | #23 | 真实验收条件复核 | 开发连接和 Anthropic SDK | 4 个启用连接均为 OpenAI 兼容，启用的 Anthropic 模型为 0。Anthropic 稳定前缀与断点编码回归 1 项通过 | SDK 用例可核对动态上下文位于断点之后。第二轮命中 Token 和首 Token 延迟仍需通过可用的 Anthropic 连接采集。 |
| 2026-12-06 | 本轮交叉验证 | — | 迁移 109 与定向回归 | 隔离 SQLite、PostgreSQL、MySQL 和开发 API | 工作区、运行、MCP 与 AG-UI 联合回归 259 通过、2 跳过。提取候选查询后另跑工作区与保留期回归，35 项通过。SQLite、PostgreSQL、MySQL 108 ↔ 109 往返通过，SQLite、PostgreSQL 结构检查通过。Ruff、import-linter 和 `git diff --check` 通过 | 迁移 109 重建可再生成的历史页投影。开发库已升级，重启 `uv run yp dev` 后 API 和 Worker 健康端点均返回 200。 |
| 2026-12-06 | RT-09 | #22、#15 | `[x]` 已完成，本地验收通过 | 迁移 110，SQLite 和 MySQL 8.4.9 | `uv run pytest -q tests/test_mcp_tool_search.py -k 'worker_detects or dynamic_graph or search_paging'`。装载次数、撤销后中断及版本固定均通过。MySQL 有 4 个公开 Skill v1 读取事务同时保持打开，v2 发版事务耗时 4 毫秒 | 以前心跳重复复核正在执行的固定工具。现在首次已经核验的工具，接下来两次心跳只检查授权代次。回滚禁用时原代次有效，提交禁用后下一次心跳中断在途工具。调用前仍按工具 ID 核对实时授权。MySQL 和 SQLite 的相关写入按行递增，PostgreSQL 同一事务合并为一次递增。 |
| 2026-12-06 | WS-03 | #43、#58 | `[~]` 进行中，统一账本已接入普通 Run，待实现用户总额度 | 迁移 111，开发 Worker 和真实 DeepSeek | `uv run pytest -q tests/test_run_executor.py -k cost_budget`，1 项通过。真实 Run `9fe993de-87e5-4055-b4c3-cdaf232147eb` 预留 2139 Token，结算 1716 Token，账本保存所属用户和 USD 币种 | 普通 Run 此前只在运行记录中累计用量。现在它与成员、路由和汇总使用同一账本，完成后能同时查到原预留和实际扣账，失去租约的未知请求保留预留。降级至 110 会删除旧结构无法容纳的普通 Run 账本记录。按用户执行总额度仍待补，组织归属依赖 PRD-01 的组织或单位模型。 |
| 2026-12-06 | WS-06 | #40、#49 | `[x]` 已完成，分页与事务投影验收通过 | 迁移 112、113，SQLite、PostgreSQL 和 ASGI | `uv run pytest -q -s tests/test_workspace_chat.py -k 'history_page_batches or history_sources_redact'`，2 项通过。单轮 14 条 SQL，20 轮、每轮 3 人时 13 条，命中游标 4 条，独立连接池命中持久化页也是 4 条。开发库迁移回填了 67 个成员运行。 | 以前每次重建页面会从派发和 Run 源表取正文与成员状态。现在 SQLite、PostgreSQL 在写事务中同步更新消息、协同状态、汇总、补证和成员运行投影。把一个成员从已完成改为失败后，回滚保留旧状态，提交时旧游标失效，刷新显示失败。移除共享成员后，其 20 条记录从首页隐藏。MySQL 使用分页与批量授权的兼容路径。 |
| 2026-12-06 | ARCH-04 | #31 | `[~]` 进行中，附件和图配置已注入 | 执行器、附件及图运行回归 | 明确传入 1024 字节进行附件边界测试。运行时适配器直接构造、图检查点及 Anthropic 断点编码均由调用方提供图步数和附件限额 | 以前测试要改全局配置才能验证同轮附件上限，适配器直接构造时也会读取全局默认值。现在可直接注入 1024 字节，提取与累积共用该上限，1024 字节文件可读，1025 字节文件被拒绝。Worker 在构建图前传入固定的递归限制和附件上限。其余运行路径的全局配置读取仍待收拢。 |
| 2026-12-06 | ARCH-05 | #30 | `[~]` 进行中，模块依赖继续收拢 | Ruff、import-linter 与 AST | `uvx --from import-linter==2.5.2 lint-imports --no-cache`，1 条分层规则通过。函数内应用导入由上一轮 66 处降至 57 处 | 固定工具绑定和 Skill 包运行依赖的 MCP 授权函数现在在模块顶部声明，分层检查可以覆盖这些引用。工作流文件在本地工作区，GitHub Actions 流水线运行待验收。 |
| 2026-12-06 | RT-10 | #23 | `[~]` 进行中，待 Anthropic 真实缓存验收 | 开发 SQLite 和本地 Docker PostgreSQL | 开发库 4 个启用连接，Docker 库 1 个启用连接，均为 OpenAI 兼容类型 | 已保存 OpenAI 兼容供应商从 0 到 3840 个缓存命中 Token 的两轮对照，Anthropic 已覆盖 SDK 编码。采集 Anthropic 第二轮的缓存命中 Token 和首 Token 延迟需要可用的 Anthropic 连接。 |
| 2026-12-06 | WS-10 | #46 | `[~]` 进行中，待目标部署确认 Top-K 与分批策略 | 32 个真实候选，16 条标注样本，真实 DeepSeek 和 Ollama | `uv run python -m scripts.evaluate_workspace_routing` 执行两种模式。精确匹配均为 15/16，误派均为 0，漏派各 1，失败均为 0。文本调用 47 → 17，混合模式增加 18 次嵌入调用，每条完成样本的平均请求数 2.94 → 2.19。 | 以前需要临时脚本重建候选及计数。现在评测直接调用工作区的候选加载和语义路由，分批与混合两次均按需求、实现、独立验收的顺序派发三阶段样本。「开车去有地方停吗」两种模式都未派发，混合模式的停车成员进入了 Top-8。目标部署的目录和标注样本仍待验收。 |
| 2026-12-06 | VAL-01 | #46 | `[~]` 进行中，待采集目标部署目录和标注样本 | 本地工作区 | `uv run python -m scripts.evaluate_workspace_routing`。32 个真实候选，分批与混合模式均精确匹配 15/16，误派 0 | 开发评测覆盖 16 条样本及多阶段顺序。目标部署待复测精确匹配率、误派率、漏派率和每轮模型请求数。 |
| 2026-12-06 | 本轮交叉验证 | — | 迁移 110–113 与定向回归 | SQLite、PostgreSQL、MySQL 和开发服务 | 运行时、工作区、模型重试等联合 233 通过、7 跳过，提取候选读取后工作区及保留期另 35 项通过。三种数据库完成迁移往返，SQLite 和 PostgreSQL 的 `alembic check` 通过。Ruff、import-linter 和 `git diff --check` 通过 | 开发库已升至 113，`uv run yp dev` 的 API 与 Worker 健康检查均正常。真实 60 轮对话的第二页首次执行 11 条 SQL，跨进程复用时执行 4 条 SQL、0 写入，游标相同。 |
| 2026-12-06 | ARCH-04 | #31 | `[~]` 进行中，审批和 MCP 已注入，待收拢其余运行时全局配置 | 执行器、审批与 MCP 回归 | 运行时和审批联合 186 通过、2 跳过。注入动态目录、MCP 接收上限和附件限制后，相关专项 33 通过、2 跳过 | 以前测试要改全局配置才能切换动态目录和强制审批。现在可以给同一个 Run 注入动态目录和 8192 字节的接收限制。运行前、执行前和心跳共用传入的审批约束来源。测试把该来源从允许直接调用切换为强制审批后，下一次心跳取消了在途工具。中间件构造有 3 个参数，仍有全局配置依赖的运行路径待迁移。 |
| 2026-12-06 | ARCH-05 | #30 | `[~]` 进行中，本地分层通过，待 GitHub Actions 验收 | Ruff、import-linter、MCP 连接与审批回归 | 路由及审批回归 45 通过、7 跳过，函数内应用导入从 57 降至 45，1 条分层规则通过 | 以前首次进入 MCP 同步或共享入口才加载相应服务。现在目录、同步、凭据读取和共享服务在模块顶部声明。GitHub Actions 运行仍待验收。 |
| 2026-12-06 | 本轮全量回归 | — | 迁移 113 全量通过 | 隔离 SQLite、开发配置 | `uv run pytest -q`，1263 通过、33 跳过。后续配置注入与路由入口调整分别通过专项回归 | 较早启动的 112 测试进程遇到迁移文件变更，两条结构回归报错。在 113 全量运行和独立复跑中，这两条均通过。 |
| 2026-12-06 | ARCH-04 | #31 | `[~]` 进行中，检查点配置已注入，待收拢其余运行时全局配置 | 本地工作区 | `uv run pytest -q tests/test_runtime_checkpoint.py -k postgres_checkpoint`，隔离 PostgreSQL 上 2 项通过，覆盖缺连接地址和审批恢复。会话分支与数据库定向回归 7 通过、2 跳过 | 以前 Worker 初始化、图执行、过期租约补偿分别读取全局检查点配置。现在三者共用 Worker 入口捕获的配置。用同一 PostgreSQL 配置关闭连接后重新打开，恢复原审批并继续得到工具结果。测试缺少连接地址时可直接传空 DSN。 Worker 并发与退出测试另注入 2 个运行槽、0.5 秒退出宽限、独立附件目录及关闭 Redis 的配置，无需修改全局配置。并发、退出、异常检查点和独立进程崩溃专项 4 项通过。 |
| 2026-12-06 | WS-03 | #43、#58 | `[~]` 进行中，用户日 Token 额度已实现，组织额度待 PRD-01 | 迁移 114，本地工作区 | `uv run pytest -q tests/test_workspace_chat.py -k user_daily`，1 项通过。SQLite、PostgreSQL、MySQL 113 ↔ 114 通过，SQLite 和 PostgreSQL 的 `alembic check` 通过。MySQL 同用户并发预留 70 + 70 时只通过一笔 | 以前普通 Run 和工作区分开判断额度，同一用户可叠加使用。现在用户日额度为 100 时，普通 Run 先预留 70，再并发申请两笔 25，只有一笔获准。普通 Run 实际用掉 30 后，释放的 40 可供汇总使用。跨日收到用量时调整原记账日，未知结果保留额度。用隔离的真实开发库副本执行 DeepSeek，500 Token 日额度下预留 436、结算 326。下一笔超过可用额度，实际发送给供应商的请求数为 0。 |
| 2026-12-06 | 本轮交叉验证 | — | 迁移 114 与定向回归通过 | 本地工作区 | `uv run pytest -q tests/test_workspace_chat.py tests/test_workspace_retention.py tests/test_runtime_checkpoint.py tests/test_session_branches.py tests/test_run_executor.py tests/test_worker_monitor.py tests/test_image_context.py tests/test_agent_sessions.py tests/test_db_schema.py`，178 通过、7 跳过。Ruff 和 import-linter 通过 | 开发 SQLite 已升级到 114，重启 `uv run yp dev` 后 API 与 Worker 健康检查均返回 200。用户日额度在隔离验证进程中启用。 |
| 2026-12-06 | ARCH-05 | #30 | `[~]` 进行中，应用内延迟导入降至 28 处，待 GitHub Actions 验收 | 本地工作区 | `uv run pytest -q tests/test_ag_ui.py tests/test_agents.py tests/test_knowledge.py tests/test_run_api.py tests/test_skill_packages.py tests/test_mcp_connections.py tests/test_user_tools.py`，107 通过、7 跳过。AST 统计 45 → 28，`uvx --from import-linter==2.5.2 lint-imports --no-cache` 通过 | 以前首次读取 Skill 资源预览、应用 MCP 工具升级、处理会话审批或重试知识索引时才导入对应服务。现在这六个 API 模块统一在文件头声明依赖，首次请求直接使用已装载的服务。本地工作流对应的 GitHub Actions 运行待验收。 |

</details>

### 13.10 交互优化

| 交互 | 状态 | 实现前后对比与验证 |
| --- | --- | --- |
| MCP 工具发现与检查更新 | 已完成 | 以前发现 30 个函数、其中 8 个已发布时，其余 22 个需要逐个发布。现在「一键添加全部」批量发布这 22 个私有工具，逐项显示结果。「一键检查更新」打开连接级预览，勾选后可确认发布或停用。浏览器在 4 种视口通过，130 项用例按 128 和 2 项提交，覆盖同请求重试和单项失败。连接浏览器回归 144 项断言通过，后端同步回归 17 项通过。见 `web/src/McpConnections.tsx`、`web/src/McpToolSync.tsx` 和 `web/scripts/verify-mcp-sync.mjs`。 |
| Agent 对话发送与附件 | 已完成 | 以前输入消息后，「发送」文字被输入提示的灰色样式覆盖，浏览器测得浅色主题文字与蓝色按钮对比度约 1.11:1。现在提示样式只作用于提示文字，按钮采用主题的主色文字。附件入口与能力选择器使用不同的 React key，主题切换后只剩一个附件入口，附件文字在悬停与拖入时也清晰可见。Chrome 对话回归 184 项断言通过，覆盖浅色与深色下的按钮对比度，附件上传回归 52 项通过。见 `web/src/Sessions.tsx`、`web/src/styles/sessions.css` 和 `web/scripts/verify-chat.mjs`。 |
