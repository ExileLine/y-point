import { modelAccessFailures } from "./model-failures";
import type { RunAgentInput } from "@ag-ui/core";
import { Fragment, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { App as AntApp, Alert, Button, Drawer, Dropdown, Empty, Grid, Input, Modal, Pagination, Skeleton, Spin, Tabs, Tag, Tooltip, Typography } from "antd";
import { Activity, Archive, ArrowDown, ArrowLeft, Bot, History, MessageSquareText, MoreHorizontal, PanelsTopLeft, Pencil, Plus, RefreshCw, RotateCcw, Search, SendHorizontal, Square, Trash2 } from "lucide-react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import {
  checkSessionAttachments, ApiError, cancelRun, createAgentSession, createSessionBranch, deleteAgentSession, getAgent, getAgentSession, getRun, getSharedAgent,
  requestRunPause, resumeRunPause, listAgentSessions, getAgUiThread, listSessionModels, listSessionRuns, openAgUiRun, request, updateAgentSession,
  type Agent, type AgentSession, type AgentSessionPage, type SessionMessage, type SessionRun,
  type AgUiStream, type RunCapabilitySelection, type SharedAgent, type SessionModelOption,
} from "./api";
import { MessageContent } from "./components/MessageContent";
import WorkspaceReplyExcerpt, { type WorkspaceExcerptSelection } from "./components/WorkspaceReplyExcerpt";
import MessageActions from "./components/MessageActions";
import MessageFiles from "./components/MessageFiles";
import ChatAttachments, { type ChatFile } from "./components/ChatAttachments";
import RunActivity, { HistoricalRunActivity } from "./components/RunActivity";
import { emptyProcess, observeProcess, processAnswer, reduceProcess, type ProcessState, type WorkspaceRunObservation } from "./ag-ui";
import StreamingMessage from "./components/StreamingMessage";
import RunMcpForms from "./components/RunMcpForms";
import RunToolResults from "./components/RunToolResults";
import RunInspector from "./components/RunInspector";
import ConversationInput from "./components/ConversationInput";
import RunCapabilityPicker from "./components/RunCapabilityPicker";
import ModelSelector from "./components/ModelSelector";
import { isNearConversationEnd, scrollToConversationEnd } from "./components/conversation-scroll";
import { useDirectoryParams } from "./hooks/useDirectoryParams";
import { useMediaMatch } from "./hooks/useMediaMatch";
import RunMetrics from "./components/RunMetrics";
import RunDiagnosticStatus from "./components/RunDiagnosticStatus";
import { mergeRunSnapshot, pollVisible, terminalRunStates as terminalStates } from "./run-diagnostics";
import RunPause from "./components/RunPause";
import RunApproval from "./components/RunApproval";
import SessionApprovalOptions from "./components/SessionApprovalOptions";
import SessionMetrics from "./components/SessionMetrics";
import RunKnowledgeEvidence from "./knowledge/RunKnowledgeEvidence";
import { createClientId } from "./browser-compat";
import { agentDirectoryHref, playgroundEntryHref, sessionDirectoryParams, usePageLocation } from "./layout/page-location";
import { useSessionViews } from "./layout/session-view-state";
import { runHref, sessionHistoryHref } from "./runs/run-view";
import "./styles/sessions.css";
import "./styles/chat-activity.css";
import "./styles/playground.css";

const stateLabels: Record<string, string> = {
  queued: "等待回复", running: "运行中", waiting_for_approval: "等待审批", cancel_requested: "取消中",
  completed: "已完成", failed: "运行失败", cancelled: "已取消", timed_out: "已超时",
};

function isSessionAccessError(failure: unknown) {
  return failure instanceof ApiError && [401, 403, 404].includes(failure.status);
}
const failureLabels: Record<string, string> = {
  approval_rejected: "你已拒绝本次工具调用，本轮运行已取消",
  mcp_session_lost: "MCP 会话已丢失或过期，浏览器等业务状态无法恢复。请核实此前操作结果，再发起新任务。",
  human_pause_expired: "人工暂停已过期，请重新发起请求",
  approval_expired: "工具审批已过期，请重新发起请求",
  queue_timeout: "排队已超时，请重新发送",
  lease_expired: "执行租约已过期，本轮运行已结束",
  provider_timeout: "模型供应商响应超时，可稍后重新发送；持续超时请检查供应商超时设置或切换模型",
  model_execution_timeout: "本次模型调用超时，可调整智能体的单次模型超时或切换模型后重试",
  execution_timeout: "运行被执行调用方的时限保护中断，可检查任务记录后重试",
  tool_execution_timeout: "单次工具调用超时，请检查 Tool、MCP、知识检索或脚本的对应超时配置",
  graph_step_limit_exceeded: "本次执行已达到图步数上限，请检查模型是否重复调用工具，或联系管理员调整步数限制",
  model_output_limit_exceeded: "模型已达到本次输出额度，回答或工具参数可能未完成。可提高智能体最大输出 Token 或留空交由供应商决定；已留空时需检查供应商默认额度与模型输出上限，必要时分批审查或切换模型",
  empty_response: "模型未返回可展示的正文，请重新发送或切换模型",
  ...modelAccessFailures,
  model_error: "模型请求失败，请检查模型测试结果及供应商连接；确认原因后再重试",
  workspace_handoff_unavailable: "前序步骤的交付或访问权限已变化，本步骤无法继续",
  script_environment_not_ready: "脚本运行环境未就绪，请检查运行镜像是否已固定、依赖是否已准备完成",
  tool_access_revoked: "本轮绑定的工具不可用，请检查工具授权、启用状态及版本",
  skill_access_revoked: "本轮绑定的 Skill 不可用，请检查 Skill 授权及版本",
  tool_error: "工具执行失败，请展开失败的工具调用查看原因，并检查工具参数、服务状态或配置",
  tool_result_unknown: "外部写入结果尚未确认。请先核实工单、文件或其他外部记录，再决定是否重新执行。",
  summary_error: "上下文摘要失败", checkpoint_mismatch: "会话状态不一致", attachment_unavailable: "附件不可用",
  artifact_required: "需要文件", context_window_exceeded: "超出模型上下文窗口",
};

function RunStateLabel({ state }: { state: string }) {
  if (state === "queued") return <>
    <span className="sessions-queue-label">{stateLabels.queued}</span>
    <span className="sessions-queue-loading" aria-hidden="true">
      <span><span>.</span><span>.</span><span>.</span></span>
    </span>
  </>;
  return <>{stateLabels[state] || state}</>;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}

