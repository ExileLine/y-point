import type { Message, RunAgentInput } from "@ag-ui/core";
import type { AgUiFrame } from "./ag-ui";
const API_ROOT = "/api/v1";
const browserAuthHeaders = { "X-YP-Browser": "1" };
const sessionChannel = new BroadcastChannel("yp:auth");
sessionStorage.removeItem("yp.access_token");
sessionStorage.removeItem("yp.refresh_token");

type Envelope<T> = { code: number; message: string; data: T };

export type User = {
  id: number;
  username: string | null;
  nickname: string | null;
  role: string;
};

export type KnowledgeAnswerMode = "auto" | "knowledge_only";

export type ModelThinkingMode = "auto" | "enabled" | "disabled";

export type ArtifactTool = "create_text_artifact" | "create_document_artifact" | "create_spreadsheet_artifact" | "create_presentation_artifact";

export type Agent = {
  id: number;
  name: string;
  description: string | null;
  workspace_aliases?: string[] | null;
  artifact_tools?: ArtifactTool[] | null;
  workspace_ledger?: string | null;
  icon: string | null;
  system_prompt: string;
  prompt_version?: number;
  welcome_message: string | null;
  default_model_id: number;
  temperature: string;
  max_output_tokens: number | null;
  thinking_mode: ModelThinkingMode;
  knowledge_mode: KnowledgeAnswerMode;
  model_timeout_seconds: number | null;
  tool_timeout_seconds: number;
  max_model_calls: number | null;
  max_tool_calls: number | null;
  max_total_tokens: number | null;
  max_estimated_cost: string | null;
  enabled: boolean;
  version: number;
  skill_ids: number[];
  tool_ids: number[];
  mcp_connections?: AgentMcpConnection[];
  knowledge_base_ids: number[];
  create_time?: string;
  update_time: string;
};

export type SharedAgent = Pick<Agent, "id" | "name" | "description" | "icon" | "welcome_message" | "enabled"> & {
  owner_id: number;
};

export type AgentPage = { items: Agent[]; total: number; page: number; page_size: number };
export type Model = {
  id: number;
  provider_id: number;
  display_name: string;
  external_id: string;
  capabilities: string[];
  verified_capabilities: string[];
  capabilities_verified: boolean;
  availability_failure?: string | null;
  availability_checked_at?: string | null;
  context_window: number | null;
  input_price: string | null;
  output_price: string | null;
  price_currency: string;
  is_default: boolean;
  status: number | null;
};

export type AgentModelOption = Pick<Model, "id" | "display_name" | "context_window"> & { selectable?: boolean; notice?: string | null };
export type ProviderKind = {
  kind: string;
  display_name: string;
  required_fields: string[];
  optional_fields: string[];
  suggested_base_url: string | null;
};
export type Provider = {
  id: number;
  name: string;
  kind: string;
  base_url: string;
  has_api_key: boolean;
  has_custom_headers: boolean;
  api_version: string | null;
  region: string | null;
  timeout_seconds: number;
  remark: string | null;
  status: number | null;
};
export type ProviderDraft = {
  name: string;
  kind?: string;
  base_url?: string | null;
  api_key?: string;
  custom_headers?: Record<string, string> | null;
  api_version?: string | null;
  region?: string | null;
  timeout_seconds?: number;
  remark?: string | null;
  status?: number;
};
export type ModelDraft = {
  provider_id: number;
  external_id: string;
  display_name: string;
  capabilities: string[];
  context_window?: number | null;
  input_price?: string | null;
  output_price?: string | null;
  price_currency: string;
  status: number;
};
export type ProbeResult = { available: boolean; latency_ms: number; upstream_status_code: number | null; failure: string | null };
export type DiscoveryResult = ProbeResult & { models: { external_id: string; display_name: string; already_added: boolean }[] };
export type CapabilityTestResult = { capability: string; result: ProbeResult; verified_capabilities: string[] };

type Tokens = { access_token: string; session_id: string; expires_in: number };

export class ApiError extends Error {
  constructor(message: string, public status: number, public code?: number, public data?: unknown) {
    super(message);
    this.name = "ApiError";
  }
}

let accessToken: string | null = null;
let browserSessionId: string | null = null;
let sessionGeneration = 0;
let synchronizingSession = false;

export function clearSession(): void {
  accessToken = null;
  browserSessionId = null;
  sessionGeneration += 1;
  refreshing = null;
  synchronizingSession = false;
}

function expireSession(): void {
  clearSession();
  window.dispatchEvent(new Event("yp:session-expired"));
}

sessionChannel.onmessage = ({ data }: MessageEvent<unknown>) => {
  if (data === "login") {
    clearSession();
    synchronizingSession = true;
    window.dispatchEvent(new Event("yp:session-changed"));
  } else if (data === "logout" || data === "changed") {
    expireSession();
  }
};

async function readResponse<T>(response: Response): Promise<T> {
  let payload: Envelope<T> | undefined;
  try {
    payload = (await response.json()) as Envelope<T>;
  } catch {
    throw new ApiError("服务端返回了无法读取的响应", response.status);
  }
  if (!response.ok || payload.code >= 400) {
    throw new ApiError(payload.message || "请求失败", response.status, payload.code, payload.data);
  }
  return payload.data;
}

let refreshing: Promise<boolean> | null = null;

async function fetchBrowserRefresh(generation: number): Promise<Tokens | null> {
  for (const delay of [0, 100, 250, 500]) {
    if (delay > 0) await new Promise<void>((resolve) => window.setTimeout(resolve, delay));
    if (generation !== sessionGeneration) return null;
    const response = await fetch(`${API_ROOT}/auth/browser/refresh`, {
      method: "POST",
      headers: browserAuthHeaders,
    });
    if (response.status !== 409) return readResponse<Tokens>(response);
  }
  return null;
}

async function refreshSession(): Promise<boolean> {
  if (!refreshing) {
    const generation = sessionGeneration;
    const request = fetchBrowserRefresh(generation)
      .then((tokens) => {
        if (!tokens || generation !== sessionGeneration) return false;
        if (browserSessionId !== null && browserSessionId !== tokens.session_id) {
          expireSession();
          return false;
        }
        browserSessionId = tokens.session_id;
        accessToken = tokens.access_token;
        return true;
      })
      .catch((error: unknown) => {
        if (generation === sessionGeneration && error instanceof ApiError && error.status === 401) {
          expireSession();
        }
        return false;
      })
      .finally(() => {
        if (refreshing === request) refreshing = null;
      });
    refreshing = request;
  }
  return refreshing;
}

