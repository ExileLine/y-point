import { request } from "./api";

export type MemoryDraft = {
  title: string;
  memory_text: string;
  aliases?: string[];
  scope: "account" | "agent";
  agent_id?: number | null;
};
export type MemoryVersion = MemoryDraft & { version: number; updated_at: string };
export type MemoryConflictDecision = "accept" | "dismiss";
type MemoryConflict = { id: string; memory_text: string; expires_at: string };
export type PersonalMemory = MemoryVersion & {
  id: string;
  source: "manual" | "extracted";
  source_run_id?: string | null;
  expires_at?: string | null;
  state: "active" | "scope_unavailable";
  agent_name: string | null;
  pending_conflict?: MemoryConflict | null;
};
export type MemorySettings = {
  allow_extraction: boolean;
  extraction_agent_ids: number[] | null;
  allow_use: boolean;
  revision: number;
  generation: number;
  cleared_at: string | null;
};
type Page<T> = { items: T[]; total: number };
type Preferences = Pick<MemorySettings, "allow_extraction" | "allow_use"> & { extraction_agent_ids?: number[] | null };
export type MemoryRetrieval = {
  sequence: number;
  call_id: string;
  status: "hit" | "no_match" | "unavailable" | "not_used";
  mode?: "search" | "automatic";
  references: (Pick<PersonalMemory, "id" | "title" | "version" | "source" | "scope">)[];
};

const root = "/memories";
const route = (id: string) => `${root}/${encodeURIComponent(id)}`;

export const listMemories = (page: number, signal?: AbortSignal) =>
  request<Page<PersonalMemory>>(`${root}?page=${page}`, { signal });
export const readMemory = (id: string, signal?: AbortSignal) =>
  request<PersonalMemory>(route(id), { signal });
export const listMemoryVersions = (id: string, page: number, signal?: AbortSignal) =>
  request<Page<MemoryVersion>>(`${route(id)}/versions?page=${page}`, { signal });
export const readMemorySettings = (signal?: AbortSignal) =>
  request<MemorySettings>(`${root}/settings`, { signal });
export const saveMemorySettings = (settings: Preferences, revision: number) =>
  request<MemorySettings>(`${root}/settings`, {
    method: "PUT",
    body: JSON.stringify({
      allow_extraction: settings.allow_extraction,
      allow_use: settings.allow_use,
      extraction_agent_ids: settings.extraction_agent_ids,
      expected_revision: revision,
    }),
  });
export const createMemory = (draft: MemoryDraft) =>
  request<PersonalMemory>(root, { method: "POST", body: JSON.stringify(draft) });
export const correctMemory = (id: string, version: number, draft: MemoryDraft) =>
  request<PersonalMemory>(route(id), {
    method: "PUT",
    body: JSON.stringify({ ...draft, expected_version: version }),
  });
export const reviewMemoryConflict = (id: string, version: number, conflictId: string, decision: MemoryConflictDecision) =>
  request<PersonalMemory>(`${route(id)}/conflict`, {
    method: "PUT",
    body: JSON.stringify({ expected_version: version, conflict_id: conflictId, decision }),
  });
export const deleteMemory = (id: string, version: number) =>
  request<MemorySettings>(`${route(id)}?expected_version=${version}`, { method: "DELETE" });
export const clearMemories = (revision: number) =>
  request<MemorySettings>(`${root}?expected_revision=${revision}`, { method: "DELETE" });

export const listRunMemoryRetrievals = (runId: string, after: number, signal?: AbortSignal) =>
  request<MemoryRetrieval[]>(`/runs/${encodeURIComponent(runId)}/memory-retrievals?after=${after}`, { signal, cache: "no-store" });