function displayTime(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function PartialRunNotice({ state, failureCode, hasPartialContent }: { state?: string | null; failureCode?: string | null; hasPartialContent: boolean }) {
  if (!state || !terminalStates.has(state) || state === "completed") return null;
  const label = stateLabels[state] || "本轮未完成";
  return <Alert className="session-partial-notice" type="warning" showIcon
    message={hasPartialContent ? `${label} · 已保留未完成内容` : label}
    description={<>{hasPartialContent && <span>以下为中断前生成的内容，尚未完成。</span>}{failureCode && <details className="partial-failure-details"><summary>查看失败原因</summary><p>{failureLabels[failureCode] || "本轮未完成，请检查后重新发送。"}</p></details>}</>} />;
}

const MessageHistory = memo(function MessageHistory({ items, pendingRunId, inspectedRunId, streamCache, ownedAgent, onBranch, traceOrigin, excerpt }: {
  onBranch?: (runId: string, artifactId?: string) => void;
  ownedAgent?: number;
  inspectedRunId?: string;
  traceOrigin?: { sessionOrigin: unknown; sessionSearch: string };
  excerpt?: WorkspaceExcerptSelection;
  items: SessionMessage[]; pendingRunId: string | null; streamCache: React.MutableRefObject<{ runId: string; text: string } | null>;
}) {
  const answered = new Set(items.filter(item => item.role === "assistant").map(item => item.run_id));
  const replaySources = new Map(items.flatMap(item => {
    const files = item.attachments ?? [];
    const [file] = files;
    return item.role === "user" && files.length === 1 && file.available && file.included_in_context && !file.media_type?.startsWith("image/")
      ? [[item.run_id, file] as const]
      : [];
  }));
  return <div className="sessions-messages">
    {items.map((item) => {
      const branchable = item.role === "assistant" && item.run_state === "completed" && !item.inherited && onBranch;
      const replayFile = replaySources.get(item.run_id);
      return <Fragment key={item.id}><div className={`session-message session-message-${item.role}`} data-message-id={item.id}
      data-trace-run={item.role === "assistant" && !item.inherited ? item.run_id : undefined}>
      <div className="session-message-avatar">{item.role === "assistant" ? <Bot size={18} /> : "我"}</div>
      <div className="session-message-main">
        <div className="session-message-meta"><strong>{item.role === "assistant" ? "Agent" : "我"}</strong>{item.role === "assistant" && item.model_id && <Tooltip title={[item.provider_name, item.model_name || `模型 #${item.model_id}`].filter(Boolean).join(" · ")}><span className="session-message-model">{item.model_name || `模型 #${item.model_id}`}</span></Tooltip>}{item.inherited ? <small>继承自分支起点</small> : <time dateTime={item.create_time}>{displayTime(item.create_time)}</time>}</div>
        {item.role === "assistant" && !item.inherited && item.run_id !== inspectedRunId && <HistoricalRunActivity runId={item.run_id} />}
        <div className="session-message-content">{item.role === "assistant" ? (
          excerpt?.source_id === item.run_id ? <WorkspaceReplyExcerpt text={item.content} selection={excerpt} />
            : streamCache.current?.runId === item.run_id ? <StreamingMessage key={item.run_id} runId={item.run_id} text={item.content} initialText={streamCache.current.text} active={false} />
            : <MessageContent text={item.content} runId={item.run_id} />
        ) : item.content}</div>
        <MessageActions text={item.content}
          onBranch={branchable ? () => branchable(item.run_id) : undefined}
          onReplay={branchable && replayFile ? () => branchable(item.run_id, replayFile.artifact_id) : undefined} />
        {traceOrigin && item.role === "assistant" && !item.inherited && item.run_id && <Link className="session-trace-link" to={runHref(item.run_id)} state={traceOrigin}>查看执行追踪</Link>}
        {item.role === "assistant" && item.run_id && <RunKnowledgeEvidence runId={item.run_id} />}
        <MessageFiles files={item.attachments} />
        <MessageFiles files={item.artifacts} generated />
        {item.role === "assistant" && !item.inherited && <RunMetrics metrics={item.metrics} runId={item.run_id} ownedAgent={ownedAgent} />}
      </div>
    </div>
    {item.role === "user" && (item.partial_content || item.calls?.length || item.reasoning_content || item.metrics?.elapsed_ms !== null && item.metrics?.elapsed_ms !== undefined) && !answered.has(item.run_id) && item.run_id !== pendingRunId ? <div className="session-message session-message-assistant" data-call-run={item.run_id} data-trace-run={item.run_id}>
      <div className="session-message-avatar"><Bot size={18} /></div>
      <div className="session-message-main"><div className="session-message-meta"><strong>Agent</strong></div>
        <PartialRunNotice state={item.run_state} failureCode={item.failure_code} hasPartialContent={Boolean(item.partial_content)} />
        {item.run_id !== inspectedRunId && <HistoricalRunActivity runId={item.run_id} />}
        {item.partial_content && <><div className="session-message-content"><MessageContent text={item.partial_content} runId={item.run_id} /></div><MessageActions text={item.partial_content} copyLabel="复制未完成内容" /></>}
        {traceOrigin && item.run_id && <Link className="session-trace-link" to={runHref(item.run_id)} state={traceOrigin}>查看执行追踪</Link>}
        <RunMetrics metrics={item.metrics} runId={item.run_id} ownedAgent={ownedAgent} />
      </div>
    </div> : null}
    </Fragment>; })}
  </div>;
});

type WorkspaceTask = {
  agentId: number; sessionId: string; workspacePath: string;
  observation?: WorkspaceRunObservation; onState: (runId: string, state: string) => void;
  excerpt?: WorkspaceExcerptSelection;
};

export default function Sessions({ task }: { task?: WorkspaceTask }) {
  const embedded = Boolean(task);
  const { message } = AntApp.useApp();
  const { agentId: agentIdParam, sessionId: routeSessionId } = useParams();
  const sessionId = task?.sessionId ?? routeSessionId;
  const agentId = task?.agentId ?? Number(agentIdParam);
  const sessionViews = useSessionViews();
  const viewKey = !task && sessionId ? `${agentId}/${sessionId}` : undefined;
  const navigate = useNavigate();
  const location = useLocation();
  const { params, page, update: updateDirectory, changePage } = useDirectoryParams();
  const directorySearch = sessionDirectoryParams(location.search).toString();
  const traceOrigin = useMemo(() => ({ sessionOrigin: location.state, sessionSearch: directorySearch }), [directorySearch, location.state]);
  const targetRun = task ? null : params.get("run");
  const anchoredLocation = useRef<string>();
  const screens = Grid.useBreakpoint();
  const isMobile = !screens.md;
  const inlineInspector = useMediaMatch("(min-width: 1180px)");
  const [inspectedSession, setInspectedSession] = useState<string>();
  const inspectorToggle = useRef<HTMLButtonElement>(null);
  const inspectorOpen = !task && Boolean(sessionId && inspectedSession === sessionId);
  const basePath = `/agents/${agentId}/sessions`;
  const [capabilityDraft, setCapabilityDraft] = useState<{ sessionId: string; value: RunCapabilitySelection }>();
  const [agent, setAgent] = useState<Agent | SharedAgent | null>(null);
  const [agentError, setAgentError] = useState("");
  const [agentLoading, setAgentLoading] = useState(true);
  const archived = params.get("archive") === "1";
  const searchInput = (params.get("q") ?? "").slice(0, 128);
  const query = searchInput.trim();
  const [search, setSearch] = useState(query);
  const [revision, setRevision] = useState(0);
  const [directory, setDirectory] = useState<AgentSessionPage>({ items: [], total: 0, page: 1, page_size: 20 });
  const [directoryLoading, setDirectoryLoading] = useState(true);
  const [directoryError, setDirectoryError] = useState("");
  const [selected, setSelected] = useState<AgentSession | null>(null);
  const [selectedLoading, setSelectedLoading] = useState(false);
  const [selectedError, setSelectedError] = useState("");
  const agentName = agent?.id === agentId && !agentError ? agent.name : undefined;
  const sessionTitle = sessionId && selected?.id === sessionId && !selectedError ? selected.title : undefined;
  usePageLocation({
    title: task ? undefined : sessionId ? sessionTitle : agentName,
    parentTitle: !task && sessionId ? agentName : undefined,
  });
  const directoryHref = agentDirectoryHref(location.state);
  const playgroundEntry = playgroundEntryHref(location.state);
  const playgroundHref = playgroundEntry ?? "/playground";
  const returnHref = playgroundEntry ?? directoryHref;
  const openSessionPath = useCallback((path: string, resetDirectory = false) => {
    navigate({ pathname: path, search: resetDirectory ? "" : directorySearch }, { state: location.state });
  }, [directorySearch, location.state, navigate]);
  const [messages, setMessages] = useState<SessionMessage[]>([]);
  const branchRequests = useRef(new Map<string, string>());
  const creatingBranch = useRef(false);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [messagesError, setMessagesError] = useState("");
  const [messageRevision, setMessageRevision] = useState(0);
  const [activeRun, setActiveRun] = useState<SessionRun | null>(null);
  const [lastRun, setLastRun] = useState<SessionRun | null>(null);
  const [runError, setRunError] = useState("");
  const [streamText, setStreamText] = useState<{ runId: string; text: string } | null>(null);
  const [diagnosticError, setDiagnosticError] = useState("");
  const runSnapshot = useRef<SessionRun | null>(null);
  const frameRevision = useRef(0);
  const provisionalState = useRef(false);
  const initialRead = useRef<{ runId: string; started: number } | null>(null);
  const attachRead = useRef<AbortController | null>(null);
  const diagnosticPoll = useRef<ReturnType<typeof pollVisible> | null>(null);
  const [process, setProcess] = useState<{ runId: string; state: ProcessState } | null>(null);
  const streamCache = useRef<{ runId: string; text: string } | null>(null);
  const [composer, setComposer] = useState("");
  const [requireMcpApproval, setRequireMcpApproval] = useState(false);
  const [chatFiles, setChatFiles] = useState<Record<string, ChatFile[]>>({});
  const files = selected ? chatFiles[selected.id] || [] : [];
  const attachmentPending = files.some(item => item.state !== "ready");
  const [pendingDraft, setPendingDraft] = useState<RunAgentInput | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const pendingStream = useRef<AgUiStream | null>(null);
  const terminalStream = useRef<() => void>();
  const mounted = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const pendingResume = useRef<RunAgentInput | null>(null);
  const [streamRevision, setStreamRevision] = useState(0);
  useEffect(() => () => {
    terminalStream.current?.();
    terminalStream.current = undefined;
    const connection = pendingStream.current;
    pendingStream.current = null;
    pendingResume.current = null;
    if (connection && !connection.response.body?.locked) void connection.response.body?.cancel().catch(() => undefined);
  }, [sessionId]);
  const inFlightSubmissions = useRef(new Set<string>());
  const [busy, setBusy] = useState(false);
  const [models, setModels] = useState<SessionModelOption[]>([]);
  const [modelsLoading, setModelsLoading] = useState(false);
  const [modelsError, setModelsError] = useState("");
  const [modelsRevision, setModelsRevision] = useState(0);
  const [modelTarget, setModelTarget] = useState<number | null>(null);
  const [switchingModel, setSwitchingModel] = useState(false);
  const [runsLoading, setRunsLoading] = useState(false);
  const [renameTarget, setRenameTarget] = useState<AgentSession | null>(null);
  const [renameTitle, setRenameTitle] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<AgentSession | null>(null);
  const [newOpen, setNewOpen] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const historyRef = useRef<HTMLDivElement>(null);
  const historyContentRef = useRef<HTMLDivElement>(null);
  const followingRef = useRef(true);
  const restoreScroll = useRef<number>();
  const [following, setFollowing] = useState(true);
  const followLatest = useCallback(() => {
    followingRef.current = true;
    setFollowing(true);
    scrollToConversationEnd(historyRef.current);
  }, []);
  const followContent = useCallback(() => {
    if (followingRef.current) scrollToConversationEnd(historyRef.current);
  }, []);
  function trackScroll() {
    const history = historyRef.current;
    if (!history || restoreScroll.current !== undefined) return;
    const nearBottom = isNearConversationEnd(history);
    followingRef.current = nearBottom;
    setFollowing(nearBottom);
    if (viewKey && sessionViews && selected?.id === sessionId && messages.length) {
      sessionViews.set(viewKey, { ...sessionViews.get(viewKey), scrollTop: nearBottom ? undefined : history.scrollTop });
    }
  }
  const currentSessionId = useRef(sessionId);
  currentSessionId.current = sessionId;

  const replaceRuns = useCallback((active: SessionRun | null, last: SessionRun | null) => {
    runSnapshot.current = active || last;
    provisionalState.current = false;
    frameRevision.current++;
    setActiveRun(active);
    setLastRun(last);
  }, []);

  const denyRunAccess = useCallback(() => {
    if (viewKey) sessionViews?.delete(viewKey);
    restoreScroll.current = undefined;
    diagnosticPoll.current?.stop();
    terminalStream.current?.();
    terminalStream.current = undefined;
    replaceRuns(null, null);
    setDiagnosticError("");
    setProcess(null);
    setStreamText(null);
    setMessages([]);
    setSelected(null);
    setSelectedError("会话不可访问，请返回列表刷新");
  }, [replaceRuns, sessionViews, viewKey]);

  const clearAgentViews = useCallback(() => {
    if (!sessionViews) return;
    for (const key of sessionViews.keys()) {
      if (key.startsWith(`${agentId}/`)) sessionViews.delete(key);
    }
  }, [agentId, sessionViews]);

  const publishRun = useCallback((incoming: SessionRun, fromFrame = false) => {
    const current = runSnapshot.current;
    if (!current || current.id !== incoming.id || current.session_id !== currentSessionId.current) return;
    // A wire frame has no source event_seq. An equal or older source snapshot cannot undo its state.
    if (!fromFrame && provisionalState.current && current.state !== incoming.state && current.event_seq !== undefined
      && (incoming.event_seq === undefined || incoming.event_seq <= current.event_seq)) return;
    const updated = mergeRunSnapshot(current, incoming);
    if (updated === current) return;
    if (updated.state !== current.state) frameRevision.current++;
    if (fromFrame && updated.state !== current.state) provisionalState.current = true;
    if (!fromFrame && (current.event_seq === undefined || updated.event_seq !== current.event_seq)) provisionalState.current = false;
    runSnapshot.current = updated;
    setLastRun(updated);
    const terminal = terminalStates.has(updated.state);
    setActiveRun(terminal ? null : updated);
    if (terminal) {
      diagnosticPoll.current?.stop();
      setDiagnosticError("");
      if (!terminalStates.has(current.state)) {
        setMessageRevision(value => value + 1);
        setRevision(value => value + 1);
      }
    }
  }, []);

  function invalidateAccess() {
    clearAgentViews();
    setAgent(null);
    setAgentError("Agent 不可访问或共享授权已撤销");
    setSelected(null);
    setMessages([]);
    replaceRuns(null, null);
    setDirectory({ items: [], total: 0, page: 1, page_size: 20 });
  }

  useEffect(() => {
    let active = true;
    setAgentLoading(true);
    setAgentError("");
    setAgent(null);
    if (!Number.isInteger(agentId) || agentId <= 0) {
      setAgentError("Agent 地址无效");
      setAgentLoading(false);
      return;
    }
    getAgent(agentId).catch((failure) => {
      if (failure instanceof ApiError && failure.status === 404) return getSharedAgent(agentId);
      throw failure;
    }).then((item) => { if (active) setAgent(item); }).catch((failure) => {
      if (!active) return;
      if (isSessionAccessError(failure)) clearAgentViews();
      setAgentError(errorText(failure));
    }).finally(() => { if (active) setAgentLoading(false); });
    return () => { active = false; };
  }, [agentId, clearAgentViews]);

  useEffect(() => {
    if (task || search === query) return;
    const timer = window.setTimeout(() => setSearch(query), 300);
    return () => window.clearTimeout(timer);
  }, [query, search, task]);

  useEffect(() => {
    if (task || !Number.isInteger(agentId) || agentId <= 0 || !agent || search !== query) return;
    let active = true;
    setDirectoryLoading(true);
    setDirectoryError("");
    listAgentSessions(agentId, page, archived, search).then((result) => { if (active) setDirectory(result); }).catch((failure) => {
      if (!active) return;
      if (isSessionAccessError(failure)) invalidateAccess();
      else setDirectoryError(errorText(failure));
    }).finally(() => { if (active) setDirectoryLoading(false); });
    return () => { active = false; };
  }, [agentId, agent, page, archived, query, search, revision, task]);

  useEffect(() => {
    if (task || !sessionId || params.has("archive") || selected?.id !== sessionId || !selected.archived) return;
    updateDirectory({ archive: 1 });
  }, [params, selected, sessionId, task, updateDirectory]);

  useEffect(() => {
    if (task || directoryLoading || directoryError || search !== query || directory.page !== page || directory.items.length) return;
    const lastPage = Math.max(1, Math.ceil(directory.total / directory.page_size));
    if (page > lastPage) changePage(lastPage, true);
  }, [changePage, directory, directoryError, directoryLoading, page, query, search, task]);

  useEffect(() => {
    if (!sessionId || !agent) { setSelected(null); setSelectedError(""); return; }
    let active = true;
    setSelectedLoading(true);
    setSelectedError("");
    setSelected(null);
    setMessages([]);
    replaceRuns(null, null);
    setStreamText(null);
    setProcess(null);
    streamCache.current = null;
    setDiagnosticError("");
    setPendingDraft(null);
    setRunError("");
    setComposer("");
    setRequireMcpApproval(false);
    setSubmitting(false);
    getAgentSession(agentId, sessionId).then((item) => {
      if (!active) return;
      if (viewKey) setComposer(sessionViews?.get(viewKey)?.draft ?? "");
      setSelected(item);
    }).catch((failure) => { if (active) {
      if (isSessionAccessError(failure)) {
        if (viewKey) sessionViews?.delete(viewKey);
        restoreScroll.current = undefined;
      }
      setSelectedError(errorText(failure)); setMessages([]); replaceRuns(null, null);
    } }).finally(() => { if (active) setSelectedLoading(false); });
    return () => { active = false; attachRead.current?.abort(); };
  }, [agent, agentId, sessionId, replaceRuns, sessionViews, viewKey]);

  useEffect(() => {
    if (!selected || !sessionId) return;
    let active = true;
    setMessagesLoading(true);
    setMessagesError("");
    async function loadHistory() {
      const thread = await getAgUiThread(agentId, sessionId!);
      const all: SessionMessage[] = thread.messages.flatMap<SessionMessage>((item, index) => {
        if (index < (thread.inheritedMessageCount ?? 0) && typeof item.content === "string" && (item.role === "user" || item.role === "assistant")) {
          return [{ id: -(index + 1), run_id: "", inherited: true, role: item.role, content: item.content, create_time: "", attachments: [], artifacts: [] }];
        }
        const details = thread.messageDetails[item.id];
        if (!details || (item.role !== "user" && item.role !== "assistant")) return [];
        if (typeof item.content !== "string") throw new Error("会话消息正文格式无效");
        return [{ ...details, content: item.content, role: item.role }];
      });
      if (!active) return;
      if (!all.length && restoreScroll.current !== undefined) {
        restoreScroll.current = undefined;
        if (viewKey && sessionViews) sessionViews.set(viewKey, { ...sessionViews.get(viewKey), scrollTop: undefined });
        followingRef.current = true;
        setFollowing(true);
      }
      setMessages(all);
    }
    void loadHistory().catch((failure) => { if (active) {
      setMessagesError(errorText(failure));
      if (isSessionAccessError(failure)) denyRunAccess();
    } }).finally(() => { if (active) setMessagesLoading(false); });
    return () => { active = false; };
  }, [agentId, selected?.id, sessionId, messageRevision, denyRunAccess, sessionViews, viewKey]);

  useEffect(() => {
    setModelTarget(null);
    setModels([]);
    setModelsError("");
    if (!selected?.id) return;
    const controller = new AbortController();
    setModelsLoading(true);
    listSessionModels(agentId, selected.id, controller.signal).then(items => { if (!controller.signal.aborted) setModels(items); }).catch((failure) => {
      if (!controller.signal.aborted) setModelsError(errorText(failure));
    }).finally(() => { if (!controller.signal.aborted) setModelsLoading(false); });
    return () => controller.abort();
  }, [agentId, selected?.id, modelsRevision, lastRun?.failure_code]);

  useLayoutEffect(() => {
    restoreScroll.current = viewKey ? sessionViews?.get(viewKey)?.scrollTop : undefined;
    followingRef.current = restoreScroll.current === undefined;
    setFollowing(followingRef.current);
  }, [sessionId, sessionViews, viewKey]);

  useLayoutEffect(() => {
    const history = historyRef.current;
    const position = restoreScroll.current;
    if (!history || position === undefined || messagesLoading || !messages.length || selected?.id !== sessionId) return;
    restoreScroll.current = undefined;
    history.scrollTop = position;
  }, [messages, messagesLoading, selected?.id, sessionId]);

  useLayoutEffect(() => { followContent(); }, [messages, streamText, messagesLoading, activeRun?.state, followContent]);

  useLayoutEffect(() => {
    if (!targetRun || anchoredLocation.current === location.key) return;
    const history = historyRef.current;
    if (!history) return;
    const target = Array.from(history.querySelectorAll<HTMLElement>("[data-trace-run], [data-stream-run]"))
      .find(row => (row.dataset.traceRun ?? row.dataset.streamRun) === targetRun);
    if (!target) return;
    anchoredLocation.current = location.key;
    restoreScroll.current = undefined;
    followingRef.current = false;
    setFollowing(false);
    target.scrollIntoView({ block: "nearest" });
  }, [targetRun, location.key, messages, activeRun?.id, streamText?.runId]);

  useEffect(() => {
    const content = historyContentRef.current;
    if (!content) return;
    const observer = new ResizeObserver(followContent);
    observer.observe(content);
    return () => observer.disconnect();
  }, [selected?.id, followContent]);

  useEffect(() => {
    if (!selected || !sessionId) return;
    let active = true;
    setRunsLoading(true);
    listSessionRuns(agentId, sessionId).then((result) => {
      if (!active) return;
      const running = result.items.find((item) => !terminalStates.has(item.state));
      replaceRuns(running || null, result.items[0] || null);
    }).catch((failure) => { if (active) {
      setRunError(errorText(failure));
      if (isSessionAccessError(failure)) denyRunAccess();
    } }).finally(() => { if (active) setRunsLoading(false); });
    return () => { active = false; };
  }, [agentId, selected?.id, sessionId, replaceRuns, denyRunAccess]);

  useEffect(() => {
    if (embedded || !activeRun || !sessionId || activeRun.session_id !== sessionId) return;
    const runId = activeRun.id;
    const started = initialRead.current?.runId === runId ? initialRead.current.started : undefined;
    const poll = pollVisible(async signal => {
      const revision = frameRevision.current;
      try {
        const current = await getRun(runId, signal);
        if (signal.aborted || currentSessionId.current !== sessionId) return;
        if (revision !== frameRevision.current && current.event_seq === undefined) return;
        setDiagnosticError("");
        publishRun(current);
      } catch (failure) {
        if (signal.aborted || currentSessionId.current !== sessionId) return;
        if (failure instanceof ApiError && [401, 403, 404].includes(failure.status)) denyRunAccess();
        else setDiagnosticError(errorText(failure));
      }
    }, 5000, started);
    diagnosticPoll.current = poll;
    return () => { poll.stop(); diagnosticPoll.current = null; };
  }, [embedded, activeRun?.id, activeRun?.session_id, sessionId, denyRunAccess, publishRun]);

  useEffect(() => {
    if (embedded || !activeRun || !sessionId || activeRun.session_id !== sessionId) return;
    const runId = activeRun.id;
    let state = emptyProcess();
    setStreamText(null);
    setProcess({ runId, state });
    const initial = pendingStream.current?.runId === runId ? pendingStream.current : undefined;
    if (initial) pendingStream.current = null;
    const stop = observeProcess(runId, {
      onFrame: (frame, replay) => {
        state = reduceProcess(state, frame);
        setProcess({ runId, state });
        setStreamText({ runId, text: processAnswer(state) });
        const event = frame.event;
        if (replay) return;
        const current = runSnapshot.current;
        if (!current || current.id !== runId || terminalStates.has(current.state)) return;
        const changeState = (next: string, failure: string | null = null) => {
          if (next !== current.state) publishRun({ ...current, state: next, failure_code: failure, diagnostics: undefined }, true);
        };
        if (event.type === "CUSTOM" && event.name === "y-point.run.metrics") {
          const metrics = event.value as { version?: number; reportedTotalTokens?: number };
          if (metrics.version === 1 && typeof metrics.reportedTotalTokens === "number") {
            publishRun({ ...current, reported_total_tokens: metrics.reportedTotalTokens }, true);
          }
        }
        if (event.type === "RUN_FINISHED") {
          const outcome = event.outcome?.type;
          changeState(outcome === "interrupt" ? "waiting_for_approval" : outcome === "cancelled" ? "cancelled" : "completed");
        }
        if (event.type === "RUN_ERROR") changeState(event.code === "queue_timeout" ? "timed_out" : "failed", event.code || "runtime_error");
        if (event.type === "ACTIVITY_SNAPSHOT" && event.activityType === "y-point.run" && current.event_seq === undefined) {
          const content = event.content as { state?: string; failureCode?: string };
          if (content.state && !terminalStates.has(content.state)) changeState(content.state, content.failureCode || null);
        }
        if (event.type === "CUSTOM" && event.name === "y-point.artifact.available") setMessageRevision(value => value + 1);
        if (["RUN_STARTED", "RUN_FINISHED", "RUN_ERROR", "ACTIVITY_SNAPSHOT", "REASONING_START", "TEXT_MESSAGE_START", "TOOL_CALL_RESULT"].includes(event.type)) {
          diagnosticPoll.current?.refresh();
        }
      },
      onRun: current => {
        publishRun(current);
        diagnosticPoll.current?.refresh();
      },
      onConnection: () => diagnosticPoll.current?.refresh(),
      onResource: () => setMessageRevision(value => value + 1),
      onDenied: denyRunAccess,
    }, true, false, initial);
    return stop;
  }, [embedded, activeRun?.id, activeRun?.session_id, sessionId, streamRevision, denyRunAccess, publishRun]);

  useEffect(() => {
    if (embedded || !lastRun || lastRun.state !== "completed" || !lastRun.publish_answer_artifact) return;
    return observeProcess(lastRun.id, {
      onFrame: () => undefined,
      onRun: () => setMessageRevision(value => value + 1),
      onResource: () => setMessageRevision(value => value + 1),
      onDenied: denyRunAccess,
    }, true, true);
  }, [embedded, lastRun?.id, lastRun?.state, lastRun?.publish_answer_artifact, denyRunAccess]);

  const currentRun = activeRun || lastRun;
  const observedRun = task?.observation?.run;
  const observedProcess = observedRun?.id === currentRun?.id ? task?.observation?.process : undefined;
  const currentProcess = observedProcess ?? (process?.runId === currentRun?.id ? process?.state : undefined);
  useEffect(() => {
    if (observedRun && observedRun.id === currentRun?.id) publishRun(observedRun);
  }, [observedRun, currentRun?.id, publishRun]);
  const resourceSequence = task?.observation?.resourceSequence;
  useEffect(() => {
    if (resourceSequence) setMessageRevision(value => value + 1);
  }, [resourceSequence]);
  const reportState = task?.onState;
  useEffect(() => {
    if (currentRun) reportState?.(currentRun.id, currentRun.state);
  }, [currentRun?.id, currentRun?.state, reportState]);

  const persistedAnswer = (runId: string) => messages.some(item => item.run_id === runId
    && (item.role === "assistant" || Boolean(item.partial_content)));
  const replyText = observedProcess && currentRun ? { runId: currentRun.id, text: processAnswer(observedProcess) } : streamText;
  const preview = replyText && (activeRun?.id === replyText.runId || (lastRun?.id === replyText.runId && terminalStates.has(lastRun.state))) && !(terminalStates.has(lastRun?.state ?? "") && persistedAnswer(replyText.runId))
    && !messages.some(item => item.role === "assistant" && item.run_id === replyText.runId) ? replyText : null;
  const pendingRunId = preview?.runId || (activeRun && !messages.some(item => item.role === "assistant" && item.run_id === activeRun.id) ? activeRun.id : null);
  const selectedModelIssue = models.find(item => item.id === selected?.model_id && !item.selectable);
  const canSend = Boolean(!selectedModelIssue && selected && !selected.archived && agent?.enabled && !activeRun && !submitting && !pendingDraft && !switchingModel && modelTarget === null && !runsLoading);

  function refresh() { setRevision((value) => value + 1); }

  async function createSession() {
    const title = newTitle.trim() || "新对话";
    setBusy(true);
    setDirectoryError("");
    try {
      const created = await createAgentSession(agentId, title);
      setNewOpen(false);
      setNewTitle("");
      refresh();
      openSessionPath(`${basePath}/${created.id}`, true);
    } catch (failure) { setDirectoryError(errorText(failure)); }
    finally { setBusy(false); }
  }

  const branchFrom = useCallback(async (runId: string, artifactId?: string) => {
    if (!sessionId || creatingBranch.current) return;
    creatingBranch.current = true;
    const requestKey = artifactId ? `${runId}:${artifactId}` : runId;
    const branchId = branchRequests.current.get(requestKey) ?? createClientId();
    branchRequests.current.set(requestKey, branchId);
    try {
      const created = await createSessionBranch(agentId, sessionId, runId, branchId, artifactId);
      branchRequests.current.delete(requestKey);
      if (currentSessionId.current !== sessionId) return;
      setRevision(value => value + 1);
      openSessionPath(`${basePath}/${created.id}`, true);
    } catch (failure) {
      if (currentSessionId.current === sessionId) message.error(errorText(failure));
    } finally {
      creatingBranch.current = false;
    }
  }, [agentId, basePath, message, openSessionPath, sessionId]);

  async function renameSession() {
    if (!renameTarget || !renameTitle.trim()) return;
    setBusy(true);
    setDirectoryError("");
    try {
      const updated = await updateAgentSession(agentId, renameTarget, { title: renameTitle.trim() });
      if (updated.id === currentSessionId.current) setSelected(updated);
      setRenameTarget(null);
      refresh();
    } catch (failure) { setDirectoryError(`${errorText(failure)}；请刷新会话后重试`); refresh(); }
    finally { setBusy(false); }
  }

  async function toggleArchive(target: AgentSession) {
    setBusy(true);
    setDirectoryError("");
    try {
      const updated = await updateAgentSession(agentId, target, { archived: !target.archived });
      if (updated.id === currentSessionId.current) setSelected(updated);
      refresh();
      message.success(updated.archived ? "会话已归档" : "会话已恢复");
    } catch (failure) { setDirectoryError(`${errorText(failure)}；请刷新会话后重试`); refresh(); }
    finally { setBusy(false); }
  }

  async function removeSession() {
    if (!deleteTarget) return;
    setBusy(true);
    setDirectoryError("");
    try {
      await deleteAgentSession(agentId, deleteTarget.id);
      sessionViews?.delete(`${agentId}/${deleteTarget.id}`);
      if (deleteTarget.id === sessionId) openSessionPath(basePath);
      setDeleteTarget(null);
      refresh();
      message.success("会话已删除");
    } catch (failure) { setDirectoryError(errorText(failure)); }
    finally { setBusy(false); }
  }

  async function switchModel() {
    if (!selected || modelTarget === null || activeRun || pendingDraft || switchingModel || runsLoading) return;
    const targetSessionId = selected.id;
    setSwitchingModel(true);
    setRunError("");
    try {
      const updated = await updateAgentSession(agentId, selected, { model_id: modelTarget });
      if (currentSessionId.current !== targetSessionId) return;
      setSelected(updated);
      setModelTarget(null);
      refresh();
      message.success("模型已切换，从下一条消息开始使用");
    } catch (failure) {
      if (currentSessionId.current !== targetSessionId) return;
      setRunError(errorText(failure));
      setModelTarget(null);
      setModelsRevision(value => value + 1);
      await Promise.allSettled([
        getAgentSession(agentId, targetSessionId).then(current => { if (currentSessionId.current === targetSessionId) setSelected(current); }),
        listSessionRuns(agentId, targetSessionId).then(result => {
          if (currentSessionId.current !== targetSessionId) return;
          replaceRuns(result.items.find(item => !terminalStates.has(item.state)) || null, result.items[0] || null);
        }),
      ]);
    } finally { setSwitchingModel(false); }
  }

  async function attachStream(connection: AgUiStream, targetSessionId: string) {
    const previous = runSnapshot.current;
    const controller = new AbortController();
    attachRead.current = controller;
    try {
      // Resume keeps the same business Run. Reuse its current snapshot and refresh through the existing poll.
      const sameRun = previous?.id === connection.runId && previous.session_id === targetSessionId;
      const started = performance.now();
      const run = sameRun ? previous : await getRun(connection.runId, controller.signal);
      if (controller.signal.aborted || !mounted.current || currentSessionId.current !== targetSessionId) {
        await connection.response.body?.cancel();
        return;
      }
      terminalStream.current?.();
      terminalStream.current = undefined;
      if (terminalStates.has(run.state)) {
        replaceRuns(null, run);
        // The run record can reach its terminal state while the POST stream is still delivering text.
        let state = emptyProcess();
        terminalStream.current = observeProcess(run.id, {
          onFrame: frame => {
            if (currentSessionId.current !== targetSessionId || runSnapshot.current?.id !== run.id) return;
            state = reduceProcess(state, frame);
            setProcess({ runId: run.id, state });
            setStreamText({ runId: run.id, text: processAnswer(state) });
            if (frame.event.type === "RUN_FINISHED" || frame.event.type === "RUN_ERROR") {
              setMessageRevision(value => value + 1);
            }
          },
          onRun: () => setMessageRevision(value => value + 1),
          onDenied: denyRunAccess,
        }, false, false, connection);
        setMessageRevision(value => value + 1);
        return;
      }
      if (pendingStream.current) void pendingStream.current.response.body?.cancel().catch(() => undefined);
      pendingStream.current = connection;
      setStreamRevision(value => value + 1);
      if (sameRun) {
        frameRevision.current++;
        diagnosticPoll.current?.refresh();
      } else {
        initialRead.current = { runId: run.id, started };
        setDiagnosticError("");
        replaceRuns(run, run);
      }
    } catch (failure) {
      await connection.response.body?.cancel().catch(() => undefined);
      if (!controller.signal.aborted && currentSessionId.current === targetSessionId
        && failure instanceof ApiError && [401, 403, 404].includes(failure.status)) denyRunAccess();
      throw failure;
    } finally {
      if (attachRead.current === controller) attachRead.current = null;
    }
  }

  async function send(draft?: RunAgentInput) {
    if (!selected || inFlightSubmissions.current.has(selected.id) || (!draft && !canSend)) return;
    const targetSessionId = selected.id;
    const text = composer.trim();
    if (!draft && (!text || attachmentPending)) return;
    inFlightSubmissions.current.add(targetSessionId);
    followLatest();
    setSubmitting(true);
    setRunError("");
    try {
      let next = draft;
      if (!next) {
        const props = {
          ...(capabilityDraft?.sessionId === targetSessionId ? capabilityDraft.value : {}),
          model_id: selected.model_id ?? undefined,
          expected_session_version: selected.version, publish_answer_artifact: false, require_mcp_approval: requireMcpApproval,
          artifact_ids: files.flatMap(item => item.artifact ? [item.artifact.id] : []),
          context_artifact_ids: files.flatMap(item => item.context && item.artifact ? [item.artifact.id] : []),
        };
        if (props.artifact_ids.length) await checkSessionAttachments(agentId, targetSessionId, props);
        next = {
          threadId: targetSessionId, runId: createClientId(), protocolVersion: "1.0", tools: [], context: [],
          messages: [{ id: createClientId(), role: "user", content: text }], forwardedProps: props,
        };
      }
      if (currentSessionId.current !== targetSessionId) return;
      setPendingDraft(next);
      const connection = await openAgUiRun(agentId, next);
      const view = viewKey ? sessionViews?.get(viewKey) : undefined;
      if (view?.draft === composer && viewKey) sessionViews?.set(viewKey, { ...view, draft: undefined });
      await attachStream(connection, targetSessionId);
      if (currentSessionId.current !== targetSessionId) return;
      setPendingDraft(null);
      setComposer("");
      setCapabilityDraft(undefined);
      setChatFiles(current => ({ ...current, [targetSessionId]: [] }));
      setMessageRevision(value => value + 1);
      refresh();
      void getAgentSession(agentId, targetSessionId).then(current => {
        if (currentSessionId.current === targetSessionId) setSelected(current);
      }).catch(failure => {
        if (currentSessionId.current !== targetSessionId) return;
        if (isSessionAccessError(failure)) denyRunAccess();
        else setRunError(`会话状态刷新失败：${errorText(failure)}`);
      });
    } catch (failure) {
      if (currentSessionId.current !== targetSessionId) return;
      setRunError(errorText(failure));
      if (failure instanceof ApiError && failure.status === 409) {
        const reason = failure.data && typeof failure.data === "object" && "reason" in failure.data ? failure.data.reason : undefined;
        if (reason === "session_version_changed" || reason === "session_model_changed" || reason === "submission_conflict") {
          setRunError(`${errorText(failure)}；已保留输入，请确认会话最新状态后重新发送`);
          setMessageRevision(value => value + 1);
        }
        setPendingDraft(null);
        listSessionRuns(agentId, targetSessionId).then(result => {
          if (currentSessionId.current !== targetSessionId) return;
          replaceRuns(result.items.find(item => !terminalStates.has(item.state)) || null, result.items[0] || null);
        }).catch(() => undefined);
        getAgentSession(agentId, targetSessionId).then(current => {
          if (currentSessionId.current === targetSessionId) setSelected(current);
        }).catch(() => undefined);
      }
    } finally {
      inFlightSubmissions.current.delete(targetSessionId);
      if (currentSessionId.current === targetSessionId) setSubmitting(false);
    }
  }

  async function resumeRun(approvalId: string, decision: import("./api").ApprovalDecision, decisions?: import("./api").ApprovalActionDecision[], scope: import("./api").SessionApprovalScope = "once") {
    if (!selected || !activeRun) return;
    if (task) {
      await request(`${task.workspacePath}/runs/${encodeURIComponent(activeRun.id)}/approval`, {
        method: "POST", body: JSON.stringify({ approval_id: approvalId, decision, decisions, scope }),
      });
      return;
    }
    const targetSessionId = selected.id;
    const existing = pendingResume.current;
    let input: RunAgentInput;
    if (existing?.threadId === targetSessionId && existing.resume?.[0]?.interruptId === approvalId
      && existing.resume[0].payload?.decision === decision && (existing.resume[0].payload?.scope || "once") === scope && JSON.stringify(existing.resume[0].payload?.decisions) === JSON.stringify(decisions)) input = existing;
    else {
      const thread = await getAgUiThread(agentId, targetSessionId);
      input = {
        threadId: targetSessionId, runId: createClientId(), protocolVersion: "1.0", tools: [], context: [],
        messages: thread.messages, resume: [{ interruptId: approvalId, status: "resolved", payload: { decision, ...(scope !== "once" ? { scope } : {}), ...(decisions ? { decisions } : {}) } }],
      };
    }
    if (currentSessionId.current !== targetSessionId) return;
    pendingResume.current = input;
    const connection = await openAgUiRun(agentId, input);
    await attachStream(connection, targetSessionId);
    pendingResume.current = null;
  }

  async function changePause(instruction?: string, skipTools = false) {
    if (!activeRun) return;
    const version = activeRun.human_pause?.version;
    if (instruction !== undefined && !version) return;
    const targetSessionId = sessionId;
    setBusy(true);
    setRunError("");
    try {
      const updated = instruction !== undefined && version
        ? await resumeRunPause(activeRun.id, version, instruction, skipTools)
        : await requestRunPause(activeRun.id);
      if (mounted.current && currentSessionId.current === targetSessionId) {
        publishRun(updated);
        diagnosticPoll.current?.refresh();
      }
    } catch (failure) {
      if (!mounted.current || currentSessionId.current !== targetSessionId) return;
      if (isSessionAccessError(failure)) denyRunAccess();
      else setRunError(errorText(failure));
      diagnosticPoll.current?.refresh();
    } finally {
      if (mounted.current) setBusy(false);
    }
  }

  async function stopRun() {
    if (!activeRun) return;
    const targetSessionId = sessionId;
    setBusy(true);
    setRunError("");
    try {
      const updated = await cancelRun(activeRun.id);
      if (currentSessionId.current === targetSessionId) {
        publishRun(updated);
        diagnosticPoll.current?.refresh();
      }
    }
    catch (failure) {
      if (currentSessionId.current !== targetSessionId) return;
      if (failure instanceof ApiError && [401, 403, 404].includes(failure.status)) denyRunAccess();
      else setRunError(errorText(failure));
    }
    finally { setBusy(false); }
  }

  function sessionMenu(item: AgentSession) {
    return [
      { key: "rename", label: "重命名", icon: <Pencil size={15} />, onClick: () => { setRenameTarget(item); setRenameTitle(item.title); } },
      { key: "archive", label: item.archived ? "恢复" : "归档", icon: item.archived ? <RotateCcw size={15} /> : <Archive size={15} />, onClick: () => void toggleArchive(item) },
      { key: "delete", label: "删除", danger: true, icon: <Trash2 size={15} />, onClick: () => setDeleteTarget(item) },
    ];
  }

  const history = selected && <>
          <div className="sessions-history" ref={historyRef} onScroll={trackScroll}>
            <div className="sessions-history-content" ref={historyContentRef}>
            {selected.replayed_attachment && <Alert className="sessions-alert" type="info" showIcon
              message={`已重读 ${selected.replayed_attachment.filename}（${selected.replayed_attachment.end} 字符）`} />}
            {isMobile && directoryError && <Alert className="sessions-alert" type="error" showIcon message={directoryError} action={<Button size="small" onClick={refresh}>重试</Button>} />}
            {messagesError && <Alert className="sessions-alert" type="error" showIcon message={messagesError} action={<Button size="small" onClick={() => setMessageRevision((value) => value + 1)}>重试</Button>} />}
            {messagesLoading && !messages.length && !preview ? <Skeleton active paragraph={{ rows: 4 }} /> : messages.length ? <MessageHistory excerpt={task?.excerpt} onBranch={task ? undefined : branchFrom} items={messages} pendingRunId={pendingRunId} inspectedRunId={inspectorOpen ? currentRun?.id : undefined} streamCache={streamCache} ownedAgent={agent && "system_prompt" in agent ? agent.id : undefined} traceOrigin={task ? undefined : traceOrigin} /> : !preview && !activeRun ? <div className="sessions-history-empty"><Empty description={agent?.welcome_message || "暂无消息"} /></div> : null}
            {pendingRunId && <div className="sessions-messages"><div className="session-message session-message-assistant" data-stream-run={pendingRunId}><div className="session-message-avatar"><Bot size={18} /></div><div className="session-message-main"><div className="session-message-meta"><strong>Agent</strong>{(currentRun?.model_id ?? selected.model_id) && <span className="session-message-model">{models.find(item => item.id === (currentRun?.model_id ?? selected.model_id))?.display_name || `模型 #${currentRun?.model_id ?? selected.model_id}`}</span>}</div><PartialRunNotice state={currentRun?.state} failureCode={currentRun?.failure_code} hasPartialContent={Boolean(preview?.text)} />{!inspectorOpen && <RunActivity key={pendingRunId} runId={pendingRunId} state={currentProcess ?? emptyProcess()} active={activeRun?.id === pendingRunId} onProgress={followContent} />}{preview?.text && <><div className="session-message-content">{activeRun?.id === preview.runId ? <StreamingMessage key={preview.runId} runId={preview.runId} text={preview.text} onProgress={visible => { streamCache.current = { runId: preview.runId, text: visible }; followContent(); }} /> : <MessageContent text={preview.text} runId={preview.runId} />}</div><MessageActions text={preview.text} copyLabel="复制当前回复" /></>}<RunMetrics run={currentRun} active={activeRun?.id === pendingRunId} /></div></div></div>}
            <div className="sessions-message-details">
              {activeRun?.state === "running" && currentProcess?.entries.some(entry => entry.kind === "call" && entry.call.kind === "mcp" && entry.call.status === "running")
                && <RunMcpForms key={activeRun.id} runId={activeRun.id} />}
              {!task && activeRun?.human_pause && ["requested", "waiting", "ready"].includes(activeRun.human_pause.status)
                && <RunPause key={activeRun.human_pause.version} pause={activeRun.human_pause} busy={busy} onResume={changePause} />}
              {activeRun?.state === "waiting_for_approval" && (!activeRun.human_pause || ["requested", "resumed"].includes(activeRun.human_pause.status)) && <RunApproval key={activeRun.id} runId={activeRun.id}
                observedRevision={embedded ? task?.observation?.approvalRevision ?? "" : undefined}
                onResume={resumeRun} onRefreshRun={() => diagnosticPoll.current?.refresh()} />}
              {!inspectorOpen && currentRun?.context_budget && !messages.some(item => item.role === "assistant" && item.run_id === currentRun.id)
                && <RunToolResults runId={currentRun.id} active={Boolean(activeRun)} resourceSequence={embedded ? resourceSequence ?? 0 : undefined} />}
              <div className={currentRun ? "sessions-run-status" : undefined}>
                <span className="sessions-run-announcement" role="status" aria-atomic="true">
                  {currentRun && <Tag color={terminalStates.has(currentRun.state) ? currentRun.state === "completed" ? "success" : "error" : "processing"}>
                    <RunStateLabel state={currentRun.state} />
                  </Tag>}
                </span>
                {currentRun && <>
                  <RunDiagnosticStatus run={currentRun} />
                  {currentRun.failure_code && <span>{failureLabels[currentRun.failure_code] || currentRun.failure_code}</span>}
                  {!task && activeRun && ["queued", "running"].includes(activeRun.state)
                    && (!activeRun.human_pause || activeRun.human_pause.status === "resumed")
                    && <Button size="small" loading={busy} onClick={() => void changePause()}>请求暂停</Button>}
                  {activeRun && <Button size="small" icon={<Square size={13} />} loading={busy} onClick={() => void stopRun()}>取消</Button>}
                </>}
              </div>
              {activeRun && diagnosticError && <Alert className="sessions-alert" type="warning" showIcon message="运行诊断暂未更新"
                description={`当前为上次可用状态。${diagnosticError}`}
                action={<Button size="small" onClick={() => diagnosticPoll.current?.refresh()}>重试诊断</Button>} />}
              {runError && <Alert className="sessions-alert" type="error" showIcon message={runError} />}
            </div>
            </div>
          </div>
          {!task && !following && <div className="sessions-jump"><Button icon={<ArrowDown size={16} />} onClick={followLatest}>回到最新消息</Button></div>}
  </>;

  if (task) {
    const failure = agentError || selectedError;
    return failure ? <Alert type="error" showIcon message={failure} /> : history || <Spin aria-label="加载任务" />;
  }

  const closeInspector = () => {
    setInspectedSession(undefined);
    if (inlineInspector) inspectorToggle.current?.focus();
  };
  const inspector = inspectorOpen && selected?.id === sessionId && <RunInspector key={currentRun?.id ?? "empty"} run={currentRun} loading={runsLoading}
    process={currentProcess} active={Boolean(activeRun)} status={currentRun && (stateLabels[currentRun.state] || currentRun.state) || undefined}
    onClose={inlineInspector ? closeInspector : undefined} traceOrigin={traceOrigin} />;

  const agentHeading = <div className="sessions-page-heading">
    <Tooltip title={playgroundEntry ? "返回 Playground" : "返回 Agent 列表"}><Button type="text" icon={<ArrowLeft size={18} />} aria-label={playgroundEntry ? "返回 Playground" : "返回 Agent 列表"} onClick={() => navigate(returnHref)} /></Tooltip>
    <div><h1 title={agent?.name}>{agent?.name || "会话"}</h1></div>
  </div>;

  return <div className="workspace sessions-page">
    {(agentLoading || agentError) && agentHeading}
    {agentLoading ? <div className="page-loading"><Spin /></div> : agentError ? <Alert type="error" showIcon message={agentError} action={<Button size="small" onClick={() => navigate(returnHref)}>返回 Agent</Button>} /> : <div className={`sessions-surface ${isMobile && sessionId ? "sessions-has-selection" : ""}${inspector && inlineInspector ? " sessions-surface-inspecting" : ""}`}>
      <aside className="sessions-rail" aria-label="会话列表">
        {agentHeading}
        <Button className="sessions-agent-picker" size="small" icon={<PanelsTopLeft size={15} />} onClick={() => navigate(playgroundHref)}>切换 Agent</Button>
        <div className="sessions-rail-top"><strong>会话</strong>{directoryLoading && directory.items.length > 0 && <Spin size="small" aria-label="正在更新会话列表" />}<Tooltip title="新建会话"><Button type="primary" icon={<Plus size={17} />} aria-label="新建会话" disabled={!agent?.enabled} onClick={() => setNewOpen(true)} /></Tooltip></div>
        <Input className="sessions-search" aria-label="搜索会话" prefix={<Search size={16} />} placeholder="搜索标题" value={searchInput} onChange={event => updateDirectory({ q: event.target.value, page: undefined })} maxLength={128} allowClear />
        <Tabs activeKey={archived ? "archived" : "active"}
          onChange={key => updateDirectory({ archive: key === "archived" ? 1 : sessionId ? 0 : undefined, page: undefined }, false)}
          items={[{ key: "active", label: "进行中" }, { key: "archived", label: "已归档" }]} />
        {directoryError && <Alert className="sessions-alert" type="error" showIcon message={directoryError} action={<Button size="small" onClick={refresh}>重试</Button>} />}
        {directoryLoading && !directory.items.length ? <Skeleton active paragraph={{ rows: 5 }} /> : directory.items.length === 0 ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={search ? "没有符合条件的会话" : archived ? "没有已归档的会话" : "还没有会话"} /> : <div className="sessions-list">
          {directory.items.map((item) => <div className={`sessions-list-row ${sessionId === item.id ? "sessions-list-row-active" : ""}`} key={item.id}>
            <button type="button" className="sessions-list-open" onClick={() => openSessionPath(`${basePath}/${item.id}`)}><MessageSquareText size={17} aria-hidden /><span><strong>{item.title}</strong><small>{displayTime(item.update_time)}</small></span></button>
            <Dropdown menu={{ items: sessionMenu(item) }} trigger={["click"]}><Tooltip title="会话操作"><Button type="text" icon={<MoreHorizontal size={16} />} aria-label={`${item.title} 操作`} disabled={busy} /></Tooltip></Dropdown>
          </div>)}
        </div>}
        {directory.total > directory.page_size && <Pagination className="sessions-pagination" size="small" current={page} pageSize={directory.page_size} total={directory.total}
          onChange={value => changePage(value)} showSizeChanger={false} />}
      </aside>
      <section className="sessions-main" aria-label="当前会话">
        {!sessionId ? <div className="sessions-placeholder"><Empty description="选择或新建会话" /></div> : selectedError && !selectedLoading ? <Alert type="error" showIcon message={selectedError} action={<Button size="small" onClick={() => openSessionPath(basePath)}>返回列表</Button>} /> : !selected || selected.id !== sessionId || selectedLoading ? <div className="page-loading"><Spin /></div> : <>
          <div className="sessions-current-header">
            {isMobile && <Tooltip title="返回会话列表"><Button type="text" icon={<ArrowLeft size={18} />} aria-label="返回会话列表" onClick={() => openSessionPath(basePath)} /></Tooltip>}
            <div className="sessions-current-title"><div className="sessions-current-name"><strong>{selected.title}</strong>
              <small>{isMobile && agent?.name ? `${agent.name} · ` : ""}{agent && "owner_id" in agent ? "共享 Agent" : "我的 Agent"}
                {selected.model_id != null && ` · ${models.find(model => model.id === selected.model_id)?.display_name || `模型 #${selected.model_id}`}`}
              </small></div>{selected.source_session_id && <Button size="small" type="link" onClick={() => openSessionPath(`${basePath}/${selected.source_session_id}`)}>来源会话</Button>}{selected.archived && <Tag>已归档</Tag>}</div>
            <div className="sessions-current-actions">
              <Tooltip title="执行历史"><Link className="sessions-history-link" aria-label="执行历史"
                to={sessionHistoryHref(agentId, selected.id, selected.archived, Boolean(agent && "owner_id" in agent))}>
                <History size={17} aria-hidden />
              </Link></Tooltip>
              <Tooltip title="本轮执行"><Button ref={inspectorToggle} className="sessions-inspector-toggle" type="text" icon={<Activity size={17} />}
                aria-label="本轮执行" aria-expanded={inspectorOpen} onClick={() => inspectorOpen ? closeInspector() : setInspectedSession(selected.id)}>{!isMobile && "本轮执行"}</Button></Tooltip>
              <Tooltip title="刷新会话"><Button type="text" icon={<RefreshCw size={17} />} aria-label="刷新会话" onClick={() => {
                const targetSessionId = selected.id;
                setMessageRevision((value) => value + 1);
                void getAgentSession(agentId, targetSessionId).then((current) => {
                  if (currentSessionId.current === targetSessionId) setSelected(current);
                }).catch((failure) => {
                  if (currentSessionId.current !== targetSessionId) return;
                  if (isSessionAccessError(failure)) denyRunAccess();
                  else setRunError(errorText(failure));
                });
              }} /></Tooltip>
              <Dropdown menu={{ items: sessionMenu(selected) }} trigger={["click"]}><Tooltip title="会话操作"><Button type="text" icon={<MoreHorizontal size={17} />} aria-label="当前会话操作" disabled={busy} /></Tooltip></Dropdown>
            </div>
          </div>
          <SessionMetrics key={`${agentId}:${selected.id}`} agentId={agentId} sessionId={selected.id} refreshKey={messageRevision} active={Boolean(activeRun)} />
          {history}
          <div className="sessions-composer">
            <div className="sessions-composer-context">
              <div className="sessions-composer-tools">
                <div className="sessions-model-bar">
                  <Tooltip title={activeRun ? "本轮结束后可切换模型" : "切换模型从下一条消息生效"}><label htmlFor="session-model">当前模型</label></Tooltip>
                  <ModelSelector id="session-model" aria-label="当前对话模型" className="sessions-model-select" missingLabel="目录不可用"
                    loading={modelsLoading} value={selected.model_id ?? undefined} placeholder="选择模型" popupMatchSelectWidth={false}
                    disabled={selected.archived || !agent?.enabled || Boolean(activeRun) || submitting || busy || switchingModel || Boolean(pendingDraft) || runsLoading}
                    onChange={(value: number) => { if (value !== selected.model_id) setModelTarget(value); }}
                    options={[
                      ...models.map(item => ({ value: item.id, disabled: !item.selectable, searchText: `${item.provider_name} ${item.display_name}`,
                        label: <Tooltip title={[item.display_name, item.provider_name, item.notice || item.verified_capabilities.join(" / ")].filter(Boolean).join(" · ")}><span className="sessions-model-option"><span>{item.display_name}</span><small>{item.provider_name}{item.notice ? ` · ${item.notice}` : ""}</small></span></Tooltip> })),
                    ]} />
                  {modelsError && <Tooltip title={modelsError}><Button size="small" onClick={() => setModelsRevision(value => value + 1)}>重试模型目录</Button></Tooltip>}
                </div>
                <SessionApprovalOptions key={`approval-options:${selected.id}`} agentId={agentId} sessionId={selected.id}
                  revision={activeRun?.state || lastRun?.state || ""} required={requireMcpApproval}
                  disabled={!canSend || Boolean(pendingDraft)} onChange={setRequireMcpApproval} />
              </div>
              {selectedModelIssue && <Alert className="sessions-alert" type="error" showIcon message={`${selectedModelIssue.display_name} 暂不可用`} description={selectedModelIssue.notice || "请管理员检查模型部署和授权，并测试文本调用。"} action={<Button size="small" loading={modelsLoading} onClick={() => setModelsRevision(value => value + 1)}>刷新模型状态</Button>} />}
              <ChatAttachments key={`attachments:${selected.id}`} items={files} disabled={!canSend} onChange={update => {
                const target = selected.id; setChatFiles(current => ({ ...current, [target]: update(current[target] || []) }));
              }} />
              <RunCapabilityPicker key={`capabilities:${selected.id}`} agentId={agentId} disabled={!canSend}
                value={capabilityDraft?.sessionId === selected.id ? capabilityDraft.value : {}}
                onChange={value => setCapabilityDraft({ sessionId: selected.id, value })} />
              {pendingDraft && <div className="sessions-retry"><Button size="small" loading={submitting} onClick={() => void send(pendingDraft)}>重试提交</Button><Button size="small" onClick={() => { setPendingDraft(null); setRunError(""); }}>放弃重试</Button></div>}
            </div>
            <ConversationInput aria-label="消息内容" value={composer} onChange={event => {
              const draft = event.target.value;
              setComposer(draft);
              if (viewKey && sessionViews) sessionViews.set(viewKey, { ...sessionViews.get(viewKey), draft: draft || undefined });
            }} placeholder={selected.archived ? "会话已归档" : "输入消息，Enter 发送，Shift + Enter 换行"} autoSize={{ minRows: 3, maxRows: 6 }}
              disabled={!canSend} canSubmit={canSend && Boolean(composer.trim()) && !attachmentPending} onSubmit={() => void send()} />
            <div className="sessions-composer-footer">
              <span className="sessions-composer-hint">{selected.archived ? "已归档" : activeRun ? <RunStateLabel state={activeRun.state} /> : "Enter 发送 · Shift + Enter 换行"}</span>
              <Button type="primary" icon={<SendHorizontal size={17} />} loading={submitting} disabled={!canSend || !composer.trim() || attachmentPending} onClick={() => void send()}>发送</Button>
            </div>
          </div>
        </>}
      </section>
      {inspector && inlineInspector && <aside className="sessions-inspector" aria-label="本轮执行">{inspector}</aside>}
    </div>}
    {!inlineInspector && <Drawer className="sessions-inspector-drawer" title="本轮执行" open={Boolean(inspector)}
      width="min(100vw, 380px)" onClose={closeInspector}>{inspector}</Drawer>}
    <Modal title="切换当前对话模型" open={modelTarget !== null} onCancel={() => { if (!switchingModel) setModelTarget(null); }}
      onOk={() => void switchModel()} okText="切换模型" cancelText="取消" confirmLoading={switchingModel}
      okButtonProps={{ disabled: Boolean(activeRun) || runsLoading || switchingModel }} cancelButtonProps={{ disabled: switchingModel }} closable={!switchingModel} maskClosable={!switchingModel}>
      <p>后续消息将使用 <strong>{models.find(item => item.id === modelTarget)?.display_name || `模型 #${modelTarget}`}</strong>，此选择只影响当前对话。</p>
      <p>新模型将收到已完成轮次的文字历史。跨供应商切换时，历史文字会发送给目标供应商；较长历史会摘要或仅携带最近部分。</p>
      <p>历史附件正文、图片和工具内部状态不会自动迁移。需要文件内容时请重新附加，或让模型使用文件工具读取已有产物。</p>
    </Modal>
    <Modal title="新建会话" open={newOpen} onCancel={() => setNewOpen(false)} onOk={() => void createSession()} okText="创建" okButtonProps={{ loading: busy }} cancelText="取消"><Input aria-label="会话标题" placeholder="新对话" maxLength={128} value={newTitle} onChange={(event) => setNewTitle(event.target.value)} onPressEnter={() => void createSession()} /></Modal>
    <Modal title="重命名会话" open={Boolean(renameTarget)} onCancel={() => setRenameTarget(null)} onOk={() => void renameSession()} okText="保存" okButtonProps={{ loading: busy, disabled: !renameTitle.trim() }} cancelText="取消"><Input aria-label="新标题" maxLength={128} value={renameTitle} onChange={(event) => setRenameTitle(event.target.value)} onPressEnter={() => void renameSession()} /></Modal>
    <Modal title={`删除 ${deleteTarget?.title || "会话"}？`} open={Boolean(deleteTarget)} onCancel={() => setDeleteTarget(null)} onOk={() => void removeSession()} okText="删除" okButtonProps={{ danger: true, loading: busy }} cancelText="取消"><Typography.Text type="secondary">删除后会话不再显示，运行中的会话无法删除。</Typography.Text></Modal>
  </div>;
}
