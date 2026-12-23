import { createParser } from "eventsource-parser";

import {
  handleUnauthorized,
  type ArtifactMeta,
  type InterruptItem,
  type KbCitationItem,
  type PlanTaskItem,
  type UploadedAttachment,
} from "./api";

export interface LiveToolCall {
  toolCallId: string;
  toolCallName: string;
  argsText: string;
  resultText?: string;
  state: "running" | "completed";
}

export interface LiveSubagentView {
  subagentRunId: string;
  parentRunId: string;
  agentUid: string;
  agentName: string;
  depth: number;
  task: string;
  state: "running" | "completed" | "failed";
  reasoningText: string;
  contentText: string;
  toolCalls: LiveToolCall[];
  summary?: string;
  error?: string;
}

export interface LiveContextSupplement {
  messageId: string;
  content: string;
  attachments: UploadedAttachment[];
  mode: string;
  status: "queued" | "injected" | "cancelled";
  enqueueId?: string | null;
}

export interface LiveRunState {
  runUid: string | null;
  lastEventId: number;
  status: "idle" | "streaming" | "waiting_resume" | "completed" | "error";
  currentStep: string | null;
  isReasoningStreaming: boolean;
  reasoningText: string;
  contentText: string;
  toolCalls: LiveToolCall[];
  subagents: LiveSubagentView[];
  supplements: LiveContextSupplement[];
  plans: Record<string, { run_uid: string; agent_name: string; tasks: PlanTaskItem[] }>;
  artifacts: ArtifactMeta[];
  interrupts: InterruptItem[];
  citations: KbCitationItem[];
  errorMessage: string | null;
}

export function createInitialLiveRunState(): LiveRunState {
  return {
    runUid: null,
    lastEventId: 0,
    status: "idle",
    currentStep: null,
    isReasoningStreaming: false,
    reasoningText: "",
    contentText: "",
    toolCalls: [],
    subagents: [],
    supplements: [],
    plans: {},
    artifacts: [],
    interrupts: [],
    citations: [],
    errorMessage: null,
  };
}

function applyJsonPatch(
  state: LiveRunState,
  deltas: Array<{ op: string; path: string; value?: unknown }>,
): LiveRunState {
  const next = {
    ...state,
    plans: { ...state.plans },
    artifacts: [...state.artifacts],
    interrupts: [...state.interrupts],
    citations: [...state.citations],
  };

  for (const patch of deltas) {
    if (patch.path.startsWith("/plans/")) {
      const key = patch.path.slice("/plans/".length);
      if (patch.value && typeof patch.value === "object") {
        next.plans[key] = patch.value as { run_uid: string; agent_name: string; tasks: PlanTaskItem[] };
      }
    } else if (patch.path === "/artifacts" && Array.isArray(patch.value)) {
      next.artifacts = patch.value as ArtifactMeta[];
    } else if (patch.path === "/interrupts" && Array.isArray(patch.value)) {
      next.interrupts = patch.value as InterruptItem[];
    } else if (patch.path === "/citations" && Array.isArray(patch.value)) {
      next.citations = patch.value as KbCitationItem[];
    }
  }
  return next;
}