async function authorizedFetch(path: string, init: RequestInit = {}, retry = true): Promise<Response> {
  if (synchronizingSession && path !== "/auth/me" && path !== "/auth/login" && path !== "/auth/browser/logout") {
    throw new ApiError("正在同步登录状态，请稍后重试", 409);
  }
  const sentToken = accessToken;
  const generation = sessionGeneration;
  const headers = new Headers(init.headers);
  if (sentToken) headers.set("Authorization", `Bearer ${sentToken}`);
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  let response: Response;
  try {
    response = await fetch(`${API_ROOT}${path}`, { ...init, headers });
  } catch {
    throw new ApiError("无法连接服务端", 0);
  }
  if (response.status === 401 && retry && generation === sessionGeneration
    && ((accessToken !== null && accessToken !== sentToken) || await refreshSession()) && generation === sessionGeneration) {
    return authorizedFetch(path, init, false);
  }
  if (response.status === 401 && generation === sessionGeneration && sentToken && sentToken === accessToken && path !== "/auth/login") {
    expireSession();
  }
  if (generation !== sessionGeneration && response.status !== 401) {
    throw new ApiError("登录状态已更新，请重试", 409);
  }
  return response;
}

export async function request<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
  return readResponse<T>(await authorizedFetch(path, init, retry));
}

export async function login(identifier: string, password: string): Promise<User> {
  clearSession();
  const tokens = await request<Tokens>("/auth/login", {
    method: "POST",
    headers: browserAuthHeaders,
    body: JSON.stringify({ identifier, password }),
  }, false);
  accessToken = tokens.access_token;
  browserSessionId = tokens.session_id;
  try {
    const user = await getMe();
    sessionChannel.postMessage("login");
    return user;
  } catch (error) {
    clearSession();
    throw error;
  }
}

export async function getMe(): Promise<User> {
  const generation = sessionGeneration;
  const user = await request<User>("/auth/me");
  if (generation === sessionGeneration) synchronizingSession = false;
  return user;
}

export async function logout(): Promise<void> {
  await request<void>("/auth/browser/logout", { method: "POST", headers: browserAuthHeaders }, false);
  expireSession();
  sessionChannel.postMessage("logout");
}

export type ManagedUser = User & { mail: string | null; status: number | null; last_login_at: string | null };
export type AuditResourceType = "approval" | "auth_session" | "workflow" | "workspace_turn";
export type AuditEvent = {
  id: number;
  actor_id: number | null;
  target_id: number | null;
  action: string;
  create_time: string;
  ip: string | null;
  request_id: string | null;
  resource_type: AuditResourceType | null;
  resource_id: string | null;
};
export type AuditPage = { items: AuditEvent[]; next_before_id: number | null };

export const listUsers = (page: number): Promise<{ items: ManagedUser[]; total: number }> => request(`/users?page=${page}&page_size=20`);
export function listAuditEvents(beforeId: number | null, resourceType: string, requestId: string): Promise<AuditPage> {
  const params = new URLSearchParams({ paginated: "true" });
  if (beforeId !== null) params.set("before_id", String(beforeId));
  if (resourceType) params.set("resource_type", resourceType);
  if (requestId) params.set("request_id", requestId);
  return request(`/users/audit/events?${params}`);
}
export const createUser = (draft: { username: string; password: string; role: string; nickname?: string; mail?: string }): Promise<ManagedUser> =>
  request("/users", { method: "POST", body: JSON.stringify(draft) });
export const setUserStatus = (id: number, status: 0 | 1): Promise<ManagedUser> =>
  request(`/users/${id}`, { method: "PUT", body: JSON.stringify({ status }) });
export const resetUserPassword = (id: number, password: string): Promise<void> =>
  request(`/users/${id}/reset-password`, { method: "POST", body: JSON.stringify({ new_password: password }) });
export async function changePassword(current: string, password: string): Promise<void> {
  await request("/auth/password", { method: "POST", body: JSON.stringify({ current_password: current, new_password: password }) });
  expireSession();
  sessionChannel.postMessage("logout");
}

export function listAgents(page: number, query = ""): Promise<AgentPage> {
  const params = new URLSearchParams({ page: String(page), page_size: "20" });
  if (query) params.set("q", query);
  return request<AgentPage>(`/agents?${params}`);
}

export function listSharedAgents(): Promise<SharedAgent[]> {
  return request<SharedAgent[]>("/agents/shared");
}

export function getAgent(id: number): Promise<Agent> {
  return request<Agent>(`/agents/${id}`);
}

export function getSharedAgent(id: number): Promise<SharedAgent> {
  return request<SharedAgent>(`/agents/shared/${id}`);
}

export function listModels(): Promise<Model[]> {
  return request<Model[]>("/models");
}

export function listAgentModels(): Promise<AgentModelOption[]> {
  return request<AgentModelOption[]>("/models/available");
}

export const listProviderKinds = (): Promise<ProviderKind[]> => request("/providers/kinds");
export const listProviders = (): Promise<Provider[]> => request("/providers");
export const createProvider = (draft: ProviderDraft): Promise<Provider> => request("/providers", { method: "POST", body: JSON.stringify(draft) });
export const updateProvider = (id: number, draft: Partial<ProviderDraft>): Promise<Provider> => request(`/providers/${id}`, { method: "PUT", body: JSON.stringify(draft) });
export const deleteProvider = (id: number): Promise<void> => request(`/providers/${id}`, { method: "DELETE" });
export const testProvider = (id: number): Promise<ProbeResult> => request(`/providers/${id}/test`, { method: "POST" });
export const discoverModels = (id: number, signal?: AbortSignal): Promise<DiscoveryResult> => request(`/providers/${id}/available-models`, { signal });
export const createModel = (draft: ModelDraft): Promise<Model> => request("/models", { method: "POST", body: JSON.stringify(draft) });
export const updateModel = (id: number, draft: Partial<ModelDraft>): Promise<Model> => request(`/models/${id}`, { method: "PUT", body: JSON.stringify(draft) });
export const deleteModel = (id: number): Promise<void> => request(`/models/${id}`, { method: "DELETE" });
export const setDefaultModel = (id: number): Promise<Model> => request(`/models/${id}/default`, { method: "POST" });
export const testModel = (id: number): Promise<ProbeResult> => request(`/models/${id}/test`, { method: "POST" });
export const testModelCapability = (id: number, capability: string): Promise<CapabilityTestResult> => request(`/models/${id}/capabilities/test`, { method: "POST", body: JSON.stringify({ capability }) });
export const importModels = (provider_id: number, models: { external_id: string; display_name: string; capabilities: string[] }[]): Promise<{ created: Model[]; skipped_existing: string[] }> => request("/models/import", { method: "POST", body: JSON.stringify({ provider_id, models }) });

