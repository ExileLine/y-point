import { request } from "../api";

export type Step = { agent_id: number; task: string };
export type Draft = { name: string; steps: Step[] };
export type WorkflowSummary = {
  id: number; name: string; version: number; published_version: number | null; step_count: number; updated_at: string;
};
export type WorkflowDetail = WorkflowSummary & { steps: Step[]; published: (Draft & { version: number }) | null };
export type WorkflowPage = { items: WorkflowSummary[]; next_before: number | null };
export type WorkflowAgent = { id: number; name: string };

export const listWorkflows = (before?: number) => request<WorkflowPage>("/workflows" + (before ? "?before=" + before : ""));
export const getWorkflow = (id: number) => request<WorkflowDetail>("/workflows/" + id);
export const listWorkflowAgents = () => request<WorkflowAgent[]>("/workspace/agents");

export function saveWorkflow(draft: Draft, current: WorkflowDetail | null) {
  return request<WorkflowDetail>(current ? "/workflows/" + current.id : "/workflows", {
    method: current ? "PUT" : "POST",
    body: JSON.stringify(current ? { ...draft, expected_version: current.version } : draft),
  });
}

export function publishWorkflow(id: number, version: number) {
  return request<WorkflowDetail>("/workflows/" + id + "/publish", {
    method: "POST", body: JSON.stringify({ expected_version: version }),
  });
}

export function executeWorkflow(id: number, version: number, input: string, requestId: string) {
  return request<{ thread_id: string; turn: number; published_version: number }>("/workflows/" + id + "/execute", {
    method: "POST", body: JSON.stringify({ published_version: version, input, request_id: requestId }),
  });
}