/** 将单条 AG-UI 事件归约到前端实时视图状态。 */
export function reduceAgUiEvent(prev: LiveRunState, event: Record<string, unknown>, eventId?: number): LiveRunState {
  const type = String(event.type || "");
  const subagentRunId = typeof event.subagentRunId === "string" ? event.subagentRunId : null;
  const next: LiveRunState = {
    ...prev,
    lastEventId: eventId && eventId > prev.lastEventId ? eventId : prev.lastEventId,
    toolCalls: prev.toolCalls.map((t) => ({ ...t })),
    subagents: prev.subagents.map((s) => ({
      ...s,
      toolCalls: s.toolCalls.map((t) => ({ ...t })),
    })),
    supplements: prev.supplements.map((s) => ({ ...s })),
  };

  if (type === "RUN_STARTED") {
    next.runUid = typeof event.runId === "string" ? event.runId : next.runUid;
    next.status = "streaming";
    next.errorMessage = null;
    return next;
  }

  if (type === "STEP_STARTED") {
    if (!subagentRunId && typeof event.stepName === "string") {
      next.currentStep = event.stepName;
    }
    return next;
  }

  if (type === "STEP_FINISHED") {
    if (!subagentRunId && (!event.stepName || next.currentStep === event.stepName)) {
      next.currentStep = null;
    }
    return next;
  }

  if (type === "STATE_SNAPSHOT" && event.snapshot && typeof event.snapshot === "object") {
    const snap = event.snapshot as Record<string, unknown>;
    if (snap.plans && typeof snap.plans === "object") {
      next.plans = snap.plans as LiveRunState["plans"];
    }
    if (Array.isArray(snap.artifacts)) {
      next.artifacts = snap.artifacts as ArtifactMeta[];
    }
    if (Array.isArray(snap.interrupts)) {
      next.interrupts = snap.interrupts as InterruptItem[];
    }
    if (Array.isArray(snap.citations)) {
      next.citations = snap.citations as KbCitationItem[];
    }
    return next;
  }

  if (type === "STATE_DELTA" && Array.isArray(event.delta)) {
    return applyJsonPatch(next, event.delta as Array<{ op: string; path: string; value?: unknown }>);
  }

  if (type === "SUBAGENT_STARTED" && subagentRunId) {
    const existing = next.subagents.find((s) => s.subagentRunId === subagentRunId);
    if (!existing) {
      next.subagents.push({
        subagentRunId,
        parentRunId: String(event.parentRunId || ""),
        agentUid: String(event.agentUid || ""),
        agentName: String(event.agentName || "子 Agent"),
        depth: Number(event.depth || 1),
        task: String(event.task || ""),
        state: "running",
        reasoningText: "",
        contentText: "",
        toolCalls: [],
      });
    }
    return next;
  }

  if (type === "SUBAGENT_FINISHED" && subagentRunId) {
    const target = next.subagents.find((s) => s.subagentRunId === subagentRunId);
    if (target) {
      target.state = "completed";
      target.summary = typeof event.summary === "string" ? event.summary : target.summary;
    }
    return next;
  }

  if (type === "SUBAGENT_ERROR" && subagentRunId) {
    const target = next.subagents.find((s) => s.subagentRunId === subagentRunId);
    if (target) {
      target.state = "failed";
      target.error = typeof event.message === "string" ? event.message : "子 Agent 执行失败";
    }
    return next;
  }

  if (type === "REASONING_START" || type === "REASONING_MESSAGE_START") {
    if (!subagentRunId) {
      next.isReasoningStreaming = true;
      next.currentStep = null;
    }
    return next;
  }

  if (type === "REASONING_MESSAGE_END" || type === "REASONING_END") {
    if (!subagentRunId) {
      next.isReasoningStreaming = false;
    }
    return next;
  }

  if (type === "REASONING_MESSAGE_CONTENT") {
    const delta = String(event.delta || "");
    if (subagentRunId) {
      const target = next.subagents.find((s) => s.subagentRunId === subagentRunId);
      if (target) {
        target.reasoningText += delta;
      }
    } else {
      if (next.status === "streaming") {
        next.isReasoningStreaming = true;
      }
      next.reasoningText += delta;
    }
    return next;
  }

  if (type === "TEXT_MESSAGE_START") {
    if (!subagentRunId) {
      next.isReasoningStreaming = false;
      next.currentStep = null;
    }
    return next;
  }

  if (type === "TEXT_MESSAGE_CONTENT") {
    const delta = String(event.delta || "");
    if (subagentRunId) {
      const target = next.subagents.find((s) => s.subagentRunId === subagentRunId);
      if (target) {
        target.contentText += delta;
      }
    } else {
      next.contentText += delta;
    }
    return next;
  }

  if (type === "TOOL_CALL_START") {
    const tcId = String(event.toolCallId || "");
    const tc: LiveToolCall = {
      toolCallId: tcId,
      toolCallName: String(event.toolCallName || "tool"),
      argsText: "",
      state: "running",
    };
    if (subagentRunId) {
      const target = next.subagents.find((s) => s.subagentRunId === subagentRunId);
      if (target && !target.toolCalls.some((item) => item.toolCallId === tcId)) {
        target.toolCalls.push(tc);
      }
    } else if (!next.toolCalls.some((item) => item.toolCallId === tcId)) {
      next.toolCalls.push(tc);
      next.currentStep = null;
    }
    return next;
  }

  if (type === "TOOL_CALL_ARGS") {
    const tcId = String(event.toolCallId || "");
    const delta = String(event.delta || "");
    const list = subagentRunId
      ? next.subagents.find((s) => s.subagentRunId === subagentRunId)?.toolCalls || []
      : next.toolCalls;
    const target = list.find((t) => t.toolCallId === tcId);
    if (target) {
      target.argsText += delta;
    }
    return next;
  }

  if (type === "TOOL_CALL_RESULT") {
    const tcId = String(event.toolCallId || "");
    const content = String(event.content || "");
    const list = subagentRunId
      ? next.subagents.find((s) => s.subagentRunId === subagentRunId)?.toolCalls || []
      : next.toolCalls;
    const target = list.find((t) => t.toolCallId === tcId);
    if (target) {
      target.resultText = content;
      target.state = "completed";
    }
    return next;
  }

  if (type === "CUSTOM") {
    const name = String(event.name || "");
    const value = (event.value && typeof event.value === "object" ? event.value : {}) as Record<string, unknown>;
    const msgId = typeof value.messageId === "string" ? value.messageId : "";
    const enqueueId = typeof value.enqueueId === "string" ? value.enqueueId : null;

    if (name === "CONTEXT_SUPPLEMENT_QUEUED" && msgId) {
      const existing = next.supplements.find((s) => s.messageId === msgId);
      const rawAtts = Array.isArray(value.attachments) ? (value.attachments as UploadedAttachment[]) : [];
      if (existing) {
        if (existing.status !== "injected") {
          existing.status = "queued";
        }
        if (enqueueId) existing.enqueueId = enqueueId;
        if (!existing.content && typeof value.content === "string") existing.content = value.content;
        if (existing.attachments.length === 0 && rawAtts.length > 0) existing.attachments = rawAtts;
      } else {
        next.supplements.push({
          messageId: msgId,
          content: typeof value.content === "string" ? value.content : "",
          attachments: rawAtts,
          mode: typeof value.mode === "string" ? value.mode : "steer",
          status: "queued",
          enqueueId,
        });
      }
      return next;
    }

    if (name === "CONTEXT_SUPPLEMENT_INJECTED" && (msgId || enqueueId)) {
      const existing = next.supplements.find(
        (s) => (msgId && s.messageId === msgId) || (enqueueId && s.enqueueId === enqueueId),
      );
      if (existing) {
        existing.status = "injected";
        if (enqueueId) existing.enqueueId = enqueueId;
      } else if (msgId) {
        next.supplements.push({
          messageId: msgId,
          content: "",
          attachments: [],
          mode: "steer",
          status: "injected",
          enqueueId,
        });
      }
      return next;
    }

    if (name === "CONTEXT_SUPPLEMENT_CANCELLED" && (msgId || enqueueId)) {
      const existing = next.supplements.find(
        (s) => (msgId && s.messageId === msgId) || (enqueueId && s.enqueueId === enqueueId),
      );
      if (existing) {
        existing.status = "cancelled";
      }
      return next;
    }

    return next;
  }

  if (type === "RUN_FINISHED") {
    const result = event.result as Record<string, unknown> | undefined;
    next.status = result?.outcome === "waiting_resume" ? "waiting_resume" : "completed";
    next.isReasoningStreaming = false;
    next.currentStep = null;
    return next;
  }

  if (type === "RUN_ERROR") {
    next.status = "error";
    next.isReasoningStreaming = false;
    next.currentStep = null;
    next.errorMessage = String(event.message || "运行失败");
    return next;
  }

  return next;
}