export type AgentDraft = {
  name: string;
  description?: string | null;
  workspace_aliases?: string[] | null;
  artifact_tools?: ArtifactTool[] | null;
  workspace_ledger?: string | null;
  system_prompt: string;
  welcome_message?: string | null;
  default_model_id?: number;
  temperature?: string;
  max_output_tokens?: number | null;
  thinking_mode?: ModelThinkingMode;
  knowledge_mode?: KnowledgeAnswerMode;
  model_timeout_seconds?: number | null;
  tool_timeout_seconds?: number;
  max_model_calls?: number | null;
  max_tool_calls?: number | null;
  max_total_tokens?: number | null;
  max_estimated_cost?: string | null;
  enabled: boolean;
  skill_ids?: number[];
  tool_ids?: number[];
  mcp_connections?: AgentMcpConnection[];
  knowledge_base_ids?: number[];
};

export type ToolEnvironment = {
  image?: string | null;
  state: "not_required" | "pending" | "building" | "ready" | "failed";
  failure_code: string | null;
  message: string | null;
  locked_requirements: { name: string; version: string; sha256: string }[];
};
export type ToolApprovalMode = "inherit" | "writes" | "always" | "never";
export type ToolCallability = {
  status: "direct" | "approval_required" | "blocked"; reason: string | null; message: string; action: string | null;
  policy: { tool_policy_version?: number; connection_policy_version?: number | null; mode: string; source: string; requires_approval: boolean; constraints: string[] } | null;
};
export type UserTool = {
  id: number; owner_id: number; name: string; display_name?: string; model_name: string; description: string;
  kind: "script" | "mcp"; visibility: "private" | "public"; enabled: boolean; current_version: number;
  input_schema?: Record<string, unknown>; script_language?: "python" | "bash" | null;
  mcp_connection_id?: number | null; mcp_connection_version?: number | null; mcp_transport?: "streamable_http" | "stdio" | null;
  source_code?: string | null; mcp_tool_name?: string | null;
  has_credentials?: boolean; share_credentials?: boolean; requires_approval?: boolean;
  verified?: boolean; requirements?: string[]; environment?: ToolEnvironment;
  approval_mode?: ToolApprovalMode; effect?: "read" | "write"; effect_source?: string; callability?: ToolCallability; callability_checked_at?: string;
  recovery_policy?: "safe" | "manual" | "idempotent"; idempotency_key_field?: string | null;
  read_confirmation?: { reason: string; definition_hash: string } | null;
};
export const toolDisplayName = (tool: UserTool): string => tool.display_name || tool.name;
export type ToolDraft = {
  name?: string; display_name?: string; description: string; kind: "script" | "mcp"; visibility: "private" | "public";
  input_schema?: Record<string, unknown> | null; script_language?: "python" | "bash" | null;
  mcp_connection_id?: number | null;
  source_code?: string | null; mcp_tool_name?: string | null;
  requires_approval?: boolean; requirements?: string[];
  approval_mode?: ToolApprovalMode; effect?: "read" | "write"; read_only_reason?: string;
  recovery_policy?: "manual" | "idempotent"; idempotency_key_field?: string;
};
export type ToolCatalog = {
  builtin: { model_name: string; description: string; kind: "builtin"; visibility: "builtin" }[];
  user_tools: UserTool[];
};
export type DiscoveredTool = { name: string; description: string; input_schema: Record<string, unknown>; read_only?: boolean | null; annotations?: Record<string, unknown> };
export const listToolCatalog = (): Promise<ToolCatalog> => request("/tools/catalog");
export const getUserTool = (id: number): Promise<UserTool> => request(`/tools/${id}`);
export const createUserTool = (draft: ToolDraft): Promise<UserTool> => request("/tools", { method: "POST", body: JSON.stringify(draft) });
export const updateUserTool = (
  id: number,
  draft: { expected_version: number; enabled?: boolean } & Omit<Partial<ToolDraft>, "name" | "kind" | "script_language">,
): Promise<UserTool> =>
  request(`/tools/${id}`, { method: "PUT", body: JSON.stringify(draft) });
export const retryToolEnvironment = (id: number, expectedVersion: number): Promise<UserTool> =>
  request(`/tools/${id}/environment/retry`, { method: "POST", body: JSON.stringify({ expected_version: expectedVersion }) });
export const deleteUserTool = (id: number): Promise<void> => request(`/tools/${id}`, { method: "DELETE" });
type ScriptTestReceipt = { job_id: string };
type ScriptTestStatus =
  | { state: "queued" | "running" }
  | { state: "failed"; error: string }
  | { state: "completed"; result: string; verified: true; path: string | null };

async function waitForScriptTest(receipt: ScriptTestReceipt): Promise<Extract<ScriptTestStatus, { state: "completed" }>> {
  const deadline = Date.now() + 8 * 60_000;
  while (Date.now() < deadline) {
    const result = await request<ScriptTestStatus>(`/tools/script-tests/${encodeURIComponent(receipt.job_id)}`, {
      cache: "no-store",
    });
    if (result.state === "completed") return result;
    if (result.state === "failed") throw new ApiError(result.error, 400);
    await new Promise<void>((resolve) => window.setTimeout(resolve, 1000));
  }
  throw new ApiError("等待试运行结果超时", 408);
}

