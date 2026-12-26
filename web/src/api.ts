export class ApiError extends Error {
  status: number;
  code: number | string | undefined;
  data: unknown;

  constructor(message: string, status: number, code?: number | string, data?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.data = data;
  }
}

let cachedUser: UserProfile | null = null;
let sessionCheckPromise: Promise<UserProfile | null> | null = null;

function clearLegacySessionStorageToken(): void {
  try {
    sessionStorage.removeItem("yp.auth_token");
  } catch {
    // 忽略存储限制
  }
}

clearLegacySessionStorageToken();

export function getCachedUser(): UserProfile | null {
  return cachedUser;
}

export function markAuthenticatedSession(user: UserProfile): void {
  cachedUser = user;
  sessionCheckPromise = null;
  clearLegacySessionStorageToken();
}

export function clearAuthenticatedSession(): void {
  cachedUser = null;
  sessionCheckPromise = null;
  clearLegacySessionStorageToken();
}

export function handleUnauthorized(): never {
  clearAuthenticatedSession();
  if (typeof window !== "undefined" && window.location.pathname !== "/login") {
    window.location.href = "/login";
  }
  throw new ApiError("登录状态已失效，请重新登录", 401, 401);
}

/** 通过 HttpOnly 会话 Cookie 核验当前登录态，支持多标签页无缝复用且不在 JS 存储令牌。 */
export async function ensureAuthenticatedSession(): Promise<UserProfile | null> {
  if (cachedUser) {
    return cachedUser;
  }
  if (!sessionCheckPromise) {
    sessionCheckPromise = (async () => {
      try {
        const resp = await fetch("/api/v1/auth/me", { credentials: "same-origin" });
        if (!resp.ok) {
          cachedUser = null;
          return null;
        }
        const parsed = (await resp.json()) as { data?: UserProfile };
        const profile = parsed?.data || null;
        cachedUser = profile;
        return profile;
      } catch {
        return null;
      } finally {
        sessionCheckPromise = null;
      }
    })();
  }
  return sessionCheckPromise;
}

export function createClientId(prefix = "req"): string {
  const rand = Math.random().toString(36).slice(2, 10);
  return `${prefix}_${Date.now().toString(36)}_${rand}`;
}

export async function publicRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type") && init.body && !(init.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  const resp = await fetch(path, { ...init, headers, credentials: "omit" });
  const text = await resp.text();
  let parsed: Record<string, unknown> = {};
  if (text) {
    try {
      parsed = JSON.parse(text) as Record<string, unknown>;
    } catch {
      if (!resp.ok) {
        throw new ApiError(text || `请求失败（HTTP ${resp.status}）`, resp.status);
      }
      return text as unknown as T;
    }
  }
  if (!resp.ok) {
    const msg =
      (typeof parsed.message === "string" && parsed.message) ||
      (typeof parsed.detail === "string" && parsed.detail) ||
      `请求失败（HTTP ${resp.status}）`;
    throw new ApiError(msg, resp.status, parsed.code as number | string | undefined, parsed.data);
  }
  if (parsed && typeof parsed === "object" && "data" in parsed) {
    return parsed.data as T;
  }
  return parsed as unknown as T;
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type") && init.body && !(init.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }

  const resp = await fetch(path, { ...init, headers, credentials: "same-origin" });
  if (resp.status === 401) {
    handleUnauthorized();
  }

  const text = await resp.text();
  let parsed: Record<string, unknown> = {};
  if (text) {
    try {
      parsed = JSON.parse(text) as Record<string, unknown>;
    } catch {
      if (!resp.ok) {
        throw new ApiError(text || `请求失败（HTTP ${resp.status}）`, resp.status);
      }
      return text as unknown as T;
    }
  }

  if (!resp.ok) {
    const msg =
      (typeof parsed.message === "string" && parsed.message) ||
      (typeof parsed.detail === "string" && parsed.detail) ||
      `请求失败（HTTP ${resp.status}）`;
    throw new ApiError(msg, resp.status, parsed.code as number | undefined, parsed.data);
  }

  if ("data" in parsed) {
    return parsed.data as T;
  }
  return parsed as unknown as T;
}

export async function downloadArtifactText(artifactUid: string): Promise<string> {
  const resp = await fetch(`/api/v1/artifacts/${artifactUid}/download`, { credentials: "same-origin" });
  if (resp.status === 401) {
    handleUnauthorized();
  }
  if (!resp.ok) {
    throw new ApiError(`获取产物失败（HTTP ${resp.status}）`, resp.status);
  }
  return resp.text();
}

export interface UploadedAttachment {
  attachment_uid: string;
  session_uid: string | null;
  message_uid: string | null;
  kind: "image" | "file" | string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  extracted_chars: number;
  parse_status: string;
  content_url: string;
  create_time: string | null;
  page_count?: number;
  section_count?: number;
  is_long_document?: boolean;
  is_scanned_pdf?: boolean;
  scanned_page_count?: number;
  ocr_page_count?: number;
  truncated?: boolean;
}

export interface AttachmentSectionItem {
  section_id: string;
  title: string;
  level: number;
  start_char: number;
  end_char: number;
  char_count: number;
  page_start: number | null;
  page_end: number | null;
}

export interface AttachmentOutlineResult {
  attachment_uid: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  parse_status: string;
  total_chars: number;
  page_count: number;
  section_count: number;
  is_long_document: boolean;
  is_scanned_pdf: boolean;
  scanned_pages: number[];
  ocr_pages: number[];
  truncated: boolean;
  sections: AttachmentSectionItem[];
}

export interface AttachmentOcrResult {
  ok: boolean;
  attachment_uid: string;
  filename: string;
  processed_pages: number[];
  remaining_scanned_pages: number[];
  ocr_pages: number[];
  parse_status: string;
  total_chars: number;
  attachment: UploadedAttachment;
  outline: AttachmentOutlineResult;
}

export async function uploadAttachment(file: File, sessionUid?: string | null): Promise<UploadedAttachment> {
  const form = new FormData();
  form.append("file", file);
  if (sessionUid) {
    form.append("session_uid", sessionUid);
  }
  return request<UploadedAttachment>("/api/v1/attachments", {
    method: "POST",
    body: form,
  });
}

export async function fetchAttachmentOutline(attachmentUid: string): Promise<AttachmentOutlineResult> {
  return request<AttachmentOutlineResult>(`/api/v1/attachments/${attachmentUid}/outline`);
}

export async function triggerAttachmentOcr(
  attachmentUid: string,
  startPage: number,
  endPage: number,
): Promise<AttachmentOcrResult> {
  return request<AttachmentOcrResult>(`/api/v1/attachments/${attachmentUid}/ocr`, {
    method: "POST",
    body: JSON.stringify({ start_page: startPage, end_page: endPage }),
  });
}

export interface UserProfile {
  id: number;
  username: string;
  nickname: string | null;
  mail: string | null;
  is_admin?: boolean;
}

export interface ModelProviderItem {
  provider_uid: string;
  code: string;
  name: string;
  provider_type: string;
  base_url: string | null;
  api_key_masked: string | null;
  has_api_key: boolean;
  timeout_seconds: number;
  max_retries: number;
  is_enabled: boolean;
  is_default: boolean;
  is_shared?: boolean;
  can_manage?: boolean;
  remark: string | null;
}

export interface ModelConfigItem {
  model_uid: string;
  provider_uid: string;
  model_code: string;
  display_name: string;
  state: string;
  is_enabled: boolean;
  is_default: boolean;
  is_shared?: boolean;
  can_manage?: boolean;
  capabilities_json: string[];
  supports_reasoning: boolean;
  supports_tools: boolean;
  supports_vision: boolean;
  max_output_tokens: number;
  sort_order: number;
}

export interface DiscoveredModelItem {
  model_code: string;
  display_name: string;
  owned_by: string | null;
  supports_reasoning: boolean;
  supports_tools: boolean;
  supports_vision: boolean;
  is_embedding?: boolean;
  already_added: boolean;
}

export function isEmbeddingModel(m: ModelConfigItem): boolean {
  const caps = m.capabilities_json || [];
  return caps.includes("embedding") && !caps.includes("chat");
}

export interface ModelApplyAgentsPayload {
  scope: "all" | "demo_only" | "selected";
  agent_uids?: string[];
}

export interface ModelApplyAgentsResult {
  model_uid: string;
  model_name: string;
  scope: string;
  updated_count: number;
  skipped_count: number;
  updated_agents: Array<{ agent_uid: string; name: string }>;
}

