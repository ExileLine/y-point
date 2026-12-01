# Agent 记忆设计调研

调研日期为 2026-12-01。Y-Point 已实现的接口和产品行为见[个人记忆契约](personal-memory.md)。

## Anthropic 的记忆分层

| 层 | 职责 | Y-Point 对应能力 |
| --- | --- | --- |
| 会话记录 | 保留事件及原始证据，供按需搜索和回查 | 会话历史和 Run 中可见的用户消息 |
| 记忆笔记 | 把值得复用的信息整理成可独立管理的条目 | IT-04 管理的手动记忆和 IT-06 提炼记忆 |
| 派生表示 | 按主题聚合分散证据，并提供返回来源的路径，比如 Wiki | 可在验证跨会话聚合需求后评估 |
| 预先注入的上下文 | 用有限上下文空间提供下一次运行最可能需要的信息 | IT-06 首次模型请求的少量相关记忆，IT-05 提供按需查找 |

Anthropic 把后台回看会话、校验旧笔记、更新主题表示和选择注入内容的工作称为 *dreaming*。文中的 Pokémon 案例通过回查会话记录修正了写错的位置笔记。正文也讨论了时机的取舍。当场记笔记能尽快用于后续对话，但占用当前任务的注意力。后台整理更适合跨会话复核，结果会滞后，而且会消耗计算资源。 [1]

Anthropic 的 Cookbook 演示了夜间处理已完成会话。何时运行、读取哪些会话、采用什么模型和提炼指令，由应用配置。Anthropic 在 CL-Bench 上也发现，「只记录失败」这一固定写入规则削弱了两款较强模型从记忆中获得的收益，较早的模型则可能受益于更明确的使用指导。对 Y-Point 的启发是分别配置触发范围和内容判断，用自己的模型和偏好样本衡量放宽句式后的效果。 [1][9]

在约 35 万份内部文件、25 道问题的实验中，全文搜索得分 53%，成熟 Wiki 单独使用的最佳得分是 48%，Wiki 和搜索结合为 61%，作者报告组合路径每题约节省 2 万 token。结果按满足评分标准的比例计算，Wiki 本身还需要构建和维护成本。另一项主要靠单篇文档查词的任务中，Wiki 没有显示出明确增益，另一个实验里的 Wiki 体积达原文的 1.77 倍。Y-Point 可以用本地跨会话样本验证主题聚合的价值，再决定是否维护这一层。 [1]

## 项目清单与评测

Awesome AI Memory 将集成记忆层、Agent 记忆工具、检索和存储方案、论文及评测集中在一份清单里。原论文 TriMem 同时维护带来源标识的对话片段、可检索的原子事实和汇总画像。这为 Y-Point 如何保留原话、用小条目检索、在必要时聚合多条证据提供了参考。各条目对应各自的数据集和实验设置。 [2][3]

HaluMem 分别测提取、更新和问答，以定位错误出现在哪一步。LongMemEval 覆盖信息提取、跨会话推理、时间推理、事实更新和无依据时拒答。Y-Point 可以在评测样本中分别核对「哪段原话进了候选」「写入了什么」「检索到什么」「实际注入哪个版本」和「最终回答是否采用」。 [4][5]

## Claude Code 的产品实践

第三方分析整理了会话摘要、项目 Auto Memory、子 Agent 持久记忆和按需召回等路径。Claude Code 官方文档确认，项目 Auto Memory 在会话启动时加载 `MEMORY.md` 的前 200 行或 25 KB，以先到的限制为准，详细主题文件按需读取。用户可用 `/memory` 查看、编辑或删除。子 Agent 可选择 `user`、`project` 或 `local` 范围，其持久记忆受 Auto Memory 总开关控制。 [6][7][8]

第三方文章中的 10,000 / 5,000 token 和 3 次工具调用属于它分析的 **Session Memory** 摘要逻辑。轻量模型选文件、后台调用链、启动快照和内部特性标记也属于该报告描述的实现细节。Y-Point 可以借鉴「简短入口、详情按需读取」和「作用域明确」，用现有账号归属与 Agent 授权约束实际读取。 [6][7][8]

## 对 Y-Point 的建议

1. **先改写入判断。** IT-06 的 `_eligible_statement()` 在模型调用前和返回证据校验时都要求固定句式。两处同步调整，让本地按可见来源、开关、敏感内容和预算筛选最小输入片段，由后台模型判断是否属于用户本人、长期有效、可复用的工作偏好。继续核验原话归属和完整性。例如「发给我的项目周报有固定格式。风险放第一节。能帮我整理这份吗？」需要把前两句当作相邻证据评估。若首版仍要求一个独立证据句，先覆盖「项目周报给我时，风险固定放第一节。能整理一下吗？」这样的表达。 [1][4][本地实现](../app/services/memory_extraction.py)
2. **保留发布和读取的服务端约束。** 继续记录来源、作用域和版本，发布时复核账号、Agent、提炼开关及代次。涉及相反的新偏好，例如「周报风险放第一节」改为「从下周起风险放最后」，先保留用户更正和现有冲突规则，再评估是否需要可确认的替代版本。撤权、删除、过期和彻底清除应让相应条目及其派生表示同步失效。 [1][4][契约](personal-memory.md)
3. **分别评估按需检索和自动注入。** IT-05 有工具检索和请求装配复核两步，IT-06 以提炼条目的标题做自动匹配。用「周报签名」「每周汇报怎么落款」这类改写测授权范围内的召回，必要时比较关键词、标题与正文结合、轻量语义重排。继续限制注入条数和输入空间，并在处理过程标明实际注入的版本。 [1][5][7][契约](personal-memory.md)
4. **用固定样本评估再扩范围。** 样本包含隐含的稳定偏好、偏好句夹在问句旁、一次性指令、转述他人、相反的新偏好、无匹配和用户间隔离。分别比较提炼精确率/召回率、证据正确率、误写或错误覆盖、检索命中率、错误注入率、最终采用率、模型请求次数及输入 token。先用合成或脱敏样本对比，再按用户开关和实际供应商做受控验证。 [4][5][迭代计划](../y-point-agent-platform-iteration-plan.md#it-06异步提炼受控注入与生命周期m73m74)

## 来源

- [1] [Anthropic. The components of agent memory](https://www.anthropic.com/research/components-of-agent-memory)。
- [2] [XiaomingX. Awesome AI Memory](https://github.com/XiaomingX/awesome-ai-memory)。
- [3] [Sun 等. Rethinking How to Remember: Beyond Atomic Facts in Lifelong LLM Agent Memory](https://arxiv.org/abs/2605.19952)。
- [4] [Chen 等. HaluMem: Evaluating Hallucinations in Memory Systems of Agents](https://arxiv.org/abs/2511.03506)。
- [5] [Wu 等. LongMemEval: Benchmarking Chat Assistants on Long-Term Interactive Memory](https://arxiv.org/abs/2410.10813)。
- [6] [liuup. Claude Code Agent Memory 源码分析](https://github.com/liuup/claude-code-analysis/blob/main/analysis/04-agent-memory.md)。
- [7] [Claude Code 官方文档. How Claude remembers your project](https://code.claude.com/docs/en/memory)。
- [8] [Claude Code 官方文档. Create custom subagents](https://code.claude.com/docs/en/sub-agents#enable-persistent-memory)。
- [9] [Anthropic. Dreaming with a dynamic workflow](https://platform.claude.com/cookbook/managed-agents-cma-dreaming-with-a-dynamic-workflow)。