export async function testUserTool(id: number, args: Record<string, unknown>): Promise<{ result: string }> {
  return waitForScriptTest(await request<ScriptTestReceipt>(`/tools/${id}/test`, {
    method: "POST", body: JSON.stringify({ arguments: args }),
  }));
}
export type McpConnection = {
  auth_type?: "none" | "bearer" | "api_key" | "oauth"; oauth_issuer?: string | null; oauth_client_id?: string | null; api_key_header?: string | null; header_names?: string[]; sensitive_header_names?: string[]; has_auth_key?: boolean; config_revoked_through?: number;
  id: number; name: string; version: number; transport: "streamable_http" | "stdio";
  url: string | null; stdio_profile: string | null; args: string[]; enabled: boolean; stateful: boolean;
  has_credentials: boolean; share_credentials: boolean; credentials_revoked_through: number; approval_mode?: Exclude<ToolApprovalMode, "inherit">;
};
export type McpConnectionDraft = {
  auth_type?: "none" | "bearer" | "api_key" | "oauth"; oauth_issuer?: string | null; oauth_client_id?: string | null; api_key?: string; api_key_header?: string; headers?: Record<string, string>; sensitive_headers?: Record<string, string | null>;
  name: string; transport: "streamable_http" | "stdio"; url?: string; stdio_profile?: string; stateful?: boolean;
  args?: string[]; env?: Record<string, string>; bearer_token?: string; share_credentials: boolean; enabled: boolean; approval_mode?: Exclude<ToolApprovalMode, "inherit">;
};
export const listMcpConnections = (): Promise<McpConnection[]> => request("/mcp-connections");
export const listMcpStdioProfiles = (): Promise<{ name: string; env_keys: string[] }[]> => request("/mcp-connections/stdio-profiles");
export const createMcpConnection = (draft: McpConnectionDraft): Promise<McpConnection> =>
  request("/mcp-connections", { method: "POST", body: JSON.stringify(draft) });
export const updateMcpConnection = (id: number, draft: McpConnectionDraft & { expected_version: number; clear_credentials: boolean }): Promise<McpConnection> =>
  request(`/mcp-connections/${id}`, { method: "PUT", body: JSON.stringify(draft) });
export const deleteMcpConnection = (id: number): Promise<void> => request(`/mcp-connections/${id}`, { method: "DELETE" });
export const startMcpOAuth = (id: number): Promise<{ authorization_url: string }> =>
  request(`/mcp-connections/${id}/oauth/start`, { method: "POST" });
export const finishMcpOAuth = (id: number, body: { oauth_code: string; oauth_state: string; issuer?: string }): Promise<void> =>
  request(`/mcp-connections/${id}/oauth/finish`, { method: "POST", body: JSON.stringify(body) });
export const revokeMcpOAuth = (id: number): Promise<void> =>
  request(`/mcp-connections/${id}/oauth`, { method: "DELETE" });
export const discoverMcpConnection = (id: number): Promise<DiscoveredTool[]> => request(`/mcp-connections/${id}/discover`, { method: "POST" });

export type SkillReportTemplate = { template_key?: string; artifact_id: string; filename: string; sha256: string; fields_schema: Record<string, unknown> };
export type Skill = {
  id: number; owner_id: number; name: string; description: string; category: string | null;
  visibility: "private" | "public"; enabled: boolean; current_version: number;
  files?: Record<string, string>; manifest?: { path: string; bytes: number; sha256: string }[];
  report_templates?: SkillReportTemplate[];
  report_template?: SkillReportTemplate | null;
};
export const listSkills = (): Promise<Skill[]> => request("/skills");
export const getSkill = (id: number): Promise<Skill> => request(`/skills/${id}`);
export const deleteSkill = (id: number): Promise<void> => request(`/skills/${id}`, { method: "DELETE" });

async function fileRequest(path: string, init: RequestInit = {}, retry = true): Promise<Response> {
  const response = await authorizedFetch(path, init, retry);
  if (!response.ok) {
    await readResponse(response);
    throw new ApiError("文件操作失败", response.status);
  }
  return response;
}
export async function downloadSkill(id?: number): Promise<void> {
  const response = await fileRequest(id ? `/skills/${id}/export` : "/skills/template");
  await saveFileResponse(response, id ? `skill-${id}.zip` : "skill-template.zip");
}

function downloadFilename(response: Response, fallback: string): string {
  const disposition = response.headers.get("Content-Disposition") || "";
  const encoded = /filename\*=utf-8''([^;]+)/i.exec(disposition);
  const plain = /filename=(?:"([^"]*)"|([^;]+))/i.exec(disposition);
  let filename = plain?.[1] || plain?.[2]?.trim() || fallback;
  if (encoded) {
    try { filename = decodeURIComponent(encoded[1].trim()); } catch { /* Use the plain name or message filename. */ }
  }
  return filename.split(/[\\/]/).pop()?.replace(/[\u0000-\u001f\u007f]/g, "").trim() || "download";
}

/** 通过已授权的文件接口下载个人记忆。 */
export async function downloadMemories(): Promise<void> {
  const response = await fileRequest("/memories/export", { cache: "no-store" });
  await saveFileResponse(response, "personal-memories.json");
}

