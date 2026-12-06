# Workflow

[文档总览](README.md) · [工作区对话](ag-ui.md#工作区指定-agent-对话) · [运行与追踪](runs-and-sessions.md#执行历史与-execution-trace)

Workflow 将可重复的任务保存为固定顺序的 Agent 步骤。例如，可以让第一个 Agent 从知识库提取数据，由第二个 Agent 根据前序交付核对差异并出具报告。

## 创建、发布与运行

1. 打开「工作区 → Workflow」，点击「新建 Workflow」。填写名称，选择交付契约，按顺序配置 1～20 个步骤，每步选择一个本人或获共享的启用 Agent，并填写该步任务。
2. 保存草稿后发布。发布时会检查成员权限、启用状态和默认模型可用性。后续编辑只更新草稿，重新发布后才会更新可执行版本。
3. 点击运行，填写本次任务的原始需求。服务端把当前发布版本、需求及步骤依赖保存到新工作区线程。打开该对话可以观察轮次、处理审批、查看成员交付和 Run 详情。

当前由 Workflow 目录发起运行。Agent 会话和工作区对话暂无直接调用发布版 Workflow 的入口。自动匹配和多方协作生成当轮分工和执行记录，生成的分工不会自动保存为 Workflow。

## 执行与变更边界

- 发布快照固定流程名称、交付契约、步骤顺序、Agent ID 和每步指令。运行时按当前的 Agent 配置创建各步 Run，执行过程沿用各资源的授权及版本规则。
- 默认采用通用交付。选用财务对账后，成员收到结构化原值要求，整轮完成后由服务端复算并汇总。未记录交付契约的早期草稿和发布快照按通用交付处理。
- 同一指标、期间、单位和口径下支持多方复算。例如「2026年11月」和「2026-11」的「人民币」记录可以同组比较，填写 1.2万、12,480 和 ¥12480 时，第一方减第二方为 -480。原值解析失败会标出原答行号，每轮超过 20 个复算项目时会列出待核实项目。
- 当发布步骤的调用上界超过整轮限额时，Workflow 编辑页显示预算提示。每个步骤最多按 12 次估算，财务对账汇总再计 1 次。管理员可设置 `WORKFLOW_MAX_MODEL_CALLS`，未设置时使用工作区的整轮上限。
- 每一步都收到原始需求和自己的任务。Worker 按依赖顺序领取，后续步骤在权限允许时获得前序交付。工作区整轮预算、取消与工具审批继续生效。
- 每次新运行创建独立工作区对话。重复提交同一请求 ID 和相同内容返回原线程。复用该 ID 修改请求内容，或请求已被替换的发布版本，均返回冲突。修改草稿或重新发布不改写已经启动的轮次。
- 每位登录用户只读写自己拥有的 Workflow。共享的是 Agent 的使用权，运行仍须通过当前权限和模型校验。部署停用 `WORKSPACE_CHAT_DISPATCH_ENABLED` 时，新执行返回 503。

## 接口

以下路径均以 `/api/v1` 为前缀。浏览器和直接调用方的认证方式见 [认证与授权](authentication-and-models.md)。

| 方法与路径 | 请求与结果 |
| --- | --- |
| `GET /workflows` | 按 ID 倒序返回当前用户的目录摘要，每页最多 20 条，使用 `next_before` 作为下一页的 `before`。 |
| `POST /workflows` | 用 `name` 和 `steps` 创建草稿。`delivery_contract` 支持 `general`（默认）或 `reconciliation`。每个步骤包含 `agent_id` 与 `task`。 |
| `GET /workflows/{workflow_id}` | 读取草稿和最新发布快照。其他用户的记录按不存在处理。 |
| `PUT /workflows/{workflow_id}` | 提交草稿内容及 `expected_version`。版本冲突返回 409。 |
| `POST /workflows/{workflow_id}/publish` | 按 `expected_version` 发布草稿。 |
| `POST /workflows/{workflow_id}/execute` | 提交 `published_version`、UUID 格式的 `request_id` 和 `input`，返回 `thread_id`、`turn` 与 `published_version`。 |

部署前应用数据库迁移，验证入口见 [数据库迁移与测试](testing.md)。
