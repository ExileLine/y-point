import { useState, type ReactNode } from "react";
import { Alert, Button, Checkbox, Form, Input, InputNumber, Select, Space, Switch, Typography, type FormInstance } from "antd";
import { toolDisplayName, type Agent, type AgentDraft, type AgentModelOption } from "../api";
import { HistoryPanel } from "../components/PromptHistory";
import ModelSelector from "../components/ModelSelector";
import { callabilityNotice, callabilityText, checkedTime } from "../components/ToolCallability";
import { McpConnectionPicker } from "../McpConnectionAccess";
import { AgentToolUpgrades } from "../McpToolSync";
import type { RuntimeLimits } from "../runtime-limits";
import type { useStudioDirectories } from "./useStudioDirectories";
import { artifactToolOptions, studioSections, type StudioSection } from "./studio-draft";

export function modelLabel(id: number, models: AgentModelOption[]) {
  return models.find(model => model.id === id)?.display_name || `模型 #${id}`;
}

function DirectoryAlert({ query, label }: {
  query: { error: string; refresh: () => Promise<void> };
  label: string;
}) {
  return query.error ? <Alert type="warning" showIcon message={`${label}加载失败：${query.error}`}
    action={<Button size="small" onClick={() => void query.refresh()}>重试</Button>} /> : null;
}

function StudioSectionPanel({ name, current, children }: {
  name: StudioSection;
  current: StudioSection;
  children: ReactNode;
}) {
  const { label, description } = studioSections[name];
  return <section id={`studio-section-${name}`} aria-labelledby={`studio-heading-${name}`} hidden={name !== current}>
    <header className="studio-section-heading">
      <h2 id={`studio-heading-${name}`} tabIndex={-1}>{label}</h2>
      <p>{description}</p>
    </header>
    {children}
  </section>;
}