export async function applyModelToAgents(
  modelUid: string,
  payload: ModelApplyAgentsPayload,
): Promise<ModelApplyAgentsResult> {
  return request<ModelApplyAgentsResult>(`/api/v1/llm/models/${modelUid}/apply-to-agents`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface ProviderModelDiscoveryResult {
  ok: boolean;
  provider_uid: string;
  message: string;
  models: DiscoveredModelItem[];
}

export interface ProviderBatchImportModelItem {
  model_code: string;
  display_name?: string;
  is_embedding?: boolean;
  supports_reasoning?: boolean;
  supports_tools?: boolean;
  supports_vision?: boolean;
  max_output_tokens?: number;
}

export interface ProviderBatchImportPayload {
  models: ProviderBatchImportModelItem[];
  set_default_chat_model?: boolean;
  default_model_code?: string;
  apply_to_agents_scope?: "none" | "demo_only" | "all";
}

export interface ProviderBatchImportResult {
  provider_uid: string;
  created_count: number;
  skipped_count: number;
  skipped_codes: string[];
  created_models: ModelConfigItem[];
  default_model_uid: string | null;
  default_model_name: string | null;
  applied_agents_scope: string;
  applied_agents_count: number;
}

export async function batchImportProviderModels(
  providerUid: string,
  payload: ProviderBatchImportPayload,
): Promise<ProviderBatchImportResult> {
  return request<ProviderBatchImportResult>(`/api/v1/llm/providers/${providerUid}/batch-import-models`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface AgentRuntimeSettings {
  thinking_mode: "disabled" | "auto" | "enabled";
  reasoning_effort: "low" | "medium" | "high";
  max_steps: number;
  max_subagent_depth: number;
  max_concurrent_subagents: number;
  run_timeout_seconds: number;
  tool_timeout_seconds: number;
  approval_policy: "never" | "on_risky_tools" | "always";
  artifact_offload_threshold_bytes: number;
  context_compaction_trigger_ratio: number;
  keep_recent_turns: number;
  enable_planning: boolean;
  enable_subagent_delegation: boolean;
  enable_web_search?: boolean;
  enable_code_interpreter?: boolean;
}

export interface AgentItem {
  agent_uid: string;
  code: string;
  name: string;
  avatar_url: string | null;
  description: string | null;
  tags_json: string[];
  is_default: boolean;
  visibility: string;
  owner_id?: number | null;
  can_manage?: boolean;
  is_enabled: boolean;
  config_version: number;
  model_uid: string;
  fallback_model_uid: string | null;
  model_params_override_json?: Record<string, unknown>;
  system_prompt?: string;
  prompt_variables_schema_json?: Record<string, unknown>;
  prompt_merge_strategy: string;
  runtime_settings_json: AgentRuntimeSettings;
  update_time: string | null;
  bindings?: {
    tools: Array<{
      tool_uid: string;
      is_enabled: boolean;
      requires_approval_override: boolean | null;
      parameter_overrides_json?: Record<string, unknown>;
      sort_order: number;
    }>;
    mcp_servers: Array<{
      mcp_uid: string;
      is_enabled: boolean;
      allowed_tool_names_json: string[] | null;
      blocked_tool_names_json: string[];
      approval_tool_names_json: string[];
      sort_order: number;
    }>;
    skills: Array<{
      skill_uid: string;
      load_mode: string;
      is_enabled: boolean;
      sort_order: number;
    }>;
    knowledge_bases: Array<{
      kb_uid: string;
      retrieval_mode_override: string | null;
      top_k: number;
      score_threshold: number;
      is_enabled: boolean;
      sort_order: number;
    }>;
  };
}

export interface SessionForkMeta {
  session_uid: string;
  session_title?: string | null;
  message_uid?: string | null;
  include_target?: boolean;
  forked_at?: string | null;
}

export interface SessionItem {
  session_uid: string;
  default_agent_uid: string;
  default_agent_name: string;
  default_agent_code: string | null;
  default_agent_is_default: boolean;
  team_uid?: string | null;
  team_name?: string | null;
  team_collaboration_mode?: TeamCollaborationMode | string | null;
  team_member_count?: number;
  title: string | null;
  state: string;
  active_run_uid: string | null;
  active_run_state?: string | null;
  has_pending_interrupt?: boolean;
  last_run_uid: string | null;
  last_message_seq: number;
  metadata_json?: {
    forked_from?: SessionForkMeta | null;
    [key: string]: unknown;
  } | null;
  update_time: string | null;
}

export interface SessionForkResult extends SessionItem {
  copied_message_count: number;
  target_attachment_uids?: string[];
}

export interface PlanTaskItem {
  task_uid: string;
  run_uid: string;
  title: string;
  state: string;
  progress_percent: number;
  result_summary?: string | null;
}

export interface ArtifactMeta {
  artifact_uid: string;
  run_uid: string;
  root_run_uid?: string | null;
  message_uid?: string | null;
  name: string;
  kind: string;
  mime_type: string;
  size_bytes: number;
  state: string;
}

export interface AskUserOptionItem {
  label: string;
  description?: string | null;
}

export interface AskUserQuestionSpec {
  id: string;
  question: string;
  context?: string | null;
  options?: Array<string | AskUserOptionItem>;
  multi_select?: boolean;
  allow_custom?: boolean;
  placeholder?: string | null;
  required?: boolean;
}

export interface InterruptItem {
  interrupt_uid: string;
  run_uid: string;
  tool_call_id: string | null;
  kind: string;
  state: string;
  title: string;
  prompt_text: string | null;
  request_payload?: {
    tool_name?: string;
    tool_source?: string;
    arguments?: Record<string, unknown>;
    title?: string;
    question?: string;
    context?: string | null;
    options?: Array<string | AskUserOptionItem>;
    multi_select?: boolean;
    allow_custom?: boolean;
    placeholder?: string | null;
    questions?: AskUserQuestionSpec[];
  } | null;
}

export interface ContextBreakdownPart {
  tokens: number;
  bytes: number;
  count?: number;
}

export interface ContextBreakdown {
  total_request_bytes: number;
  input_limit_tokens: number | null;
  output_reserved_tokens: number | null;
  system_prompt: ContextBreakdownPart;
  tool_schemas: ContextBreakdownPart;
  history_and_tools: ContextBreakdownPart;
  current_input: ContextBreakdownPart;
  attachments: ContextBreakdownPart;
  images: ContextBreakdownPart;
}

export interface TurnUsageMetrics {
  model_code?: string;
  model_display_name?: string;
  thinking_mode?: string;
  duration_ms?: number;
  ttft_ms?: number | null;
  input_tokens?: number;
  output_tokens?: number;
  total_tokens?: number;
  is_estimated?: boolean;
  llm_requests?: number;
  tool_calls?: number;
  subagent_count?: number;
  fallback_used?: boolean;
  fallback_from_model_code?: string | null;
  fallback_from_display_name?: string | null;
  fallback_reason?: string | null;
  context_breakdown?: ContextBreakdown | null;
}

export interface SessionMetrics {
  turn_count: number;
  total_duration_ms: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_tokens: number;
}

export interface SkillSummaryItem {
  skill_uid: string;
  code: string;
  name: string;
  description: string | null;
  is_enabled: boolean;
}

export interface McpSummaryItem {
  mcp_uid: string;
  code: string;
  name: string;
  transport_type: string;
  is_enabled: boolean;
}

export interface KbSummaryItem {
  kb_uid: string;
  code: string;
  name: string;
  description: string | null;
  is_enabled: boolean;
}

export interface MessageFeedback {
  rating: "like" | "dislike";
  tags?: string[];
  reason?: string | null;
  updated_at?: string | null;
}

export interface KbCitationItem {
  citation_index: number;
  kb_uid: string;
  kb_code: string;
  kb_name: string;
  doc_uid: string;
  filename: string;
  doc_title: string;
  section_title: string;
  chunk_uid: string;
  chunk_index: number;
  score: number;
  semantic_score?: number;
  keyword_score?: number;
  content_text: string;
}

export interface MessagePartItem {
  type: string;
  content?: string;
  attachment_uid?: string;
  kind?: "image" | "file" | string;
  filename?: string;
  mime_type?: string;
  size_bytes?: number;
  parse_status?: string;
  content_url?: string;
  items?: KbCitationItem[];
  mode?: "steer" | "when_idle" | string;
  status?: "queued" | "injected" | "cancelled" | string;
  enqueue_id?: string | null;
}

export interface SessionMessageItem {
  message_uid: string;
  run_uid: string | null;
  root_run_uid: string | null;
  seq: number;
  role: string;
  state: string;
  content_text: string | null;
  reasoning_text: string | null;
  parts_json?: MessagePartItem[];
  repair_action: string | null;
  token_usage?: TurnUsageMetrics | null;
  feedback?: MessageFeedback | null;
  create_time: string | null;
}

export interface SessionCompactionMeta {
  compacted_up_to_seq: number;
  compacted_message_count: number;
  compacted_turn_count: number;
  summary_tokens: number;
  original_tokens: number;
  saved_tokens: number;
  mode: "llm" | "extractive" | string;
  compacted_at: string;
}

export interface SessionDetail extends SessionItem {
  metrics?: SessionMetrics;
  messages: SessionMessageItem[];
  has_more_messages?: boolean;
  earliest_message_seq?: number | null;
  total_messages?: number;
  artifacts: ArtifactMeta[];
  pending_interrupts: InterruptItem[];
  plans: Record<string, { run_uid: string; agent_name: string; tasks: PlanTaskItem[] }>;
  tool_invocations?: Record<string, RunToolInvocationItem[]>;
  context_summary?: string | null;
  compaction?: SessionCompactionMeta | null;
}

export interface PaginatedResult<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  has_more: boolean;
}

export interface MessagePageResult {
  items: SessionMessageItem[];
  has_more: boolean;
  next_before_seq: number | null;
}

export interface RunSummaryItem {
  run_uid: string;
  session_uid: string;
  root_run_uid: string;
  parent_run_uid: string | null;
  agent_uid: string;
  agent_name: string;
  run_kind: string;
  depth: number;
  trigger_type: string;
  state: string;
  thinking_mode: string;
  output_summary: string | null;
  failure_code: string | null;
  error_message: string | null;
  step_count: number;
  model_code?: string | null;
  model_display_name?: string | null;
  fallback_used?: boolean;
  fallback_from_display_name?: string | null;
  fallback_reason?: string | null;
  started_at: string | null;
  finished_at: string | null;
  create_time: string | null;
}

export interface RunToolInvocationItem {
  invocation_uid: string;
  tool_call_id: string | null;
  run_uid: string;
  tool_name: string;
  tool_source: string;
  state: string;
  arguments_json: Record<string, unknown>;
  result_preview: string | null;
  duration_ms: number | null;
  error_message: string | null;
}

export interface McpRoutingItem {
  mcp_uid: string;
  code: string;
  name: string;
  match_source: "pinned_user" | "agent_bound" | "auto_matched" | string;
  match_score: number;
  match_reasons: string[];
}

export interface McpRoutingInfo {
  strategy: string;
  total_enabled: number;
  pinned_count: number;
  auto_matched_count: number;
  skipped_count: number;
  items: McpRoutingItem[];
}

export interface KbRoutingItem {
  kb_uid: string;
  code: string;
  name: string;
  match_source: "pinned_user" | "agent_bound" | "auto_matched" | string;
  match_score: number;
  match_reasons: string[];
}

export interface KbRoutingInfo {
  strategy: string;
  total_enabled: number;
  pinned_count: number;
  auto_matched_count: number;
  skipped_count: number;
  items: KbRoutingItem[];
}

export interface SkillRoutingItem {
  skill_uid: string;
  code: string;
  name: string;
  load_mode?: string;
  match_source: "pinned_user" | "agent_bound" | "auto_matched" | string;
  match_score: number;
  match_reasons: string[];
}

export interface SkillRoutingInfo {
  strategy: string;
  total_enabled: number;
  pinned_count: number;
  auto_matched_count: number;
  skipped_count: number;
  items: SkillRoutingItem[];
}

export interface ToolRoutingItem {
  tool_uid: string;
  code: string;
  name: string;
  execution_type: string;
  match_source: "pinned_user" | "agent_bound" | "auto_matched" | string;
  match_score: number;
  match_reasons: string[];
  requires_approval?: boolean;
}

export interface ToolRoutingInfo {
  pinned_count: number;
  auto_matched_count: number;
  total_enabled: number;
  selected: ToolRoutingItem[];
  skipped: Array<{ tool_uid: string; code: string; name: string; reason: string }>;
}

export interface ToolSummaryItem {
  tool_uid: string;
  code: string;
  name: string;
  description: string;
  execution_type: "http_webhook" | "python_script" | "shell_script" | string;
  risk_level: string;
  default_requires_approval: boolean;
  allow_auto_match: boolean;
  tags_json: string[];
  is_enabled: boolean;
  is_builtin: boolean;
}

export interface ToolTestRunResult {
  ok: boolean;
  tool_uid: string;
  code: string;
  execution_type: string;
  sandbox_mode: string;
  exit_code: number | null;
  duration_ms: number;
  timed_out: boolean;
  truncated: boolean;
  stdout: string;
  stderr: string;
  error_message: string | null;
}

export interface SubagentRoutingItem {
  agent_uid: string;
  code: string;
  name: string;
  match_source: "pinned_user" | "auto_matched" | "candidate" | string;
  pinned: boolean;
  recommended: boolean;
  match_score: number;
  match_reasons: string[];
  capabilities_summary?: {
    tools?: string[];
    skills?: string[];
    knowledge_bases?: string[];
  };
}

export interface SubagentRoutingInfo {
  strategy: string;
  total_available: number;
  selected_count: number;
  pinned_count: number;
  pinned_uids: string[];
  recommended_uids: string[];
  items?: SubagentRoutingItem[];
}

export interface RunTreeDetail {
  root_run_uid: string;
  session_uid: string;
  team?: {
    team_uid?: string;
    code?: string;
    name?: string;
    collaboration_mode?: string;
    reviewer_agent_name?: string | null;
    max_review_rounds?: number;
    members?: Array<{ agent_uid: string; name: string; role_title?: string; role_kind?: string }>;
    sop_steps?: Array<{ step_id?: string; title: string; agent_name?: string; require_confirmation?: boolean }>;
  } | null;
  subagent_routing?: SubagentRoutingInfo | null;
  mcp_routing?: McpRoutingInfo | null;
  kb_routing?: KbRoutingInfo | null;
  skill_routing?: SkillRoutingInfo | null;
  tool_routing?: ToolRoutingInfo | null;
  runs: RunSummaryItem[];
  plan_tasks: PlanTaskItem[];
  tool_invocations: RunToolInvocationItem[];
  artifacts: ArtifactMeta[];
}

export interface KbDocumentItem {
  doc_uid: string;
  kb_uid: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  char_count: number;
  chunk_count: number;
  embedding_dim: number;
  state: string;
  error_message: string | null;
  create_time: string | null;
}

export interface KbChunkItem {
  chunk_uid: string;
  doc_uid: string;
  kb_uid: string;
  chunk_index: number;
  content_text: string;
  token_estimate: number;
  has_embedding: boolean;
  embedding_dim: number;
}

export interface KbRetrieveHit {
  chunk_uid: string;
  doc_uid: string;
  kb_uid: string;
  kb_name: string;
  kb_code: string;
  filename: string;
  chunk_index: number;
  content_text: string;
  score: number;
  semantic_score: number;
  keyword_score: number;
}

export interface KbRetrieveResult {
  query: string;
  retrieval_mode: string;
  used_vector: boolean;
  warning: string | null;
  hits: KbRetrieveHit[];
}

export async function uploadKbDocument(
  kbUid: string,
  file: File,
  options?: { enableOcr?: boolean; ocrMaxPages?: number },
): Promise<KbDocumentItem & { ocr_pages_count?: number; parse_status?: string }> {
  const form = new FormData();
  form.append("file", file);
  if (options?.enableOcr) {
    form.append("enable_ocr", "true");
    if (options.ocrMaxPages) {
      form.append("ocr_max_pages", String(options.ocrMaxPages));
    }
  }
  return request<KbDocumentItem & { ocr_pages_count?: number; parse_status?: string }>(
    `/api/v1/knowledge-bases/${kbUid}/documents`,
    {
      method: "POST",
      body: form,
    },
  );
}

export interface ApiKeyItem {
  key_uid: string;
  name: string;
  key_prefix: string;
  scopes: string[];
  is_enabled: boolean;
  expires_at: string | null;
  last_used_at: string | null;
  create_time: string | null;
}

export interface ApiKeyCreateResult extends ApiKeyItem {
  api_key: string;
}

export interface SkillPackageFileItem {
  path: string;
  category: "skill_md" | "reference" | "script" | "asset_example" | "asset_schema" | "asset_template" | "asset" | "other" | string;
  size_bytes: number;
  mime_type: string;
  is_binary: boolean;
  sha256?: string;
}

export interface SkillPackageSummary {
  total_files: number;
  total_bytes: number;
  scripts: number;
  references: number;
  assets: number;
}

export interface SkillDependencyItem {
  package: string;
  specifier: string;
  source: string;
  installed_in_host: boolean;
  installed_in_sandbox_image: boolean;
}

export interface SkillDependenciesReport {
  items: SkillDependencyItem[];
  missing_in_host: string[];
  missing_in_sandbox_image: string[];
  sandbox_mode: string;
  opensandbox_default_image: string;
  recommend_switch_to_prebuilt_image: boolean;
}

export interface SkillPackagePreviewResult {
  metadata: {
    code: string;
    name: string;
    description: string;
    version: string;
    tags_json: string[];
  };
  manifest: SkillPackageFileItem[];
  summary: SkillPackageSummary;
  has_scripts: boolean;
  dependencies?: SkillDependenciesReport;
  conflict_exists: boolean;
  existing_skill_uid: string | null;
  existing_skill_name: string | null;
}

export interface SkillFileContentResult {
  path: string;
  category: string;
  mime_type: string;
  size_bytes: number;
  is_binary: boolean;
  truncated: boolean;
  content: string;
}

export interface SkillFileSaveResult {
  file: SkillFileContentResult;
  manifest: SkillPackageFileItem[];
  summary: SkillPackageSummary;
  dependencies?: SkillDependenciesReport;
}

export interface SkillScriptTestRunResult {
  ok: boolean;
  skill_code: string;
  script_path: string;
  sandbox_mode: string;
  exit_code: number;
  duration_ms: number;
  timed_out: boolean;
  stdout: string;
  stderr: string;
  error: string | null;
  output_files: Array<{ name: string; rel_path: string; size_bytes: number; mime_type: string }>;
}

export interface SkillMatchDiagnoseResult {
  message: string;
  query_tokens: string[];
  expanded_tokens: string[];
  selected_skills: Array<{
    skill_uid: string;
    code: string;
    name: string;
    match_source: string;
    match_score: number;
    match_reasons: string[];
  }>;
  routing: {
    total_enabled: number;
    auto_matched_count: number;
    skipped_count: number;
  };
}

export async function updateSkillPackageFile(
  skillUid: string,
  path: string,
  content: string,
): Promise<SkillFileSaveResult> {
  return request<SkillFileSaveResult>(`/api/v1/skills/${skillUid}/files/content`, {
    method: "PUT",
    body: JSON.stringify({ path, content }),
  });
}

export async function testRunSkillScript(
  skillUid: string,
  payload: {
    script_path: string;
    arguments?: Record<string, unknown>;
    cli_args?: string[] | null;
    timeout_seconds?: number;
  },
): Promise<SkillScriptTestRunResult> {
  return request<SkillScriptTestRunResult>(`/api/v1/skills/${skillUid}/scripts/test-run`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function diagnoseSkillMatch(
  message: string,
  maxAutoSkills = 5,
): Promise<SkillMatchDiagnoseResult> {
  return request<SkillMatchDiagnoseResult>("/api/v1/skills/diagnose-match", {
    method: "POST",
    body: JSON.stringify({ message, max_auto_skills: maxAutoSkills }),
  });
}

async function triggerAuthenticatedDownload(url: string, fallbackFilename: string): Promise<void> {
  const resp = await fetch(url, { credentials: "same-origin" });
  if (resp.status === 401) {
    handleUnauthorized();
  }
  if (!resp.ok) {
    throw new ApiError(`下载失败（HTTP ${resp.status}）`, resp.status);
  }
  const blob = await resp.blob();
  const disp = resp.headers.get("Content-Disposition") || "";
  const utf8Match = /filename\*=UTF-8''([^;]+)/i.exec(disp);
  const asciiMatch = /filename="([^"]+)"/i.exec(disp);
  const resolvedName = utf8Match
    ? decodeURIComponent(utf8Match[1])
    : asciiMatch
      ? asciiMatch[1]
      : fallbackFilename;
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = objUrl;
  a.download = resolvedName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(objUrl);
}

export async function downloadAuthenticatedUrl(url: string, fallbackFilename = "download"): Promise<void> {
  await triggerAuthenticatedDownload(url, fallbackFilename);
}

export async function downloadSkillPackageZip(skillUid: string, fallbackFilename: string): Promise<void> {
  await triggerAuthenticatedDownload(`/api/v1/skills/${skillUid}/export`, fallbackFilename);
}

export async function downloadSkillFile(skillUid: string, relPath: string): Promise<void> {
  const name = relPath.split("/").pop() || "file";
  await triggerAuthenticatedDownload(
    `/api/v1/skills/${skillUid}/files/download?path=${encodeURIComponent(relPath)}`,
    name,
  );
}

export async function downloadArtifactFile(artifactUid: string, fallbackFilename: string): Promise<void> {
  await triggerAuthenticatedDownload(`/api/v1/artifacts/${artifactUid}/download`, fallbackFilename);
}

export async function downloadSessionArtifactsZip(
  sessionUid: string,
  fallbackFilename = "artifacts.zip",
): Promise<void> {
  await triggerAuthenticatedDownload(
    `/api/v1/sessions/${encodeURIComponent(sessionUid)}/artifacts/archive`,
    fallbackFilename,
  );
}

export async function cloneAgent(agentUid: string): Promise<AgentItem> {
  return request<AgentItem>(`/api/v1/agents/${encodeURIComponent(agentUid)}/clone`, {
    method: "POST",
  });
}

export async function forkSession(
  sessionUid: string,
  payload: {
    up_to_message_uid?: string | null;
    include_target?: boolean;
    title?: string | null;
  },
): Promise<SessionForkResult> {
  return request<SessionForkResult>(`/api/v1/sessions/${sessionUid}/fork`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchSessionExportMarkdown(
  sessionUid: string,
  opts: { includeReasoning: boolean; includeTools: boolean },
): Promise<string> {
  const qs = new URLSearchParams({
    include_reasoning: String(opts.includeReasoning),
    include_tools: String(opts.includeTools),
  });
  const resp = await fetch(`/api/v1/sessions/${sessionUid}/export?${qs.toString()}`, {
    method: "GET",
    credentials: "same-origin",
  });
  if (resp.status === 401) {
    handleUnauthorized();
    throw new ApiError("登录已失效，请重新登录", 401);
  }
  if (!resp.ok) {
    const text = await resp.text();
    throw new ApiError(text || `导出会话失败（HTTP ${resp.status}）`, resp.status);
  }
  return resp.text();
}

export interface ArtifactDocxBlock {
  type: "heading" | "paragraph" | "table" | string;
  level?: number;
  text?: string;
  rows?: string[][];
}

export interface ArtifactPreviewSlide {
  index: number;
  title: string;
  paragraphs: string[];
  tables: string[][][];
  notes: string;
}

export interface ArtifactPreviewSheet {
  name: string;
  headers: string[];
  rows: string[][];
  truncated: boolean;
}

export interface ArtifactPreviewResult {
  artifact_uid: string;
  name: string;
  kind: string;
  mime_type: string;
  size_bytes: number;
  ext: string;
  download_url: string;
  preview_type: "docx" | "pdf" | "pptx" | "html" | "table" | "image" | "markdown" | "code" | "text" | "unsupported" | string;
  content?: string;
  raw_text?: string;
  language?: string;
  truncated?: boolean;
  blocks?: ArtifactDocxBlock[];
  slide_count?: number;
  slides?: ArtifactPreviewSlide[];
  sheets?: ArtifactPreviewSheet[];
  reason?: string;
}

export async function fetchArtifactPreview(artifactUid: string): Promise<ArtifactPreviewResult> {
  return request<ArtifactPreviewResult>(`/api/v1/artifacts/${artifactUid}/preview`);
}

async function fetchAuthenticatedBlob(url: string): Promise<{ blob: Blob; contentType: string }> {
  const resp = await fetch(url, { credentials: "same-origin" });
  if (resp.status === 401) {
    handleUnauthorized();
  }
  if (!resp.ok) {
    throw new ApiError(`获取文件内容失败（HTTP ${resp.status}）`, resp.status);
  }
  const blob = await resp.blob();
  return { blob, contentType: resp.headers.get("Content-Type") || blob.type || "application/octet-stream" };
}

export async function fetchArtifactBlob(artifactUid: string): Promise<{ blob: Blob; contentType: string }> {
  return fetchAuthenticatedBlob(`/api/v1/artifacts/${artifactUid}/download`);
}

export interface SessionShareItem {
  share_uid: string;
  session_uid: string;
  title: string;
  share_token: string | null;
  share_path: string | null;
  status: "active" | "expired" | "revoked" | string;
  max_message_seq: number | null;
  is_locked_snapshot: boolean;
  include_reasoning: boolean;
  include_tools: boolean;
  include_attachments?: boolean;
  expires_at: string | null;
  is_revoked: boolean;
  revoked_at: string | null;
  view_count: number;
  last_viewed_at: string | null;
  create_time: string | null;
}

export interface SessionShareCreatePayload {
  title?: string | null;
  expires_in_days?: number | null;
  lock_to_current_messages?: boolean;
  include_reasoning?: boolean;
  include_tools?: boolean;
  include_attachments?: boolean;
}

export interface PublicShareToolItem {
  tool_name: string;
  tool_source: string;
  state: string;
  duration_ms: number | null;
  result_preview: string | null;
  agent_name?: string | null;
  is_subagent?: boolean;
}

export interface PublicShareAttachmentItem {
  attachment_uid: string;
  kind: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  content_url: string;
}

export interface PublicShareMessageItem {
  message_uid: string;
  seq: number;
  role: "user" | "assistant" | string;
  content_text: string;
  reasoning_text: string | null;
  run_uid: string | null;
  create_time: string | null;
  tool_invocations: PublicShareToolItem[];
  attachments?: PublicShareAttachmentItem[];
}

export interface PublicShareDetail {
  title: string;
  agent_name: string;
  team_name: string | null;
  team_collaboration_mode: string | null;
  is_locked_snapshot: boolean;
  include_reasoning: boolean;
  include_tools: boolean;
  include_attachments?: boolean;
  created_at: string | null;
  expires_at: string | null;
  view_count: number;
  messages: PublicShareMessageItem[];
  artifacts: ArtifactMeta[];
}

export async function fetchSessionShares(sessionUid: string): Promise<SessionShareItem[]> {
  const data = await request<{ items: SessionShareItem[]; total: number }>(`/api/v1/sessions/${sessionUid}/shares`);
  return data.items || [];
}

export async function createSessionShare(
  sessionUid: string,
  payload: SessionShareCreatePayload,
): Promise<SessionShareItem> {
  return request<SessionShareItem>(`/api/v1/sessions/${sessionUid}/shares`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function revokeSessionShare(sessionUid: string, shareUid: string): Promise<SessionShareItem> {
  return request<SessionShareItem>(`/api/v1/sessions/${sessionUid}/shares/${shareUid}`, {
    method: "DELETE",
  });
}

export async function fetchPublicShareDetail(shareToken: string): Promise<PublicShareDetail> {
  return publicRequest<PublicShareDetail>(`/api/v1/public/shares/${encodeURIComponent(shareToken)}`);
}

export async function fetchPublicShareArtifactPreview(
  shareToken: string,
  artifactUid: string,
): Promise<ArtifactPreviewResult> {
  return publicRequest<ArtifactPreviewResult>(
    `/api/v1/public/shares/${encodeURIComponent(shareToken)}/artifacts/${encodeURIComponent(artifactUid)}/preview`,
  );
}

export async function fetchPublicShareArtifactBlob(
  shareToken: string,
  artifactUid: string,
): Promise<{ blob: Blob; contentType: string }> {
  const url = `/api/v1/public/shares/${encodeURIComponent(shareToken)}/artifacts/${encodeURIComponent(artifactUid)}/download`;
  const resp = await fetch(url, { credentials: "omit" });
  if (!resp.ok) {
    throw new ApiError(`获取分享产物失败（HTTP ${resp.status}）`, resp.status);
  }
  const blob = await resp.blob();
  return { blob, contentType: resp.headers.get("Content-Type") || blob.type || "application/octet-stream" };
}

export async function downloadPublicShareArtifactFile(
  shareToken: string,
  artifactUid: string,
  fallbackFilename: string,
): Promise<void> {
  const url = `/api/v1/public/shares/${encodeURIComponent(shareToken)}/artifacts/${encodeURIComponent(artifactUid)}/download`;
  const resp = await fetch(url, { credentials: "omit" });
  if (!resp.ok) {
    throw new ApiError(`下载分享产物失败（HTTP ${resp.status}）`, resp.status);
  }
  const blob = await resp.blob();
  const disp = resp.headers.get("Content-Disposition") || "";
  const utf8Match = /filename\*=UTF-8''([^;]+)/i.exec(disp);
  const asciiMatch = /filename="([^"]+)"/i.exec(disp);
  const resolvedName = utf8Match
    ? decodeURIComponent(utf8Match[1])
    : asciiMatch
      ? asciiMatch[1]
      : fallbackFilename;
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = objUrl;
  a.download = resolvedName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(objUrl);
}

export async function fetchSkillFileBlob(skillUid: string, relPath: string): Promise<{ blob: Blob; contentType: string }> {
  return fetchAuthenticatedBlob(`/api/v1/skills/${skillUid}/files/download?path=${encodeURIComponent(relPath)}`);
}

export interface SandboxImagePreset {
  image: string;
  name: string;
  description: string;
  packages: string[];
  dockerfile_path: string | null;
  build_command: string | null;
  recommended: boolean;
}

export interface SandboxGovernanceStatus {
  sandbox_mode: string;
  default_image: string;
  allowed_images: string[];
  image_presets?: SandboxImagePreset[];
  active_concurrency: number;
  max_concurrency: number;
  acquire_timeout_seconds: number;
  max_timeout_seconds: number;
  max_script_bytes: number;
  rate_limit_per_minute: number;
  daily_quota_per_user: number;
  opensandbox_domain: string;
  opensandbox_health: {
    configured: boolean;
    reachable: boolean;
    status_code: number | null;
    latency_ms: number | null;
    error: string | null;
  };
  metrics_24h: {
    total: number;
    ok: number;
    failed: number;
    timed_out: number;
    rejected: number;
    success_rate: number;
    avg_duration_ms: number;
  };
}

export interface SandboxAuditItem {
  audit_uid: string;
  owner_id: number | null;
  source_type: string;
  target_name: string;
  script_path: string | null;
  sandbox_mode: string;
  sandbox_image: string | null;
  state: "ok" | "failed" | "timed_out" | "rejected" | string;
  exit_code: number | null;
  duration_ms: number;
  reject_reason: string | null;
  error_message: string | null;
  create_time: string | null;
}

export interface SandboxWarmupResult {
  ok: boolean;
  image: string;
  sandbox_mode: string;
  duration_ms: number;
  stdout: string;
  stderr: string;
  error_message: string | null;
}

export async function fetchSandboxStatus(): Promise<SandboxGovernanceStatus> {
  return request<SandboxGovernanceStatus>("/api/v1/tools/sandbox/status");
}

export async function warmupSandboxImage(image?: string): Promise<SandboxWarmupResult> {
  return request<SandboxWarmupResult>("/api/v1/tools/sandbox/warmup", {
    method: "POST",
    body: JSON.stringify({ image: image || null }),
  });
}

export async function fetchSandboxAudits(params: {
  state?: string;
  source_type?: string;
  q?: string;
  page?: number;
  page_size?: number;
}): Promise<PaginatedResult<SandboxAuditItem>> {
  const qs = new URLSearchParams();
  if (params.state) qs.set("state", params.state);
  if (params.source_type) qs.set("source_type", params.source_type);
  if (params.q) qs.set("q", params.q);
  qs.set("page", String(params.page || 1));
  qs.set("page_size", String(params.page_size || 20));
  return request<PaginatedResult<SandboxAuditItem>>(`/api/v1/tools/sandbox/audits?${qs.toString()}`);
}

export interface RunsAnalyticsResult {
  days: number;
  overview: {
    total_runs: number;
    completed_runs: number;
    failed_runs: number;
    success_rate: number;
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
    avg_duration_ms: number;
    p95_duration_ms: number;
    avg_ttft_ms: number;
    tool_calls_total: number;
    tool_success_rate: number;
    likes: number;
    dislikes: number;
    positive_rate: number;
  };
  daily_trend: Array<{
    date: string;
    runs: number;
    failed: number;
    total_tokens: number;
  }>;
  by_agent: Array<{
    agent_name: string;
    runs: number;
    success_rate: number;
    total_tokens: number;
    avg_duration_ms: number;
  }>;
  by_model: Array<{
    model_code: string;
    display_name: string;
    runs: number;
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
    avg_ttft_ms: number;
    avg_duration_ms: number;
  }>;
  by_tool: Array<{
    tool_name: string;
    tool_source: string;
    calls: number;
    success_rate: number;
    avg_duration_ms: number;
  }>;
  recent_dislikes: Array<{
    message_uid: string;
    session_uid: string;
    run_uid: string | null;
    tags: string[];
    reason: string | null;
    content_preview: string;
    create_time: string | null;
  }>;
  telemetry: {
    enabled: boolean;
    active: boolean;
    backend: string;
    service_name: string;
    endpoint: string | null;
    note: string;
  };
}

export async function fetchRunsAnalytics(days = 7): Promise<RunsAnalyticsResult> {
  return request<RunsAnalyticsResult>(`/api/v1/runs/analytics?days=${days}`);
}

export interface AdminUserItem {
  id: number;
  username: string;
  nickname: string | null;
  mail: string | null;
  phone: string | null;
  department: string | null;
  position: string | null;
  login_type: "single" | "many" | string;
  is_enabled: boolean;
  status: number;
  is_admin: boolean;
  remark: string | null;
  create_time: string | null;
  update_time: string | null;
}

export interface UserCreatePayload {
  username: string;
  password: string;
  nickname?: string | null;
  mail?: string | null;
  phone?: string | null;
  department?: string | null;
  position?: string | null;
  login_type?: "single" | "many";
  remark?: string | null;
}

export interface UserUpdatePayload {
  nickname?: string | null;
  mail?: string | null;
  phone?: string | null;
  department?: string | null;
  position?: string | null;
  login_type?: "single" | "many";
  is_enabled?: boolean;
  remark?: string | null;
}

export async function changeMyPassword(
  currentPassword: string,
  newPassword: string,
): Promise<{ token: string; user: UserProfile }> {
  return request<{ token: string; user: UserProfile }>("/api/v1/auth/change-password", {
    method: "POST",
    body: JSON.stringify({
      current_password: currentPassword,
      new_password: newPassword,
    }),
  });
}

export async function listUsers(params: {
  q?: string;
  is_enabled?: boolean | null;
  page?: number;
  page_size?: number;
}): Promise<PaginatedResult<AdminUserItem>> {
  const qs = new URLSearchParams();
  if (params.q && params.q.trim()) qs.set("q", params.q.trim());
  if (typeof params.is_enabled === "boolean") qs.set("is_enabled", String(params.is_enabled));
  qs.set("page", String(params.page || 1));
  qs.set("page_size", String(params.page_size || 20));
  return request<PaginatedResult<AdminUserItem>>(`/api/v1/users?${qs.toString()}`);
}

export async function createUser(payload: UserCreatePayload): Promise<AdminUserItem> {
  return request<AdminUserItem>("/api/v1/users", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateUser(userId: number, payload: UserUpdatePayload): Promise<AdminUserItem> {
  return request<AdminUserItem>(`/api/v1/users/${userId}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function resetUserPassword(userId: number, newPassword: string): Promise<AdminUserItem> {
  return request<AdminUserItem>(`/api/v1/users/${userId}/reset-password`, {
    method: "POST",
    body: JSON.stringify({ new_password: newPassword }),
  });
}

export async function deleteUser(userId: number): Promise<void> {
  await request<void>(`/api/v1/users/${userId}`, {
    method: "DELETE",
  });
}

export interface RunContextSupplementResult {
  action: "queued" | "run_already_finished";
  run_uid: string;
  run_state?: string;
  message_uid?: string;
  enqueue_id?: string | null;
  mode?: "steer" | "when_idle" | string;
  status?: "queued" | "injected" | "cancelled" | string;
  content?: string;
  attachments?: UploadedAttachment[];
}

export interface CancelRunContextResult {
  cancelled: boolean;
  already_injected: boolean;
  message_uid: string;
  content?: string | null;
}

export async function appendRunContext(
  runUid: string,
  payload: {
    message: string;
    attachment_uids?: string[];
    mode?: "steer" | "when_idle";
  },
): Promise<RunContextSupplementResult> {
  return request<RunContextSupplementResult>(`/api/v1/runs/${runUid}/context`, {
    method: "POST",
    body: JSON.stringify({
      message: payload.message,
      attachment_uids: payload.attachment_uids || [],
      mode: payload.mode || "steer",
    }),
  });
}

export async function cancelRunContext(runUid: string, messageUid: string): Promise<CancelRunContextResult> {
  return request<CancelRunContextResult>(`/api/v1/runs/${runUid}/context/${messageUid}`, {
    method: "DELETE",
  });
}

export interface MentionableAgentItem {
  agent_uid: string;
  alias_name: string;
  code: string;
  name: string;
  delegation_description: string;
  tags: string[];
  capabilities_summary: {
    tools: string[];
    skills: string[];
    knowledge_bases: string[];
  };
}

export interface PromptTemplateItem {
  template_uid: string;
  command: string;
  name: string;
  description: string;
  category: string;
  content: string;
  default_subagent_uids: string[];
  default_thinking_mode: "enabled" | "auto" | "disabled" | null;
  usage_count: number;
  is_enabled: boolean;
  is_shared: boolean;
  can_manage: boolean;
  update_time: string | null;
}

export interface PromptTemplatePayload {
  command: string;
  name: string;
  description?: string;
  category?: string;
  content: string;
  default_subagent_uids?: string[];
  default_thinking_mode?: "enabled" | "auto" | "disabled" | null;
  is_shared?: boolean;
  is_enabled?: boolean;
}

export async function fetchMentionableAgents(excludeAgentUid?: string, q?: string): Promise<MentionableAgentItem[]> {
  const params = new URLSearchParams();
  if (excludeAgentUid) params.set("exclude_agent_uid", excludeAgentUid);
  if (q && q.trim()) params.set("q", q.trim());
  const qs = params.toString();
  const data = await request<{ items: MentionableAgentItem[] }>(`/api/v1/agents/mentionable${qs ? `?${qs}` : ""}`);
  return data.items || [];
}

export async function fetchPromptTemplates(opts?: {
  q?: string;
  category?: string;
  include_disabled?: boolean;
}): Promise<PromptTemplateItem[]> {
  const params = new URLSearchParams();
  if (opts?.q && opts.q.trim()) params.set("q", opts.q.trim());
  if (opts?.category && opts.category.trim()) params.set("category", opts.category.trim());
  if (opts?.include_disabled) params.set("include_disabled", "true");
  const qs = params.toString();
  const data = await request<{ items: PromptTemplateItem[]; total: number }>(
    `/api/v1/prompt-templates${qs ? `?${qs}` : ""}`,
  );
  return data.items || [];
}

export async function createPromptTemplate(payload: PromptTemplatePayload): Promise<PromptTemplateItem> {
  return request<PromptTemplateItem>("/api/v1/prompt-templates", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updatePromptTemplate(
  templateUid: string,
  payload: Partial<PromptTemplatePayload>,
): Promise<PromptTemplateItem> {
  return request<PromptTemplateItem>(`/api/v1/prompt-templates/${templateUid}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function deletePromptTemplate(templateUid: string): Promise<void> {
  await request<void>(`/api/v1/prompt-templates/${templateUid}`, {
    method: "DELETE",
  });
}

export async function trackPromptTemplateUse(templateUid: string): Promise<{ template_uid: string; usage_count: number }> {
  return request<{ template_uid: string; usage_count: number }>(`/api/v1/prompt-templates/${templateUid}/use`, {
    method: "POST",
  });
}

export interface WebSearchStatus {
  search_enabled: boolean;
  fetch_enabled: boolean;
  configured_provider: string;
  active_providers: string[];
  configured_api_providers: string[];
}

export async function fetchWebSearchStatus(): Promise<WebSearchStatus> {
  return request<WebSearchStatus>("/api/v1/tools/web-status");
}

export interface CodeInterpreterStatus {
  enabled: boolean;
  require_approval: boolean;
  default_timeout_seconds: number;
  sandbox_mode: string;
  default_image: string;
  available_packages: string[];
  stdlib_highlights: string[];
  has_pandas: boolean;
  has_openpyxl: boolean;
  has_matplotlib: boolean;
}

export async function fetchCodeInterpreterStatus(): Promise<CodeInterpreterStatus> {
  return request<CodeInterpreterStatus>("/api/v1/tools/code-interpreter-status");
}

export type ScheduledTriggerType = "cron" | "interval" | "date" | "webhook";
export type ScheduledSessionMode = "new_session" | "fixed_session";
export type WebhookChannelType = "none" | "feishu" | "wecom" | "dingtalk" | "slack" | "custom";
export type WebhookNotifyPolicy = "always" | "on_error" | "on_keyword";

export interface AutomationStatus {
  scheduler_enabled: boolean;
  scheduler_running: boolean;
  active_jobs_count: number;
  timezone: string;
}

export interface ScheduledTaskItem {
  task_uid: string;
  owner_id: number;
  name: string;
  description: string;
  agent_uid: string;
  agent_name: string;
  team_uid: string | null;
  team_name: string | null;
  model_uid: string | null;
  apply_model_to_subagents?: boolean;
  prompt: string;
  thinking_mode: "disabled" | "auto" | "enabled" | string;
  enable_web_search: boolean;
  extra_subagent_uids: string[];
  trigger_type: ScheduledTriggerType | string;
  cron_expression: string | null;
  interval_minutes: number | null;
  run_at: string | null;
  timezone: string;
  inbound_webhook_path: string | null;
  has_inbound_secret: boolean;
  session_mode: ScheduledSessionMode | string;
  fixed_session_uid: string | null;
  webhook_type: WebhookChannelType | string;
  webhook_url_masked: string | null;
  has_webhook_url: boolean;
  has_webhook_secret: boolean;
  notify_policy: WebhookNotifyPolicy | string;
  notify_keywords: string[];
  auto_share_on_notify?: boolean;
  share_expires_in_days?: number | null;
  is_enabled: boolean;
  is_running_now: boolean;
  next_run_at: string | null;
  run_count: number;
  last_run_uid: string | null;
  last_session_uid: string | null;
  last_run_state: string | null;
  last_run_at: string | null;
  last_run_summary: string | null;
  last_notify_status: string | null;
  last_notify_error: string | null;
  can_manage: boolean;
  update_time: string | null;
}

export interface ScheduledTaskPayload {
  name: string;
  description?: string;
  agent_uid: string;
  team_uid?: string | null;
  model_uid?: string | null;
  apply_model_to_subagents?: boolean;
  prompt: string;
  thinking_mode?: "disabled" | "auto" | "enabled";
  enable_web_search?: boolean;
  extra_subagent_uids?: string[];
  trigger_type: ScheduledTriggerType;
  cron_expression?: string | null;
  interval_minutes?: number | null;
  run_at?: string | null;
  timezone?: string;
  inbound_secret?: string | null;
  clear_inbound_secret?: boolean;
  session_mode?: ScheduledSessionMode;
  webhook_type?: WebhookChannelType;
  webhook_url?: string | null;
  webhook_secret?: string | null;
  clear_webhook_secret?: boolean;
  notify_policy?: WebhookNotifyPolicy;
  notify_keywords?: string[];
  auto_share_on_notify?: boolean;
  share_expires_in_days?: number | null;
  is_enabled?: boolean;
}

export interface ScheduledTaskTriggerResult {
  task_uid: string;
  run_uid: string;
  session_uid: string;
  state: string;
  summary?: string | null;
  notify_status?: string | null;
  notify_error?: string | null;
}

export interface WebhookTestResult {
  ok: boolean;
  status_code: number | null;
  error: string | null;
  channel: string;
}

export async function fetchAutomationStatus(): Promise<AutomationStatus> {
  return request<AutomationStatus>("/api/v1/automations/status");
}

export async function fetchScheduledTasks(q?: string): Promise<ScheduledTaskItem[]> {
  const qs = q && q.trim() ? `?q=${encodeURIComponent(q.trim())}` : "";
  const data = await request<{ items: ScheduledTaskItem[]; total: number }>(`/api/v1/automations${qs}`);
  return data.items || [];
}

export async function createScheduledTask(payload: ScheduledTaskPayload): Promise<ScheduledTaskItem> {
  return request<ScheduledTaskItem>("/api/v1/automations", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateScheduledTask(
  taskUid: string,
  payload: Partial<ScheduledTaskPayload>,
): Promise<ScheduledTaskItem> {
  return request<ScheduledTaskItem>(`/api/v1/automations/${taskUid}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function deleteScheduledTask(taskUid: string): Promise<void> {
  await request<void>(`/api/v1/automations/${taskUid}`, {
    method: "DELETE",
  });
}

export async function triggerScheduledTask(taskUid: string, wait = false): Promise<ScheduledTaskTriggerResult> {
  return request<ScheduledTaskTriggerResult>(
    `/api/v1/automations/${taskUid}/trigger?wait=${wait ? "true" : "false"}`,
    { method: "POST" },
  );
}

export async function testScheduledTaskWebhook(
  taskUid: string,
  payload?: { webhook_type?: string | null; webhook_url?: string | null; webhook_secret?: string | null },
): Promise<WebhookTestResult> {
  return request<WebhookTestResult>(`/api/v1/automations/${taskUid}/test-webhook`, {
    method: "POST",
    body: JSON.stringify(payload || {}),
  });
}

export async function rotateAutomationInboundToken(taskUid: string): Promise<ScheduledTaskItem> {
  return request<ScheduledTaskItem>(`/api/v1/automations/${taskUid}/rotate-inbound-token`, {
    method: "POST",
  });
}

export async function fetchScheduledTaskRuns(taskUid: string, limit = 20): Promise<RunSummaryItem[]> {
  const data = await request<{ items: RunSummaryItem[]; total: number }>(
    `/api/v1/automations/${taskUid}/runs?limit=${limit}`,
  );
  return data.items || [];
}

// ============================================================================
// Agent Team（智能体团队 + 招兵买马 + 轻量 SOP 协作模式）
// ============================================================================

export type TeamCollaborationMode = "coordinator" | "pipeline" | "parallel_review";
export type TeamMemberRoleKind = "specialist" | "reviewer";

export interface TeamMemberItem {
  agent_uid: string;
  code: string;
  name: string;
  is_available?: boolean;
  tags?: string[];
  role_title: string;
  role_kind: TeamMemberRoleKind | string;
  responsibility: string;
  sort_order: number;
}

export interface TeamSopStepItem {
  step_id: string;
  title: string;
  agent_uid: string;
  agent_code?: string;
  agent_name?: string;
  instruction: string;
  require_confirmation: boolean;
}

export interface TeamSharedRefItem {
  kb_uid?: string;
  skill_uid?: string;
  code: string;
  name: string;
}

export interface AgentTeamItem {
  team_uid: string;
  code: string;
  name: string;
  description: string;
  avatar_icon?: string | null;
  tags: string[];
  visibility: "private" | "workspace" | "public" | string;
  is_builtin: boolean;
  is_enabled: boolean;
  coordinator_agent_uid: string;
  coordinator_agent_name: string;
  coordinator_agent_code: string;
  collaboration_mode: TeamCollaborationMode | string;
  members: TeamMemberItem[];
  member_count: number;
  sop_steps: TeamSopStepItem[];
  reviewer_agent_uid: string | null;
  reviewer_agent_name: string | null;
  reviewer_agent_code: string | null;
  max_review_rounds: number;
  shared_kb_uids: string[];
  shared_kbs: TeamSharedRefItem[];
  shared_skill_uids: string[];
  shared_skills: TeamSharedRefItem[];
  shared_instructions: string;
  owner_id: number | null;
  can_edit: boolean;
  create_time: string | null;
  update_time: string | null;
  recruited_agents?: Array<{
    agent_uid: string;
    code: string;
    name: string;
    role_title: string;
    role_kind: string;
  }>;
}

export interface RecruitMemberPayload {
  name: string;
  code?: string;
  role_title?: string;
  role_kind?: TeamMemberRoleKind;
  description?: string;
  responsibility?: string;
  system_prompt?: string;
  tags?: string[];
  model_uid?: string | null;
  kb_uids?: string[];
  skill_uids?: string[];
  tool_uids?: string[];
}

export interface AgentTeamCreatePayload {
  name: string;
  code?: string;
  description?: string;
  avatar_icon?: string | null;
  tags?: string[];
  visibility?: "private" | "workspace" | "public";
  is_enabled?: boolean;
  coordinator_agent_uid?: string | null;
  collaboration_mode: TeamCollaborationMode;
  members?: Array<{
    agent_uid: string;
    role_title?: string;
    role_kind?: TeamMemberRoleKind;
    responsibility?: string;
    sort_order?: number;
  }>;
  recruit_members?: RecruitMemberPayload[];
  sop_steps?: Array<{
    step_id?: string;
    title: string;
    agent_uid?: string | null;
    member_ref?: string | null;
    instruction?: string;
    require_confirmation?: boolean;
  }>;
  reviewer_agent_uid?: string | null;
  reviewer_member_ref?: string | null;
  max_review_rounds?: number;
  shared_kb_uids?: string[];
  shared_skill_uids?: string[];
  shared_instructions?: string;
}

export async function fetchAgentTeams(params?: {
  q?: string;
  collaboration_mode?: string;
  page?: number;
  page_size?: number;
}): Promise<PaginatedResult<AgentTeamItem>> {
  const qs = new URLSearchParams();
  if (params?.q?.trim()) qs.set("q", params.q.trim());
  if (params?.collaboration_mode?.trim()) qs.set("collaboration_mode", params.collaboration_mode.trim());
  if (params?.page) qs.set("page", String(params.page));
  qs.set("page_size", String(Math.min(100, params?.page_size ?? 100)));
  return request<PaginatedResult<AgentTeamItem>>(`/api/v1/teams?${qs.toString()}`);
}

export async function fetchAgentTeamDetail(teamUid: string): Promise<AgentTeamItem> {
  return request<AgentTeamItem>(`/api/v1/teams/${teamUid}`);
}

export async function createAgentTeam(payload: AgentTeamCreatePayload): Promise<AgentTeamItem> {
  return request<AgentTeamItem>("/api/v1/teams", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateAgentTeam(
  teamUid: string,
  payload: Partial<AgentTeamCreatePayload>,
): Promise<AgentTeamItem> {
  return request<AgentTeamItem>(`/api/v1/teams/${teamUid}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function cloneAgentTeam(
  teamUid: string,
  payload?: { name?: string; description?: string },
): Promise<AgentTeamItem> {
  return request<AgentTeamItem>(`/api/v1/teams/${teamUid}/clone`, {
    method: "POST",
    body: JSON.stringify(payload || {}),
  });
}

export async function deleteAgentTeam(teamUid: string): Promise<void> {
  await request<void>(`/api/v1/teams/${teamUid}`, {
    method: "DELETE",
  });
}

export async function createTeamSession(teamUid: string, title?: string): Promise<SessionItem> {
  const qs = title && title.trim() ? `?title=${encodeURIComponent(title.trim())}` : "";
  return request<SessionItem>(`/api/v1/teams/${teamUid}/sessions${qs}`, {
    method: "POST",
  });
}

export type InboxTabKey = "all" | "pending_action" | "automation_delivery" | "run_alert" | "archived";

export interface InboxSummary {
  pending_actions: number;
  unread_deliveries: number;
  unread_alerts: number;
  unread_total: number;
  badge_total: number;
  has_urgent: boolean;
}

export interface InboxShareInfo {
  share_uid: string;
  share_path: string;
  share_url: string;
}

export interface InboxItem {
  item_key: string;
  category: "pending_action" | "automation_delivery" | "run_alert";
  action_subtype?: "sop_confirmation" | "user_question" | "tool_approval" | "subagent_escalation" | string;
  is_read: boolean;
  is_archived: boolean;
  is_resolved?: boolean;
  interrupt_state?: string;
  title: string;
  summary: string;
  full_markdown?: string;
  session_uid: string;
  session_title: string;
  run_uid: string;
  root_run_uid: string;
  agent_uid: string;
  agent_name: string;
  team_uid?: string | null;
  team_name?: string | null;
  trigger_type: string;
  scheduled_task_uid?: string | null;
  workshop_project_uid?: string | null;
  task_name?: string | null;
  schedule_trigger_type?: string | null;
  can_retry_task?: boolean;
  failure_code?: string | null;
  run_state?: string;
  model_display_name?: string | null;
  duration_ms?: number | null;
  total_tokens?: number | null;
  created_at: string | null;
  interrupt?: InterruptItem & {
    resolution_payload?: Record<string, unknown> | null;
    resolved_at?: string | null;
  };
  artifacts: ArtifactMeta[];
  share?: InboxShareInfo | null;
}

export interface InboxListResult extends PaginatedResult<InboxItem> {
  summary: InboxSummary;
}

export interface InboxResolveResult {
  interrupt_uid: string;
  session_uid: string;
  root_run_uid: string;
  run_state: string;
  resumed_in_background: boolean;
  summary: InboxSummary;
}

export const INBOX_UPDATED_EVENT = "yp:inbox-updated";

export function notifyInboxUpdated(summary?: InboxSummary): void {
  if (typeof window === "undefined") {
    return;
  }
  window.dispatchEvent(new CustomEvent<InboxSummary | undefined>(INBOX_UPDATED_EVENT, { detail: summary }));
}

export async function fetchInboxSummary(): Promise<InboxSummary> {
  return request<InboxSummary>("/api/v1/inbox/summary");
}

export async function fetchInboxItems(params?: {
  tab?: InboxTabKey;
  unread_only?: boolean;
  q?: string;
  page?: number;
  page_size?: number;
}): Promise<InboxListResult> {
  const sp = new URLSearchParams();
  if (params?.tab) sp.set("tab", params.tab);
  if (params?.unread_only) sp.set("unread_only", "true");
  if (params?.q && params.q.trim()) sp.set("q", params.q.trim());
  if (params?.page) sp.set("page", String(params.page));
  if (params?.page_size) sp.set("page_size", String(params.page_size));
  const qs = sp.toString();
  return request<InboxListResult>(`/api/v1/inbox/items${qs ? `?${qs}` : ""}`);
}

export async function resolveInboxInterrupt(
  interruptUid: string,
  payload: Record<string, unknown>,
  status: "resolved" | "cancelled" = "resolved",
): Promise<InboxResolveResult> {
  return request<InboxResolveResult>(`/api/v1/inbox/interrupts/${interruptUid}/resolve`, {
    method: "POST",
    body: JSON.stringify({ payload, status }),
  });
}

export async function updateInboxItemsState(payload: {
  item_keys: string[];
  is_read?: boolean;
  is_archived?: boolean;
}): Promise<{ updated_count: number; summary: InboxSummary }> {
  return request<{ updated_count: number; summary: InboxSummary }>("/api/v1/inbox/items/state", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function markAllInboxRead(payload?: {
  category?: "all" | "automation_delivery" | "run_alert";
  archive?: boolean;
}): Promise<{ updated_count: number; summary: InboxSummary }> {
  return request<{ updated_count: number; summary: InboxSummary }>("/api/v1/inbox/read-all", {
    method: "POST",
    body: JSON.stringify(payload || { category: "all", archive: false }),
  });
}

export type WorkshopDocType = "book" | "whitepaper" | "handbook" | "batch_report";
export type WorkshopProjectState =
  | "draft"
  | "generating_outline"
  | "outline_ready"
  | "running"
  | "paused"
  | "completed"
  | "failed";
export type WorkshopSectionState = "pending" | "running" | "completed" | "failed" | "skipped";

export interface WorkshopSectionItem {
  section_uid: string;
  project_uid: string;
  chapter_index: number;
  chapter_title: string;
  section_index: number;
  title: string;
  outline_points: string[];
  target_words: number;
  state: WorkshopSectionState;
  content_markdown: string | null;
  rolling_summary: string | null;
  word_count: number;
  retry_count: number;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface WorkshopSectionInput {
  section_uid?: string | null;
  chapter_index: number;
  chapter_title: string;
  section_index?: number | null;
  title: string;
  outline_points: string[];
  target_words: number;
}

export interface WorkshopProjectItem {
  project_uid: string;
  owner_id: number;
  title: string;
  topic_prompt: string;
  doc_type: WorkshopDocType;
  style_guide: string;
  glossary: Record<string, string>;
  target_total_words: number;
  agent_uid: string | null;
  model_uid: string | null;
  kb_uids: string[];
  enable_web_search: boolean;
  state: WorkshopProjectState;
  is_running_locally: boolean;
  total_sections: number;
  completed_sections: number;
  failed_sections: number;
  actual_word_count: number;
  progress_percent: number;
  current_section_uid: string | null;
  session_uid: string | null;
  last_run_uid: string | null;
  markdown_artifact_uid: string | null;
  docx_artifact_uid: string | null;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
  create_time: string | null;
  update_time: string | null;
}

export interface WorkshopProjectDetail extends WorkshopProjectItem {
  sections: WorkshopSectionItem[];
  artifacts: ArtifactMeta[];
}

export interface WorkshopProjectCreatePayload {
  title: string;
  topic_prompt: string;
  doc_type?: WorkshopDocType;
  style_guide?: string;
  glossary?: Record<string, string>;
  target_total_words?: number;
  agent_uid?: string | null;
  model_uid?: string | null;
  kb_uids?: string[];
  enable_web_search?: boolean;
  sections?: WorkshopSectionInput[];
  auto_generate_outline?: boolean;
  auto_start?: boolean;
}

export interface WorkshopProjectUpdatePayload {
  title?: string;
  topic_prompt?: string;
  doc_type?: WorkshopDocType;
  style_guide?: string;
  glossary?: Record<string, string>;
  target_total_words?: number;
  agent_uid?: string | null;
  model_uid?: string | null;
  kb_uids?: string[];
  enable_web_search?: boolean;
  sections?: WorkshopSectionInput[];
}

export async function fetchWorkshopProjects(params?: {
  state?: string;
  doc_type?: string;
  q?: string;
  page?: number;
  page_size?: number;
}): Promise<PaginatedResult<WorkshopProjectItem>> {
  const sp = new URLSearchParams();
  if (params?.state) sp.set("state", params.state);
  if (params?.doc_type) sp.set("doc_type", params.doc_type);
  if (params?.q && params.q.trim()) sp.set("q", params.q.trim());
  if (params?.page) sp.set("page", String(params.page));
  if (params?.page_size) sp.set("page_size", String(params.page_size));
  const qs = sp.toString();
  return request<PaginatedResult<WorkshopProjectItem>>(`/api/v1/workshop/projects${qs ? `?${qs}` : ""}`);
}

export async function createWorkshopProject(payload: WorkshopProjectCreatePayload): Promise<WorkshopProjectDetail> {
  return request<WorkshopProjectDetail>("/api/v1/workshop/projects", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchWorkshopProjectDetail(projectUid: string): Promise<WorkshopProjectDetail> {
  return request<WorkshopProjectDetail>(`/api/v1/workshop/projects/${projectUid}`);
}

export async function updateWorkshopProject(
  projectUid: string,
  payload: WorkshopProjectUpdatePayload,
): Promise<WorkshopProjectDetail> {
  return request<WorkshopProjectDetail>(`/api/v1/workshop/projects/${projectUid}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function deleteWorkshopProject(projectUid: string): Promise<{ project_uid: string; deleted: boolean }> {
  return request<{ project_uid: string; deleted: boolean }>(`/api/v1/workshop/projects/${projectUid}`, {
    method: "DELETE",
  });
}

export async function generateWorkshopOutline(
  projectUid: string,
  payload?: {
    chapter_count?: number | null;
    sections_per_chapter?: number | null;
    auto_start?: boolean;
    run_in_background?: boolean;
  },
): Promise<WorkshopProjectDetail> {
  return request<WorkshopProjectDetail>(`/api/v1/workshop/projects/${projectUid}/generate-outline`, {
    method: "POST",
    body: JSON.stringify(payload || {}),
  });
}

export async function startWorkshopProject(projectUid: string): Promise<WorkshopProjectDetail> {
  return request<WorkshopProjectDetail>(`/api/v1/workshop/projects/${projectUid}/start`, {
    method: "POST",
  });
}

export async function pauseWorkshopProject(projectUid: string): Promise<WorkshopProjectDetail> {
  return request<WorkshopProjectDetail>(`/api/v1/workshop/projects/${projectUid}/pause`, {
    method: "POST",
  });
}

export async function updateWorkshopSection(
  projectUid: string,
  sectionUid: string,
  payload: {
    chapter_index?: number;
    chapter_title?: string;
    title?: string;
    outline_points?: string[];
    target_words?: number;
    state?: WorkshopSectionState;
    content_markdown?: string;
  },
): Promise<WorkshopProjectDetail> {
  return request<WorkshopProjectDetail>(`/api/v1/workshop/projects/${projectUid}/sections/${sectionUid}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function regenerateWorkshopSection(
  projectUid: string,
  sectionUid: string,
): Promise<WorkshopProjectDetail> {
  return request<WorkshopProjectDetail>(`/api/v1/workshop/projects/${projectUid}/sections/${sectionUid}/regenerate`, {
    method: "POST",
  });
}

export async function exportWorkshopProject(projectUid: string): Promise<WorkshopProjectDetail> {
  return request<WorkshopProjectDetail>(`/api/v1/workshop/projects/${projectUid}/export`, {
    method: "POST",
  });
}

export type PublishedAppCategory = "data_analysis" | "doc_audit" | "engineering" | "operations" | "general";
export type PublishedAppVisibility = "private" | "workspace" | "public";
export type PublishedAppTargetType = "agent" | "team" | "skill";
export type AppFormFieldType = "text" | "textarea" | "number" | "select" | "multi_select" | "switch";

export interface AppFormFieldSchema {
  key: string;
  label: string;
  field_type: AppFormFieldType;
  required: boolean;
  placeholder: string;
  help_text: string;
  default_value?: unknown;
  options: string[];
  min_value?: number | null;
  max_value?: number | null;
}

export interface PublishedAppItem {
  app_uid: string;
  code: string;
  owner_id: number;
  owner_name: string;
  can_manage: boolean;
  name: string;
  description: string;
  category: PublishedAppCategory;
  icon: string;
  visibility: PublishedAppVisibility;
  is_enabled: boolean;
  target_type: PublishedAppTargetType;
  target_name: string;
  agent_uid: string | null;
  team_uid: string | null;
  skill_uids: string[];
  kb_uids: string[];
  model_uid: string | null;
  enable_web_search: boolean;
  enable_code_interpreter: boolean;
  form_schema: AppFormFieldSchema[];
  allow_file_upload: boolean;
  require_file_upload: boolean;
  upload_hint: string;
  allowed_extensions: string[];
  prompt_template: string;
  submit_button_text: string;
  show_execution_steps: boolean;
  run_count: number;
  app_path: string;
  create_time: string | null;
  update_time: string | null;
}

export interface PublishedAppUpsertPayload {
  code?: string | null;
  name: string;
  description?: string;
  category?: PublishedAppCategory;
  icon?: string;
  visibility?: PublishedAppVisibility;
  is_enabled?: boolean;
  target_type?: PublishedAppTargetType;
  agent_uid?: string | null;
  team_uid?: string | null;
  skill_uids?: string[];
  kb_uids?: string[];
  model_uid?: string | null;
  enable_web_search?: boolean;
  enable_code_interpreter?: boolean;
  form_schema?: AppFormFieldSchema[];
  allow_file_upload?: boolean;
  require_file_upload?: boolean;
  upload_hint?: string;
  allowed_extensions?: string[];
  prompt_template?: string;
  submit_button_text?: string;
  show_execution_steps?: boolean;
}

export interface SkillSchemaHintResult {
  skill_uid: string;
  skill_code: string;
  suggested_name: string;
  suggested_code: string;
  suggested_description: string;
  suggested_form_schema: AppFormFieldSchema[];
  suggested_allow_file_upload: boolean;
  suggested_require_file_upload: boolean;
  suggested_allowed_extensions: string[];
  suggested_upload_hint: string;
  suggested_prompt_template: string;
}

export interface PublishedAppHistoryRunItem {
  run_uid: string;
  session_uid: string;
  state: string;
  inputs: Record<string, unknown>;
  output_summary: string;
  error_message: string | null;
  artifacts: ArtifactMeta[];
  started_at: string | null;
  finished_at: string | null;
  create_time: string | null;
}

export async function fetchPublishedApps(params?: {
  category?: string;
  target_type?: string;
  mine_only?: boolean;
  include_disabled?: boolean;
  q?: string;
  page?: number;
  page_size?: number;
}): Promise<PaginatedResult<PublishedAppItem>> {
  const sp = new URLSearchParams();
  if (params?.category) sp.set("category", params.category);
  if (params?.target_type) sp.set("target_type", params.target_type);
  if (params?.mine_only) sp.set("mine_only", "true");
  if (params?.include_disabled) sp.set("include_disabled", "true");
  if (params?.q && params.q.trim()) sp.set("q", params.q.trim());
  if (params?.page) sp.set("page", String(params.page));
  if (params?.page_size) sp.set("page_size", String(params.page_size));
  const qs = sp.toString();
  return request<PaginatedResult<PublishedAppItem>>(`/api/v1/apps${qs ? `?${qs}` : ""}`);
}

export async function fetchPublishedAppDetail(appRef: string): Promise<PublishedAppItem> {
  return request<PublishedAppItem>(`/api/v1/apps/${encodeURIComponent(appRef)}`);
}

export async function createPublishedApp(payload: PublishedAppUpsertPayload): Promise<PublishedAppItem> {
  return request<PublishedAppItem>("/api/v1/apps", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updatePublishedApp(
  appRef: string,
  payload: Partial<PublishedAppUpsertPayload>,
): Promise<PublishedAppItem> {
  return request<PublishedAppItem>(`/api/v1/apps/${encodeURIComponent(appRef)}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function deletePublishedApp(appRef: string): Promise<{ app_uid: string; deleted: boolean }> {
  return request<{ app_uid: string; deleted: boolean }>(`/api/v1/apps/${encodeURIComponent(appRef)}`, {
    method: "DELETE",
  });
}

export async function fetchSkillSchemaHint(skillUid: string): Promise<SkillSchemaHintResult> {
  return request<SkillSchemaHintResult>(`/api/v1/apps/skill-schema-hint/${encodeURIComponent(skillUid)}`);
}

export async function fetchMyPublishedAppRuns(
  appRef: string,
  limit = 20,
): Promise<PublishedAppHistoryRunItem[]> {
  return request<PublishedAppHistoryRunItem[]>(
    `/api/v1/apps/${encodeURIComponent(appRef)}/my-runs?limit=${limit}`,
  );
}