async function saveFileResponse(response: Response, fallback: string): Promise<void> {
  // Blob preserves binary data and MIME; even HTML is saved rather than opened in the app.
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = downloadFilename(response, fallback);
  document.body.append(anchor);
  try { anchor.click(); } finally {
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

export async function getKnowledgePdfPage(baseId: number, chunkId: number, signal?: AbortSignal): Promise<Blob> {
  const response = await fileRequest(`/knowledge-bases/${baseId}/citations/${chunkId}/page-image`, { signal, cache: "no-store" });
  if (!response.headers.get("Content-Type")?.startsWith("image/png")) throw new ApiError("PDF 原页响应格式无效", 502);
  return response.blob();
}

export async function downloadArtifact(artifactId: string, filename: string): Promise<void> {
  const response = await fileRequest(`/artifacts/${encodeURIComponent(artifactId)}/download`);
  await saveFileResponse(response, filename);
}

export type AgentShare = { user_id: number; username: string };
export const listAgentShares = (agentId: number): Promise<AgentShare[]> => request(`/agents/${agentId}/shares`);
export const searchShareTargets = (query: string): Promise<AgentShare[]> => request(`/agents/share-targets?query=${encodeURIComponent(query)}`);
export const grantAgentShare = (agentId: number, userId: number): Promise<AgentShare> => request(`/agents/${agentId}/shares`, { method: "POST", body: JSON.stringify({ user_id: userId }) });
export const revokeAgentShare = (agentId: number, userId: number): Promise<void> => request(`/agents/${agentId}/shares/${userId}`, { method: "DELETE" });
export const deleteAgent = (agentId: number): Promise<void> => request(`/agents/${agentId}`, { method: "DELETE" });

export type SessionApprovalScope = "once" | "tool" | "all";
export type SessionApprovalPolicy = {
  mode: "ask" | "allow_tools" | "allow_all"; version: number;
  tools: { tool_id: number; tool_version: number; name: string }[];
  allow_all_available: boolean; force_approval: boolean;
};
export type AgentSession = {
  source_session_id?: string | null;
  source_run_id?: string | null;
  source_checkpoint_id?: string | null;
  replayed_attachment?: AttachmentRange & { filename: string; sha256: string } | null;
  id: string;
  agent_id: number;
  thread_id: string;
  model_id: number | null;
  title: string;
  archived: boolean;
  approval_policy?: SessionApprovalPolicy;
  version: number;
  create_time: string;
  update_time: string;
};
export type AgentSessionPage = { items: AgentSession[]; total: number; page: number; page_size: number };
export type ArtifactPreview = {
  artifact_id: string;
  filename: string;
  media_type: string;
  kind: "text" | "markdown" | "html" | "sheets";
  content: string;
  sheets: { name: string; rows: string[][] }[];
  truncated: boolean;
  notice: string | null;
};
export const getArtifactPreview = (artifactId: string, signal?: AbortSignal): Promise<ArtifactPreview> =>
  request(`/artifacts/${encodeURIComponent(artifactId)}/preview`, { signal, cache: "no-store" });

export type MessageArtifact = { tool_result?: ToolResultSource | null; sha256?: string; media_type?: string; byte_size?: number; artifact_id: string; filename: string; available: boolean; included_in_context?: boolean; template_source?: { skill_id: number; skill_name?: string; skill_version: number; template_name?: string } | null };
export type AttachmentRange = { artifact_id: string; start: number; end: number; total_characters: number };
export type RunCall = {
  attachment_range?: AttachmentRange | null;
  call_id: string;
  kind: "skill" | "tool" | "knowledge" | "memory" | "mcp";
  name: string;
  status: "running" | "succeeded" | "failed" | "interrupted";
  sequence: number;
  started_at?: string | null;
  finished_at?: string | null;
  elapsed_ms?: number | null;
  failure_code?: string | null;
  failure_reason?: string | null;
};
export type SessionMetrics = {
  run_count: number; active_run_count: number; elapsed_ms: number; total_tokens: number | null;
  missing_duration_runs: number; calculated_at: string;
};
export type RunMetrics = { prompt_version?: number | null; context_budget?: ContextBudget | null; elapsed_ms: number | null; total_tokens: number | null };
export type SessionModelOption = {
  id: number; display_name: string; provider_name: string; verified_capabilities: string[];
  context_window: number | null; selectable: boolean; reason: string | null; notice: string | null;
};
export type SessionMessage = {
  inherited?: boolean;
  model_id?: number | null;
  model_name?: string | null;
  provider_name?: string | null;
  id: number;
  run_id: string;
  role: "user" | "assistant";
  content: string;
  create_time: string;
  attachments: MessageArtifact[];
  artifacts: MessageArtifact[];
  calls?: RunCall[];
  reasoning_content?: string;
  partial_content?: string;
  run_state?: string | null;
  failure_code?: string | null;
  metrics?: RunMetrics | null;
};
export type RunDiagnosticPhase = "queued" | "waiting_for_approval" | "waiting_for_model" | "model_responding" | "executing_tool" | "cancelling" | "executor_lease_expired" | "terminal" | "unknown";
export type RunDiagnostics = {
  phase: RunDiagnosticPhase;
  reason_code: "queue_deadline_reached" | "lease_expired" | "insufficient_evidence" | null;
  observed_at: string;
  phase_started_at: string | null;
  queue_wait_ms: number | null;
};
export type HumanPause = {
  status: "requested" | "waiting" | "ready" | "resumed";
  version: string;
  boundary: "before_model" | "before_tools" | "ask_user" | null;
  question?: string | null;
  tool_names: string[];
  expires_at: string | null;
};
export type SessionRun = { human_pause?: HumanPause | null; context_budget?: ContextBudget | null; publish_answer_artifact?: boolean; agent_knowledge_mode?: KnowledgeAnswerMode; reported_total_tokens?: number; model_id?: number | null; id: string; session_id: string | null; agent_id: number | null; state: string; failure_code: string | null; create_time: string; update_time: string;
  event_seq?: number; diagnostics?: RunDiagnostics; estimated_cost?: string; cost_currency?: string | null;
  prompt_version?: number | null; model_call_count?: number; max_model_calls?: number | null;
  tool_call_count?: number; max_tool_calls?: number | null; max_total_tokens?: number | null;
  max_estimated_cost?: string | null;
};
export type RunMessage = Pick<SessionMessage, "role" | "content" | "create_time" | "attachments" | "artifacts">;
export type WorkerStatus = {
  worker_available: boolean;
  active_workers: number;
  latest_heartbeat_at: string | null;
  queued_runs: number;
  oldest_queued_seconds: number | null;
  expired_running_runs: number;
  window_started_at?: string;
  window_ended_at?: string;
  run_failure_rate?: number | null;
  run_sample_count?: number;
  avg_tool_duration_ms?: number | null;
  tool_sample_count?: number;
};
export type ApprovalDecision = "approve" | "reject" | "reject_continue" | "stop" | "resolve";
export type ApprovalActionDecision = { action_id: string; decision: "approve" | "reject" };
export type RunApproval = {
  id: string; run_id: string; state: "pending" | "approved" | "rejected" | "expired" | "cancelled" | "resolved";
  decision?: ApprovalDecision | null; decisions?: string[] | null;
  scope?: SessionApprovalScope; allowed_scopes?: SessionApprovalScope[];
  actions: { name: string; arguments_hash: string; action_id?: string | null; preview?: Record<string, string | number> | null; resource_id?: string | null; resource_name?: string | null; destructive_hint?: boolean }[];
  expires_at: string | null; decided_at: string | null;
};
export type SessionRunPage = { items: SessionRun[]; total: number; page: number; page_size: number };

function sessionPath(agentId: number, sessionId?: string): string {
  return `/agents/${agentId}/sessions${sessionId ? `/${encodeURIComponent(sessionId)}` : ""}`;
}

export function listAgentSessions(agentId: number, page: number, archived: boolean, search: string): Promise<AgentSessionPage> {
  const query = new URLSearchParams({ page: String(page), page_size: "20", archived: String(archived) });
  if (search.trim()) query.set("search", search.trim());
  return request(`${sessionPath(agentId)}?${query}`);
}
export const createAgentSession = (agentId: number, title: string): Promise<AgentSession> => request(sessionPath(agentId), { method: "POST", body: JSON.stringify({ title }) });
export const createSessionBranch = (agentId: number, sessionId: string, runId: string, branchId: string, replayArtifactId?: string): Promise<AgentSession> =>
  request(`${sessionPath(agentId, sessionId)}/runs/${encodeURIComponent(runId)}/branches`, { method: "POST", body: JSON.stringify({ branch_id: branchId, replay_artifact_id: replayArtifactId }) });
export const getAgentSession = (agentId: number, sessionId: string): Promise<AgentSession> => request(sessionPath(agentId, sessionId));
export const listSessionModels = (agentId: number, sessionId: string, signal?: AbortSignal): Promise<SessionModelOption[]> =>
  request(`${sessionPath(agentId, sessionId)}/models`, { signal });
export const updateAgentSession = (agentId: number, session: AgentSession, changes: { title?: string; archived?: boolean; model_id?: number }): Promise<AgentSession> => request(sessionPath(agentId, session.id), { method: "PUT", body: JSON.stringify({ ...changes, expected_version: session.version }) });
export const getSessionApprovalPolicy = (agentId: number, sessionId: string, signal?: AbortSignal): Promise<SessionApprovalPolicy> => request(`${sessionPath(agentId, sessionId)}/approval-policy`, { signal });
export const revokeSessionApprovalPolicy = (agentId: number, sessionId: string, version: number, toolId?: number): Promise<SessionApprovalPolicy> => request(`${sessionPath(agentId, sessionId)}/approval-policy?expected_version=${version}${toolId ? `&tool_id=${toolId}` : ""}`, { method: "DELETE" });
export const deleteAgentSession = (agentId: number, sessionId: string): Promise<void> => request(sessionPath(agentId, sessionId), { method: "DELETE" });
export const getSessionMetrics = (agentId: number, sessionId: string, signal?: AbortSignal): Promise<SessionMetrics> =>
  request(`${sessionPath(agentId, sessionId)}/metrics`, { signal });
export const listSessionRuns = (agentId: number, sessionId: string, page = 1, signal?: AbortSignal): Promise<SessionRunPage> =>
  request(`${sessionPath(agentId, sessionId)}/runs?page=${page}&page_size=20`, { signal });
export type AgUiThread = {
  inheritedMessageCount?: number;
  threadId: string; version: number; messages: Message[]; approvalPolicy?: SessionApprovalPolicy;
  messageDetails: Record<string, Omit<SessionMessage, "content" | "role">>;
};
export type AgUiStream = { runId: string; after: number; response: Response };
export const getAgUiThread = (agentId: number, sessionId: string, signal?: AbortSignal): Promise<AgUiThread> =>
  request(`/agents/${agentId}/ag-ui/threads/${encodeURIComponent(sessionId)}`, { signal });

export type RunCapabilitySelection = { skill_ids?: number[]; mcp_connection_ids?: number[] };
type AgUiRunInput = RunAgentInput & { forwardedProps?: RunCapabilitySelection & Record<string, unknown> };
type AgUiCapabilities = { custom?: { yPoint?: { capabilitySelection?: boolean; boundMcpConnectionIds?: number[] | null } } };

export async function getAgUiCapabilities(agentId: number, signal?: AbortSignal): Promise<AgUiCapabilities> {
  const response = await authorizedFetch(`/agents/${agentId}/ag-ui/capabilities`, { signal });
  if (!response.ok) return readResponse<never>(response);
  return response.json();
}

/** Submit exactly one protocol attempt. Network retries reuse the original input and IDs. */
export const openAgUiRun = (agentId: number, input: AgUiRunInput) => openAgUiStream(`/agents/${agentId}/ag-ui`, input);
export type WorkspaceMode = "auto" | "collaborate" | "manual";
export type WorkspaceDispatchInput = RunCapabilitySelection & {
  mode: WorkspaceMode;
  request_id: string;
  expected_version: number;
  message: string;
  artifact_ids: string[];
  context_artifact_ids: string[];
  agent_id?: number;
  member_ids?: number[];
  consult_all?: boolean;
  resume_turn?: number;
};
export type WorkspaceDispatchResult = { question?: string; turn?: number; focus_turn?: number; notice?: string };

export async function openWorkspaceStream(path: string, cursor: string | undefined, signal: AbortSignal) {
  const headers = new Headers({ Accept: "text/event-stream" });
  if (cursor) headers.set("Last-Event-ID", cursor);
  const response = await authorizedFetch(path, { headers, signal });
  if (!response.ok) await readResponse<never>(response);
  if (!response.body || !response.headers.get("Content-Type")?.includes("text/event-stream")) {
    await response.body?.cancel();
    throw new ApiError("服务端未返回工作区事件流", response.status);
  }
  return response.body;
}

async function openAgUiStream(path: string, input: RunAgentInput): Promise<AgUiStream> {
  const response = await authorizedFetch(path, {
    method: "POST", headers: { Accept: "text/event-stream" }, body: JSON.stringify(input),
  });
  if (!response.ok) await readResponse<never>(response);
  const runId = response.headers.get("X-Y-Point-Run-ID");
  const afterHeader = response.headers.get("X-Y-Point-After");
  const after = Number(afterHeader);
  if (!response.headers.get("Content-Type")?.includes("text/event-stream") || !response.body
    || !runId || afterHeader === null || !Number.isSafeInteger(after) || after < 0) {
    await response.body?.cancel();
    throw new ApiError("AG-UI 响应缺少有效的运行身份或事件流", response.status);
  }
  return { runId, after, response };
}

export const getRunCalls = (runId: string, signal?: AbortSignal): Promise<RunCall[]> => request(`/runs/${encodeURIComponent(runId)}/calls`, { signal });
export const getRunMessages = (runId: string, signal?: AbortSignal): Promise<RunMessage[]> => request(`/runs/${encodeURIComponent(runId)}/messages`, { signal });
export const getRun = (runId: string, signal?: AbortSignal): Promise<SessionRun> => request(`/runs/${encodeURIComponent(runId)}`, { signal });
export const getWorkerStatus = (signal?: AbortSignal): Promise<WorkerStatus> => request("/runs/workers/status", { signal });
export const getRunApproval = (runId: string, signal?: AbortSignal): Promise<RunApproval> => request(`/runs/${encodeURIComponent(runId)}/approval`, { signal });
export const requestRunPause = (runId: string): Promise<SessionRun> =>
  request(`/runs/${encodeURIComponent(runId)}/pause`, { method: "POST" });
export const resumeRunPause = (runId: string, version: string, instruction: string, skipTools: boolean): Promise<SessionRun> =>
  request(`/runs/${encodeURIComponent(runId)}/pause/resume`, { method: "POST", body: JSON.stringify({ version, instruction, skip_tools: skipTools }) });
export const cancelRun = (runId: string): Promise<SessionRun> => request(`/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" });
export const issueRunStreamTicket = (runId: string): Promise<{ expires_in: number }> => request(`/runs/${encodeURIComponent(runId)}/stream-ticket`, { method: "POST" });
export type AgUiSnapshot = { resources_complete?: boolean; run: SessionRun; events: AgUiFrame[]; next_after: number; latest_sequence: number; through: number; has_more: boolean };
export const getAgUiSnapshot = (runId: string, after: number, through?: number, signal?: AbortSignal): Promise<AgUiSnapshot> =>
  request(`/runs/${encodeURIComponent(runId)}/ag-ui/snapshot?after=${after}${through === undefined ? "" : `&through=${through}`}`, { signal });
export const runStreamUrl = (runId: string, after: number): string => `${API_ROOT}/runs/${encodeURIComponent(runId)}/stream?after=${after}`;

export function createAgent(draft: AgentDraft & { default_model_id: number }): Promise<Agent> {
  return request<Agent>("/agents", { method: "POST", body: JSON.stringify(draft) });
}

export function updateAgent(id: number, version: number, draft: Partial<AgentDraft> & { attach_skill_id?: number }): Promise<Agent> {
  return request<Agent>(`/agents/${id}`, {
    method: "PUT",
    body: JSON.stringify({ ...draft, expected_version: version }),
  });
}


export type UploadedArtifact = { id: string; filename: string; media_type: string; byte_size: number };
export async function uploadChatFile(file: File): Promise<UploadedArtifact> {
  const form = new FormData(); form.append("files", file);
  const items = await request<UploadedArtifact[]>("/artifacts/uploads", { method: "POST", body: form });
  return items[0];
}
export const checkSessionAttachments = (agentId: number, sessionId: string, draft: { artifact_ids: string[]; context_artifact_ids: string[] }): Promise<{ valid: boolean; context_bytes: number }> =>
  request(`${sessionPath(agentId, sessionId)}/attachments/check`, {
    method: "POST",
    body: JSON.stringify({ artifact_ids: draft.artifact_ids, context_artifact_ids: draft.context_artifact_ids }),
  });
export type SkillFile = { path: string; artifact_id?: string; bytes: number; sha256: string; media_type?: string; is_text?: boolean; kind?: string; package_file?: boolean };
export type SkillDraft = { revision: number; base_version: number; content_hash: string; files: SkillFile[]; settings: { category: string | null; visibility: "private" | "public"; enabled: boolean } };
export type SkillWorkspaceData = { skill: Skill; draft: SkillDraft | null; readonly: boolean; versions: { version: number; content_hash: string; create_time: string; manifest: SkillFile[] }[] };
export type SkillValidation = { revision: number; valid: boolean; errors: string[]; warnings: string[]; content_hash: string; config: { templates?: Record<string, string>; scripts?: Record<string, { description?: string; input_schema?: Record<string, unknown>; requirements?: string[]; requires_approval?: boolean }>; required_tools?: string[] }; scripts?: { path: string; verified: boolean; environment: { state: string; message?: string | null } | null }[] };
export type SkillSaveResult = Skill & { readiness: SkillValidation };
export const createSkillPackage = (name: string, description: string, instructions: string): Promise<SkillSaveResult> => request("/skills/packages", { method: "POST", body: JSON.stringify({ name, description, instructions, publish_when_ready: true }) });
export const getSkillWorkspace = (id: number): Promise<SkillWorkspaceData> => request(`/skills/${id}/workspace`);
export const startSkillDraft = (id: number, fromVersion?: number, expectedRevision?: number): Promise<SkillDraft> => request(`/skills/${id}/draft`, { method: "POST", body: JSON.stringify({ from_version: fromVersion, expected_revision: expectedRevision }) });
export const saveSkillDraft = (id: number, body: { expected_revision: number; files?: Record<string, string>; renames?: Record<string, string>; delete_paths?: string[]; category?: string | null; visibility?: "private" | "public"; enabled?: boolean }): Promise<SkillDraft> => request(`/skills/${id}/draft`, { method: "PUT", body: JSON.stringify(body) });
export const validateSkillDraft = (id: number, revision: number): Promise<SkillValidation> => request(`/skills/${id}/draft/validate`, { method: "POST", body: JSON.stringify({ expected_revision: revision }) });
export const publishSkillDraft = (id: number, revision: number): Promise<SkillSaveResult> => request(`/skills/${id}/draft/publish`, { method: "POST", body: JSON.stringify({ expected_revision: revision, return_readiness: true }) });
export function importSkillPackage(file: File): Promise<SkillSaveResult>;
export function importSkillPackage(file: File, id: number, revision: number): Promise<SkillDraft>;
export async function importSkillPackage(file: File, id?: number, revision?: number): Promise<SkillSaveResult | SkillDraft> {
  const form = new FormData(); form.append("file", file);
  if (revision !== undefined) form.append("expected_revision", String(revision));
  if (id === undefined) form.append("publish_when_ready", "true");
  return readResponse(await fileRequest(id ? `/skills/${id}/draft/import` : "/skills/packages/import", { method: "POST", body: form }));
}
export async function uploadSkillFiles(id: number, revision: number, files: { path: string; file: File }[]): Promise<SkillDraft> {
  const form = new FormData(); form.append("expected_revision", String(revision)); form.append("paths", JSON.stringify(files.map((item) => item.path)));
  files.forEach((item) => form.append("files", item.file));
  return readResponse(await fileRequest(`/skills/${id}/draft/files`, { method: "POST", body: form }));
}
export async function readSkillFile(id: number, path: string, version?: number): Promise<Blob> {
  const params = new URLSearchParams({ path }); if (version !== undefined) params.set("version", String(version));
  return (await fileRequest(`/skills/${id}/files?${params}`)).blob();
}
export async function downloadSkillFile(id: number, path: string, version?: number): Promise<void> {
  const params = new URLSearchParams({ path, download: "true" }); if (version !== undefined) params.set("version", String(version));
  await saveFileResponse(await fileRequest(`/skills/${id}/files?${params}`), path.split("/").pop() || "resource");
}
export async function exportSkillVersion(id: number, version: number): Promise<void> {
  await saveFileResponse(await fileRequest(`/skills/${id}/versions/${version}/export`), `skill-${id}-v${version}.zip`);
}
export async function testSkillScript(id: number, revision: number, path: string, args: Record<string, unknown>, prepare = false): Promise<{
  path: string; verified: boolean; result?: string; environment?: { state: string; message?: string | null };
}> {
  const endpoint = `/skills/${id}/draft/scripts`;
  const init = { method: "POST", body: JSON.stringify({ expected_revision: revision, path, arguments: args }) };
  if (prepare) return request(`${endpoint}/prepare`, init);
  const result = await waitForScriptTest(await request<ScriptTestReceipt>(`${endpoint}/test`, init));
  return { ...result, path };
}

export const previewSkillFile = (id: number, path: string, version?: number): Promise<ArtifactPreview> => request(`/skills/${id}/files/preview?${new URLSearchParams({ path, ...(version === undefined ? {} : { version: String(version) }) })}`);


export type McpSyncRow = {
  tool_id: number | null; remote_name: string; display_name: string; current_version: number | null;
  state: "added" | "changed" | "removed" | "unchanged"; changes: string[]; schema: unknown; previous_schema: unknown;
  annotations: Record<string, unknown>; previous_annotations: Record<string, unknown>;
  description: string | null; previous_description: string | null;
  requires_read_confirmation: boolean; requires_idempotency_verification: boolean; approval_mode: string;
};
export type McpSyncPreview = { connection_id: number; connection_version: number; preview_hash: string; items: McpSyncRow[] };
export type McpSyncSelection = { remote_name: string; tool_id: number | null; expected_version: number | null; action: "publish" | "disable";
  read_only_reason?: string; effect?: "write"; recovery_policy?: "manual" };
export type McpSyncRequest = { request_id: string; expected_version: number; preview_hash: string; selections: McpSyncSelection[] };
export type McpBatchResult = { request_id: string; agent_version?: number; items: { tool_id: number | null; remote_name?: string; version?: number; status: string; message?: string }[] };
export type AgentToolUpgradeRow = { tool_id: number; display_name: string; model_name: string | null; current_version: number; target_version: number;
  changed: boolean; changes: string[]; previous_schema: unknown; schema: unknown; callability: ToolCallability; requires_read_confirmation: boolean };
export type AgentToolUpgradePreview = { agent_id: number; agent_version: number; preview_hash: string; items: AgentToolUpgradeRow[] };
export type AgentToolUpgradeRequest = { request_id: string; expected_version: number; preview_hash: string;
  selections: { tool_id: number; expected_version: number; target_version: number }[] };
export const previewMcpSync = (id: number): Promise<McpSyncPreview> => request(`/mcp-connections/${id}/sync-preview`, { method: "POST" });
export const applyMcpSync = (id: number, body: McpSyncRequest): Promise<McpBatchResult> => request(`/mcp-connections/${id}/sync`, { method: "POST", body: JSON.stringify(body) });
export const previewAgentToolUpgrades = (id: number): Promise<AgentToolUpgradePreview> => request(`/agents/${id}/tool-upgrades`);
export const applyAgentToolUpgrades = (id: number, body: AgentToolUpgradeRequest): Promise<McpBatchResult> => request(`/agents/${id}/tool-upgrades`, { method: "POST", body: JSON.stringify(body) });

export type AgentMcpConnection = { connection_id: number; tools: { tool_id: number; tool_version: number }[] };
export type McpConnectionSummary = { version?: number; share_version?: number | null; callability_checked_at?: string; id: number; name: string; owner_id: number; enabled: boolean; can_edit: boolean; allow_credentials: boolean; requires_oauth?: boolean;
  tools: { tool_id: number; display_name: string; model_name: string; tool_version: number; mcp_connection_version?: number | null; callability_checked_at?: string; callability: ToolCallability }[] };
export type McpConnectionShare = { user_id: number; username: string; version: number; tool_ids: number[]; allow_credentials: boolean };
export const listMcpConnectionCatalog = (): Promise<McpConnectionSummary[]> => request("/mcp-connections/catalog");
export const listMcpConnectionShares = (id: number): Promise<McpConnectionShare[]> => request(`/mcp-connections/${id}/shares`);
export const saveMcpConnectionShare = (id: number, userId: number, body: { expected_version: number; tool_ids: number[]; allow_credentials: boolean }): Promise<McpConnectionShare> =>
  request(`/mcp-connections/${id}/shares/${userId}`, { method: "PUT", body: JSON.stringify(body) });
export const revokeMcpConnectionShare = (id: number, share: McpConnectionShare): Promise<void> =>
  request(`/mcp-connections/${id}/shares/${share.user_id}?expected_version=${share.version}`, { method: "DELETE" });

export type ContextBudget = {
  tool_loading?: { mode: "dynamic"; available_mcp_tools: number; loaded_mcp_tools: number };
  estimator: string; scope?: "complete_request" | "current_input_lower_bound" | "submission_preflight"; estimated_input_tokens: number; serialized_input_bytes: number;
  context_window: number | null; output_reserve_tokens: number | null; input_limit_tokens: number | null;
  fits: boolean | null; components: Record<string, { bytes: number; tokens: number }>; notice: string; suggestions: string[];
};
export type ToolResultSource = {
  tool_kind?: "mcp" | "script";
  tool_id?: number;
  tool_name: string;
  call_id: string;
  scope: string;
  received_complete: boolean;
  remote_dataset_complete: boolean | null;
  redacted: boolean;
};
export type ToolResultPage = { artifact_id: string; sha256: string; offset: number; end_offset: number; next_offset: number | null;
  total_characters: number; saved_bytes: number; text_fragment: string; fragment_format: string; complete: boolean; notice: string; source: ToolResultSource };
export const getToolResultPage = (id: string, sha256: string, offset = 0, signal?: AbortSignal): Promise<ToolResultPage> =>
  request(`/artifacts/${encodeURIComponent(id)}/result-page?${new URLSearchParams({ expected_sha256: sha256, offset: String(offset) })}`, { signal });
export const listRunArtifacts = (id: string): Promise<(MessageArtifact & { id: string; sha256: string })[]> => request(`/artifacts?run_id=${encodeURIComponent(id)}`);
