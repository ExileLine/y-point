import type { Agent, AgentDraft, ArtifactTool } from "../api";
import type { RuntimeLimits } from "../runtime-limits";

export const artifactToolOptions: { label: string; value: ArtifactTool }[] = [
  { label: "文本与 Markdown", value: "create_text_artifact" },
  { label: "Word 与 PDF", value: "create_document_artifact" },
  { label: "Excel", value: "create_spreadsheet_artifact" },
  { label: "PowerPoint", value: "create_presentation_artifact" },
];

export const studioSections = {
  basic: { label: "基本信息", description: "设置 Agent 的身份、欢迎语与工作区匹配方式。", fields: {
    name: "名称", description: "描述", workspace_aliases: "工作区别名", workspace_ledger: "负责台账", welcome_message: "欢迎语", enabled: "启用状态",
  } },
  model: { label: "模型", description: "配置新会话使用的默认模型与生成参数。", fields: {
    default_model_id: "默认模型", temperature: "生成温度", max_output_tokens: "最大输出 Token", thinking_mode: "思考模式",
  } },
  prompt: { label: "系统指令", description: "编写指令，并对比已保存的版本。", fields: { system_prompt: "系统指令" } },
  tools: { label: "Tools", description: "绑定已发布的工具，核对可调用性和版本。", fields: { tool_ids: "Tool 绑定", artifact_tools: "内置文件生成工具" } },
  mcp: { label: "MCP Servers", description: "从已授权连接中明确选择工具和版本。", fields: { mcp_connections: "MCP 绑定" } },
  skills: { label: "Skills", description: "按需为 Agent 添加已发布的技能。", fields: { skill_ids: "Skill 绑定" } },
  knowledge: { label: "知识库", description: "选择检索来源与回答方式。", fields: { knowledge_base_ids: "知识库绑定", knowledge_mode: "知识回答模式" } },
  memory: { label: "记忆", description: "查看账号记忆与 Agent 的使用范围。", fields: {} },
  runtime: { label: "运行设置", description: "配置单次调用超时和每轮执行预算。", fields: {
    model_timeout_seconds: "模型超时", tool_timeout_seconds: "工具超时", max_model_calls: "模型调用上限",
    max_tool_calls: "工具调用上限", max_total_tokens: "总 Token 上限", max_estimated_cost: "估算成本上限",
  } },
} satisfies Record<string, { label: string; description: string; fields: Partial<Record<keyof AgentDraft, string>> }>;

export type StudioSection = keyof typeof studioSections;
export const sectionKeys = Object.keys(studioSections) as StudioSection[];
const fieldLabels: Partial<Record<keyof AgentDraft, string>> = Object.assign({}, ...sectionKeys.map(key => studioSections[key].fields));
const fields = Object.keys(fieldLabels) as (keyof AgentDraft)[];

export function labelForField(field: keyof AgentDraft) {
  return fieldLabels[field] || field;
}

export function sectionForField(field: unknown) {
  return typeof field === "string" ? sectionKeys.find(key => field in studioSections[key].fields) : undefined;
}

export function studioDraft(agent: Agent | null, limits: RuntimeLimits): AgentDraft {
  return {
    name: agent?.name ?? "",
    description: agent?.description ?? null,
    workspace_aliases: agent?.workspace_aliases ?? [],
    workspace_ledger: agent?.workspace_ledger ?? null,
    system_prompt: agent?.system_prompt ?? "",
    welcome_message: agent?.welcome_message ?? null,
    default_model_id: agent?.default_model_id,
    temperature: agent?.temperature ?? "1",
    max_output_tokens: agent?.max_output_tokens ?? null,
    thinking_mode: agent?.thinking_mode ?? "auto",
    knowledge_mode: agent?.knowledge_mode ?? "auto",
    model_timeout_seconds: agent ? agent.model_timeout_seconds ?? null : limits.default_model_timeout_seconds,
    tool_timeout_seconds: agent?.tool_timeout_seconds ?? limits.default_tool_timeout_seconds,
    max_model_calls: agent?.max_model_calls ?? null,
    max_tool_calls: agent?.max_tool_calls ?? null,
    max_total_tokens: agent?.max_total_tokens ?? null,
    max_estimated_cost: agent?.max_estimated_cost ?? null,
    enabled: agent?.enabled ?? true,
    skill_ids: agent?.skill_ids ?? [],
    tool_ids: agent?.tool_ids ?? [],
    artifact_tools: agent?.artifact_tools ?? artifactToolOptions.map(option => option.value),
    mcp_connections: agent?.mcp_connections ?? [],
    knowledge_base_ids: agent?.knowledge_base_ids ?? [],
  };
}

export function normalizeDraft(draft: AgentDraft): AgentDraft {
  return {
    ...draft,
    name: draft.name.trim(),
    description: draft.description || null,
    welcome_message: draft.welcome_message || null,
    workspace_aliases: [...new Set((draft.workspace_aliases ?? []).map(alias => alias.trim()).filter(Boolean))],
    workspace_ledger: draft.workspace_ledger?.trim() || null,
    max_output_tokens: draft.max_output_tokens ?? null,
    model_timeout_seconds: draft.model_timeout_seconds ?? null,
    max_model_calls: draft.max_model_calls ?? null,
    max_tool_calls: draft.max_tool_calls ?? null,
    max_total_tokens: draft.max_total_tokens ?? null,
    max_estimated_cost: draft.max_estimated_cost ?? null,
  };
}

function sameField(field: keyof AgentDraft, left: AgentDraft, right: AgentDraft) {
  const a = left[field], b = right[field];
  if (field === "temperature" || field === "max_estimated_cost") {
    return (a == null ? null : Number(a)) === (b == null ? null : Number(b));
  }
  return JSON.stringify(a) === JSON.stringify(b);
}

export function changedFields(draft: AgentDraft, baseline: AgentDraft) {
  return fields.filter(field => !sameField(field, draft, baseline));
}

export function conflictingFields(draft: AgentDraft, baseline: AgentDraft, latest: AgentDraft) {
  return changedFields(draft, baseline).filter(field =>
    !sameField(field, baseline, latest) && !sameField(field, draft, latest));
}

export function pickChanges(draft: AgentDraft, selected: (keyof AgentDraft)[]): Partial<AgentDraft> {
  return Object.fromEntries(selected.map(field => [field, draft[field]]));
}