export default function StudioFields({ agent, draft, limits, section, form, directories, saving, dirty, onOpenMemory, onToolsUpgraded }: {
  agent: Agent | null;
  draft: AgentDraft;
  limits: RuntimeLimits;
  section: StudioSection;
  form: FormInstance<AgentDraft>;
  directories: ReturnType<typeof useStudioDirectories>;
  saving: boolean;
  dirty: boolean;
  onOpenMemory: () => void;
  onToolsUpgraded: () => void;
}) {
  const [historyOpened, setHistoryOpened] = useState(false);
  const { models, toolDirectory, skills, knowledge } = directories;
  const tools = toolDirectory.data.user_tools;
  const selectedToolIds = draft.tool_ids ?? [];
  const selectedModel = models.data.find(model => model.id === draft.default_model_id);
  const modelOptions = models.data.map(model => ({
    value: model.id,
    disabled: model.selectable === false || models.loading || Boolean(models.error),
    label: model.selectable === false
      ? `${model.display_name} · ${model.notice || "暂不可用"}` : model.display_name,
  }));

  const selectedSkills = draft.skill_ids ?? [];
  const skillOptions = skills.data.filter(item => item.enabled && item.current_version > 0).map(item => ({
    value: item.id, label: `${item.name} · 当前发布 v${item.current_version}`,
    disabled: (skills.loading || Boolean(skills.error)) && !selectedSkills.includes(item.id),
  }));
  for (const id of selectedSkills) {
    if (!skillOptions.some(item => item.value === id)) skillOptions.push({
      value: id, label: `Skill #${id} · ${skills.loading || skills.error ? "状态待核对" : "当前不可用"}`, disabled: false,
    });
  }

  const selectedKnowledge = draft.knowledge_base_ids ?? [];
  const knowledgeOptions = knowledge.data.map(item => ({
    value: item.id, label: `${item.name}${item.active_index_id === null ? " · 未发布索引" : ""}`,
    disabled: (knowledge.loading || Boolean(knowledge.error)) && !selectedKnowledge.includes(item.id),
  }));
  for (const id of selectedKnowledge) {
    if (!knowledgeOptions.some(item => item.value === id)) knowledgeOptions.push({
      value: id, label: `知识库 #${id} · ${knowledge.loading || knowledge.error ? "状态待核对" : "当前不可访问"}`, disabled: false,
    });
  }

  return <>
    <StudioSectionPanel name="basic" current={section}>
        <Form.Item name="name" label="名称" rules={[{ required: true, whitespace: true, message: "请输入名称" }]}>
          <Input maxLength={128} showCount />
        </Form.Item>
        <Form.Item name="description" label="描述"><Input.TextArea rows={3} maxLength={1024} showCount /></Form.Item>
        <Form.Item name="workspace_aliases" label="工作区别名" extra="用于在工作区匹配此 Agent，最多 8 个。" rules={[{ validator: async (_, aliases?: string[]) => {
          if (aliases?.some(alias => !alias.trim() || alias.trim().length > 64)) throw new Error("每个别名须为 1 至 64 个字符");
        } }]}>
          <Select mode="tags" maxCount={8} placeholder="输入别名后按回车" />
        </Form.Item>
        <Form.Item name="workspace_ledger" label="负责台账" extra="财务对账时用于核对本成员交付的原值来源。">
          <Input maxLength={128} placeholder="例如销售台账" />
        </Form.Item>
        <Form.Item name="welcome_message" label="欢迎语"><Input.TextArea rows={3} maxLength={2048} /></Form.Item>
        <Form.Item name="enabled" label="启用" valuePropName="checked"><Switch /></Form.Item>
    </StudioSectionPanel>
    <StudioSectionPanel name="model" current={section}>
      <DirectoryAlert query={models} label="模型目录" />
      {!models.loading && !models.error && !models.data.some(model => model.selectable !== false) &&
        <Alert type="info" showIcon message="暂无已验证文本能力的可选模型" />}
      <Form.Item name="default_model_id" label="默认模型"
        extra="默认模型用于新建会话。已有会话可在对话页切换模型。" rules={[{ required: true, message: "请选择模型" }]}>
        <ModelSelector loading={models.loading} options={modelOptions} missingLabel={models.loading || models.error ? "状态待核对" : "当前不可用"}
          placeholder="选择已验证文本能力的模型" />
      </Form.Item>
      {selectedModel?.context_window != null && <p className="studio-field-note">
        上下文窗口 {selectedModel.context_window.toLocaleString()} Token
      </p>}
      {selectedModel?.notice && <Alert type="warning" showIcon message={selectedModel.notice} />}
          <Form.Item name="temperature" label="生成温度" extra="必填，范围 0–2；影响生成随机性，不控制输出长度或超时，供应商可能有额外限制。" rules={[{ required: true }]}><InputNumber min={0} max={2} step={0.1} precision={2} stringMode className="agent-number-input" /></Form.Item>
          <Form.Item name="max_output_tokens" label="最大输出 Token" dependencies={["default_model_id"]} extra="清空后使用供应商默认额度，不保证用满模型最大输出能力；思考和工具参数也可能消耗额度。Anthropic 要求填写，模型上限和单次超时仍生效。" rules={[{ type: "number", min: 1, max: limits?.max_output_tokens }, { validator: async (_, value) => {
            const model = models.data.find(item => item.id === form.getFieldValue("default_model_id"));
            if (value != null && model?.context_window && Number(value) + 1024 > model.context_window &&
              (value !== agent?.max_output_tokens || model.id !== agent?.default_model_id)) throw new Error("输出上限需为上下文保留至少 1024 Token");
          } }]}><InputNumber placeholder="留空由供应商决定" min={1} max={limits?.max_output_tokens} precision={0} className="agent-number-input" /></Form.Item>
          <Form.Item name="thinking_mode" label="模型思考模式" rules={[{ required: true }]} extra="默认跟随供应商，不等于关闭思考。长时间思考会消耗输出额度与单次调用时间；显式启闭需兼容服务支持 enable_thinking，关闭思考不影响工具权限。">
            <Select options={[{ value: "auto", label: "跟随模型" }, { value: "enabled", label: "启用思考" }, { value: "disabled", label: "关闭思考" }]} />
          </Form.Item>
    </StudioSectionPanel>
    <StudioSectionPanel name="prompt" current={section}>
      <Form.Item name="system_prompt" label="系统指令"
        extra={agent ? `已保存 v${agent.prompt_version ?? 1}${draft.system_prompt !== agent.system_prompt ? " · 草稿有修改" : ""}` : undefined}>
        <Input.TextArea className="studio-prompt" autoSize={{ minRows: 12, maxRows: 22 }} maxLength={32768} showCount />
      </Form.Item>
      {agent && <details className="studio-disclosure" onToggle={event => {
        if (event.currentTarget.open) setHistoryOpened(true);
      }}>
        <summary>版本历史与评测</summary>
        {historyOpened && <HistoryPanel key={agent.prompt_version ?? 1} agentId={agent.id} latest={agent.prompt_version ?? 1} />}
      </details>}
    </StudioSectionPanel>
    <StudioSectionPanel name="tools" current={section}>
      <Form.Item name="artifact_tools" label="内置文件生成工具">
        <Checkbox.Group options={artifactToolOptions} />
      </Form.Item>
        <Space wrap>
          <Button size="small" loading={toolDirectory.loading} onClick={() => void toolDirectory.refresh()}>刷新工具状态</Button>
          <Typography.Text type="secondary">{toolDirectory.loading ? "正在核对工具状态…" : `目录查询时间：${checkedTime(toolDirectory.loadedAt)}`}</Typography.Text>
        </Space>
        {toolDirectory.error && <Alert type="warning" showIcon message={`工具目录加载失败：${toolDirectory.error}`} description="已有选择及上次成功结果已保留，状态可能过期；请刷新工具状态后重试，也可移除关联。" />}
        <Form.Item name="tool_ids" label="Tool" extra={`目录展示当前发布版本的预检；现有关联保持固定版本，下方可检查并升级已保存的关联。${callabilityNotice} 不按固定数量限制；实际执行前按工具 Schema、系统提示、历史、附件及输出预留核对上下文预算。部署启用 MCP 按需加载时，模型先搜索本轮授权集合，再加载匹配工具的参数声明。`}>
          <Select mode="multiple" loading={toolDirectory.loading} optionFilterProp="label" placeholder="选择可用 Tool"
            options={[...tools.map(item => ({ value: item.id,
              disabled: (!item.callability || item.callability.status === "blocked" || toolDirectory.loading || Boolean(toolDirectory.error)) && !selectedToolIds.includes(item.id),
              label: `${toolDisplayName(item)} · 当前发布 v${item.current_version} · ${callabilityText(item.callability)} · ${item.description}` })),
              ...selectedToolIds.filter(id => !tools.some(item => item.id === id)).map(id => ({ value: id,
                label: `工具 #${id} · ${toolDirectory.loading || toolDirectory.error ? "状态待核对，保留原关联" : "当前不可访问"}` }))]} />
        </Form.Item>
        {selectedToolIds.length > 0 && <details className="studio-disclosure"><summary>查看已选 Tool 的当前发布状态</summary>{selectedToolIds.map(id => {
          const tool = tools.find(item => item.id === id);
          return <Typography.Paragraph key={id}>
            <Typography.Text strong>{tool ? `${toolDisplayName(tool)} · 当前发布 v${tool.current_version}` : `工具 #${id}`}</Typography.Text><br />
            {tool ? <>{callabilityText(tool.callability)}<br />判断时间：{checkedTime(tool.callability_checked_at)}</>
              : toolDirectory.loading || toolDirectory.error ? "状态待核对，原关联已保留。" : "当前不可访问，请所有者授权或移除此工具。"}
          </Typography.Paragraph>;
        })}</details>}
      {agent && <AgentToolUpgrades agentId={agent.id} onChanged={onToolsUpgraded} disabled={dirty || saving} showPinnedVersions />}
      {agent && dirty && <p className="studio-field-note">保存草稿后可升级工具版本。</p>}
    </StudioSectionPanel>
    <StudioSectionPanel name="mcp" current={section}>
        <Form.Item name="mcp_connections" label="MCP 连接工具" extra="仅关联明确选择的已发布工具；远端新增工具不会自动加入。与直接 Tool 选择相同版本时去重，可在 Tools 中检查已保存关联的升级。"
          rules={[{ validator: async (_, value?: AgentDraft["mcp_connections"]) => { if ((value || []).some(group => !group.tools.length)) throw new Error("请为每个连接选择至少一个工具，或移除该连接"); } }]}>
          <McpConnectionPicker active />
        </Form.Item>
    </StudioSectionPanel>
    <StudioSectionPanel name="skills" current={section}>
      <DirectoryAlert query={skills} label="Skill 目录" />
      <Form.Item name="skill_ids" label="Skill" extra="保存绑定时由服务端固定 Skill 的已发布版本。">
        <Select mode="multiple" maxCount={16} loading={skills.loading} optionFilterProp="label"
          placeholder="选择已发布的 Skill" options={skillOptions} />
      </Form.Item>
    </StudioSectionPanel>
    <StudioSectionPanel name="knowledge" current={section}>
      <DirectoryAlert query={knowledge} label="知识库目录" />
        <Form.Item name="knowledge_base_ids" label="知识库" extra="最多 8 个；Agent 共享不会扩大知识库权限，接收方需要单独授权。未发布索引的资料暂不参与检索。">
          <Select mode="multiple" maxCount={8} loading={knowledge.loading} optionFilterProp="label" placeholder="关联可访问的知识库"
            options={knowledgeOptions} />
        </Form.Item>
        <Form.Item name="knowledge_mode" label="知识回答模式" rules={[{ required: true }]} extra="智能融合按需检索。仅知识库展示经过校验的本轮检索原文，证据不足时提示补充资料。保存后应用于新提交的消息。">
          <Select options={[{ value: "auto", label: "智能融合 · 按需检索" }, { value: "knowledge_only", label: "仅知识库 · 引用资料原文" }]} />
        </Form.Item>
    </StudioSectionPanel>
    <StudioSectionPanel name="memory" current={section}>
      <p>记忆设置属于当前账号。提炼开关决定是否从对话生成记忆，使用开关决定是否在后续对话中检索相关记忆。每条记忆可以限定 Agent 范围。</p>
      <Button onClick={onOpenMemory}>管理个人记忆</Button>
    </StudioSectionPanel>
    <StudioSectionPanel name="runtime" current={section}>
          <p>保存后仅影响新提交的任务，当前运行使用提交时的参数。每次模型与工具调用独立计时，整轮不设总时限。单次工具取当前填写值与对应部署时限的较小值：MCP {limits.mcp_call_timeout_seconds} 秒、知识库检索 {limits.knowledge_search_timeout_seconds} 秒、脚本 {limits.script_execution_timeout_seconds} 秒。供应商请求超时独立生效；每次执行最多 {limits.recursion_limit} 个图步骤。</p>
          <div className="agent-form-pair">
            <Form.Item name="model_timeout_seconds" label="单次模型超时（秒）" extra="留空不设置平台单次调用倒计时，使用供应商连接的请求超时及上游限制；填写时包含思考、正文和工具参数生成，历史摘要也使用此值。"><InputNumber placeholder="留空跟随供应商" min={1} max={limits?.max_model_timeout_seconds} precision={0} className="agent-number-input" /></Form.Item>
            <Form.Item name="tool_timeout_seconds" label="单次工具超时（秒）" extra="必填；MCP、知识检索和脚本还受各自部署时限约束，仅调大此值可能仍会提前超时。" rules={[{ required: true }]}><InputNumber min={1} max={limits?.max_tool_timeout_seconds} precision={0} className="agent-number-input" /></Form.Item>
          </div>
          <div className="agent-form-pair">
            <Form.Item name="max_model_calls" label="模型调用上限" extra="留空不设本轮次数上限；历史摘要、连接重试和内部纠正回合也计数。"><InputNumber min={1} max={100} precision={0} className="agent-number-input" /></Form.Item>
            <Form.Item name="max_tool_calls" label="工具调用上限" extra="留空不设本轮次数上限；Skill 文件读取与失败调用也计数。"><InputNumber min={1} max={100} precision={0} className="agent-number-input" /></Form.Item>
          </div>
          <Form.Item name="max_total_tokens" label="每轮总 Token 上限" extra="留空不设本轮累计上限；填写后累计每次请求的输入和输出，反复发送的历史也计入。依赖供应商用量报告，单次请求可能越过剩余额度。"><InputNumber min={1} max={10000000} precision={0} className="agent-number-input" /></Form.Item>
          <Form.Item name="max_estimated_cost" label="每轮估算成本上限" extra="留空不设本轮成本上限；按模型价格和币种估算，需配置完整价格并能取得用量。单次请求可能越过剩余额度，不等于供应商账单硬限额。"><InputNumber min={0.000001} precision={6} stringMode className="agent-number-input" /></Form.Item>
    </StudioSectionPanel>
  </>;
}