async function consumeSseResponse(
  response: Response,
  onEvent: (event: Record<string, unknown>, eventId?: number) => void,
): Promise<void> {
  if (!response.body) {
    return;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  const parser = createParser({
    onEvent(ev) {
      if (!ev.data) {
        return;
      }
      try {
        const parsed = JSON.parse(ev.data) as Record<string, unknown>;
        const idNum = ev.id && /^\d+$/.test(ev.id) ? Number(ev.id) : undefined;
        onEvent(parsed, idNum);
      } catch {
        // 忽略非 JSON 心跳数据
      }
    },
  });

  while (true) {
    const { done, value } = await reader.read();
    if (done) {
      const tail = decoder.decode();
      if (tail) {
        parser.feed(tail);
      }
      break;
    }
    parser.feed(decoder.decode(value, { stream: true }));
  }
}

function parseHttpErrorMessage(raw: string, fallback: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return fallback;
  try {
    const parsed = JSON.parse(trimmed) as Record<string, unknown>;
    if (typeof parsed.message === "string" && parsed.message.trim()) return parsed.message.trim();
    if (typeof parsed.detail === "string" && parsed.detail.trim()) return parsed.detail.trim();
  } catch {
    // 非 JSON 文本直接返回
  }
  return trimmed;
}

/** 统一经 AG-UI 标准端点（或业务轻应用端点）提交或恢复运行，并返回流消费 Promise。 */
export async function streamAgUiRun(params: {
  payload: Record<string, unknown>;
  endpoint?: string;
  signal?: AbortSignal;
  onSessionUid?: (sessionUid: string) => void;
  onRunUid?: (runUid: string) => void;
  onEvent: (event: Record<string, unknown>, eventId?: number) => void;
}): Promise<void> {
  const headers = new Headers({
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  });
  const resp = await fetch(params.endpoint || "/api/v1/ag-ui/runs", {
    method: "POST",
    headers,
    body: JSON.stringify(params.payload),
    signal: params.signal,
    credentials: "same-origin",
  });
  if (resp.status === 401) {
    handleUnauthorized();
  }
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(parseHttpErrorMessage(errText, `AG-UI 提交失败（HTTP ${resp.status}）`));
  }
  const sessionUid = resp.headers.get("X-Session-Uid");
  if (sessionUid && params.onSessionUid) {
    params.onSessionUid(sessionUid);
  }
  const runUid = resp.headers.get("X-Run-Uid");
  if (runUid && params.onRunUid) {
    params.onRunUid(runUid);
  }
  await consumeSseResponse(resp, params.onEvent);
}

/** 凭 Last-Event-ID 断线重连并补推历史与实时 AG-UI 事件。 */
export async function reconnectRunEvents(params: {
  runUid: string;
  afterSeq: number;
  signal?: AbortSignal;
  onEvent: (event: Record<string, unknown>, eventId?: number) => void;
}): Promise<void> {
  const headers = new Headers({
    Accept: "text/event-stream",
    "Last-Event-ID": String(params.afterSeq),
  });
  const resp = await fetch(`/api/v1/runs/${params.runUid}/events?after_seq=${params.afterSeq}`, {
    method: "GET",
    headers,
    signal: params.signal,
    credentials: "same-origin",
  });
  if (resp.status === 401) {
    handleUnauthorized();
  }
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(parseHttpErrorMessage(errText, `SSE 恢复失败（HTTP ${resp.status}）`));
  }
  await consumeSseResponse(resp, params.onEvent);
}
