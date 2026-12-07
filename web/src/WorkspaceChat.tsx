import { useCallback, useEffect, useRef, useState } from "react";
import { App as AntApp, Alert, Button, Checkbox, Dropdown, Empty, Input, Modal, Select, Space, Spin, Tabs, Tag, Tooltip } from "antd";
import { Archive, ArrowLeft, ChevronDown, ChevronRight, History, MessageSquareText, MoreHorizontal, Pencil, Plus, RotateCcw, SendHorizontal, Trash2 } from "lucide-react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { emptyProcess, readWorkspaceStream, reduceProcess, type WorkspaceRunObservation } from "./ag-ui";
import { ApiError, request, type WorkspaceDispatchInput, type WorkspaceDispatchResult, type WorkspaceMode, type RunCapabilitySelection } from "./api";
import { createClientId } from "./browser-compat";
import ChatAttachments, { type ChatFile } from "./components/ChatAttachments";
import ConversationInput from "./components/ConversationInput";
import RunCapabilityPicker from "./components/RunCapabilityPicker";
import ModelSelector from "./components/ModelSelector";
import { isNearConversationEnd, scrollToConversationEnd } from "./components/conversation-scroll";
import { MessageContent } from "./components/MessageContent";
import { mergeRunSnapshot, pollVisible, terminalRunStates } from "./run-diagnostics";
import Sessions from "./Sessions";
import WorkspaceModelReply from "./components/WorkspaceModelReply";
import type { WorkspaceExcerpt, WorkspaceExcerptSelection } from "./components/WorkspaceReplyExcerpt";
import { usePageLocation } from "./layout/page-location";
import { positiveInteger, workspaceHistoryHref, workspaceRunHref } from "./runs/run-view";
import "./styles/sessions.css";

type Thread = { id: string; title: string; version: number; archived: boolean; model_id: number | null };
type DirectoryCursor = { updated_at: string; id: string };
type DirectoryPage = { items: Thread[]; next_before: DirectoryCursor | null };
const modeLabels = { auto: "自动匹配", collaborate: "多方协作", manual: "指定 Agent" };
const routingLabels: Record<string, string> = {
  exact_mention: "点名命中", semantic_match: "职责匹配", manual_selection: "用户指定",
  consult_all: "同题征询", model_fallback: "普通模型回复", continuation: "续跑", agent_catalog: "目录查询",
};
type Turn = {
  mode?: WorkspaceMode; message?: string; title: string; turn: number; agent_id: number | null; session_id: string | null;
  name: string; run_id: string; state: string; step?: number | null; waiting_for_predecessor?: boolean; failure_code?: string | null;
};
type SummarySource = { run_id: string; turn: number; name: string; task: string; state: string };
function excerptQuoteOffsets(answer: string, sources: SummarySource[], references: WorkspaceExcerpt[]): Map<number, WorkspaceExcerpt> {
  const heading = "\n### 成员交付摘录\n";
  const headingStart = answer.lastIndexOf(heading);
  const offsets = new Map<number, WorkspaceExcerpt>();
  if (headingStart < 0 || !references.length) return offsets;
  const start = headingStart + heading.length;
  const quotes = Array.from(answer.slice(start).matchAll(/^\[(\d+)\]\n\n(?=> )/gm));
  if (quotes.length !== references.length) return offsets;
  for (const [index, quote] of quotes.entries()) {
    const reference = references[index];
    if (reference.source_id !== sources[Number(quote[1]) - 1]?.run_id) return new Map();
    offsets.set(start + quote.index + quote[0].length, reference);
  }
  return offsets;
}
type Coordination = {
  state: "pending" | "completed" | "cancelled"; message: string; mode: WorkspaceMode;
  catalog?: (Member & { enabled: boolean })[];
  followup?: { question: string; state: string; requester_run_id: string; requester_agent_id: number; target_agent_id: number; reason?: string };
  summary?: {
    answer: string; sources: SummarySource[]; missing: SummarySource[]; followup_reason?: string;
    summary_status?: "completed" | "failed" | "skipped" | null; rejected_excerpts?: number;
    excerpt_refs?: WorkspaceExcerpt[];
  };
};
type Snapshot = Thread & {
  turns: Turn[]; coordination: Record<string, Coordination>;
  workflows?: Record<number, { id: number; name: string; version: number; steps: number }>;
  routing?: Record<number, { reason_type: string; reason: string }>;
  active_turn: number | null; continuable_turns: number[];
  resumed_from: Record<number, number>; uncovered: Record<number, string[]>;
  round_numbers?: Record<number, number>;
  cursor: string; before_turn: number | null; next_before: number | null; page_turns: number[];
};
type Member = { id: number; name: string; description?: string };
type WorkspaceModel = { id: number; display_name: string; provider_name: string; verified_capabilities: string[] };
const failureText = (error: unknown) => error instanceof Error ? error.message : "请求失败";

function Conversation({ id, onChanged }: { id: string; onChanged: (archived?: boolean, deleted?: boolean) => void }) {
  const { message } = AntApp.useApp();
  const [params] = useSearchParams();
  const requestedTurn = positiveInteger(params.get("turn"));
  const linkedTurn = requestedTurn && requestedTurn < Number.MAX_SAFE_INTEGER ? requestedTurn : undefined;
  const linkedRun = linkedTurn ? params.get("run") ?? undefined : undefined;
  const [snapshot, setSnapshot] = useState<Snapshot>();
  usePageLocation({ title: snapshot?.title });
  const [pageHistory, setPageHistory] = useState<number[]>(() => linkedTurn ? [linkedTurn + 1] : []);
  const beforeTurn = pageHistory.at(-1) ?? null;
  const visiblePage = snapshot?.before_turn === beforeTurn ? snapshot : undefined;
  const pageCursor = useRef<{ before: number | null; cursor: string }>();
  const [members, setMembers] = useState<Member[]>([]);
  const [models, setModels] = useState<WorkspaceModel[]>([]);
  const [modelError, setModelError] = useState("");
  const [mode, setMode] = useState<WorkspaceMode>("auto");
  const [question, setQuestion] = useState("");
  const [capabilityDraft, setCapabilityDraft] = useState<{ agentId: number; value: RunCapabilitySelection }>();
  const [member, setMember] = useState<number>();
  const [scope, setScope] = useState<number[]>([]);
  const [consultAll, setConsultAll] = useState(false);
  const [stopping, setStopping] = useState<number>();
  const [sourceTarget, setSourceTarget] = useState<string | undefined>(linkedRun);
  const [excerpt, setExcerpt] = useState<WorkspaceExcerptSelection>();
  const [focusTurn, setFocusTurn] = useState<number>();
  const [content, setContent] = useState("");
  const [files, setFiles] = useState<ChatFile[]>([]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [membersError, setMembersError] = useState("");
  const [revision, refresh] = useState(0);
  const [retry, setRetry] = useState<WorkspaceDispatchInput>();
  const [editing, setEditing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [title, setTitle] = useState("");
  const [mutating, setMutating] = useState(false);
  const [expanded, setExpanded] = useState<number[]>(() => linkedTurn ? [linkedTurn] : []);
  const [observations, setObservations] = useState<Record<string, WorkspaceRunObservation>>({});
  const runObservations = useRef(observations);
  const scroll = useRef<HTMLDivElement>(null);
  const messages = useRef<HTMLDivElement>(null);
  const follow = useRef(!linkedTurn);
  useEffect(() => {
    if (!messages.current) return;
    const observer = new ResizeObserver(() => {
      if (follow.current) scrollToConversationEnd(scroll.current);
    });
    observer.observe(messages.current);
    return () => observer.disconnect();
  }, []);
  const reportState = useCallback((runId: string, state: string) => {
    setSnapshot(previous => {
      const turn = previous?.turns.find(item => item.run_id === runId);
      if (!previous || !turn || turn.state === state || terminalRunStates.has(turn.state)) return previous;
      return { ...previous, turns: previous.turns.map(item => item === turn ? { ...item, state } : item) };
    });
  }, []);
  const active = useRef(false);
  const submitting = useRef(false);
  const changing = useRef(false);
  const path = `/workspace/threads/${encodeURIComponent(id)}`;

  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    if (mode === "auto") return;
    request<Member[]>("/workspace/agents", { signal: controller.signal }).then(items => {
      if (!controller.signal.aborted) { setMembers(items); setMembersError(""); }
    }).catch(e => { if (!controller.signal.aborted) setMembersError(failureText(e)); });
    return () => controller.abort();
  }, [revision, mode]);

  useEffect(() => {
    if (mode === "manual") return;
    const controller = new AbortController();
    request<WorkspaceModel[]>("/workspace/models", { signal: controller.signal }).then(items => {
      if (!controller.signal.aborted) { setModels(items); setModelError(""); }
    }).catch(e => { if (!controller.signal.aborted) setModelError(failureText(e)); });
    return () => controller.abort();
  }, [revision, mode]);

  useEffect(() => {
    const query = new URLSearchParams({ limit: "20", include_process: "true" });
    if (beforeTurn !== null) query.set("before_turn", String(beforeTurn));
    for (const turn of expanded.slice(-50)) query.append("process_turn", String(turn));
    const connection = pollVisible(async signal => {
      try {
        const saved = pageCursor.current;
        const cursor = saved?.before === beforeTurn ? saved.cursor : undefined;
        await readWorkspaceStream<Snapshot>(`${path}/stream?${query}`, cursor, signal, {
          onOpen: () => setLoadError(""),
          onSnapshot: next => {
            const visible = new Set(next.turns.map(turn => turn.run_id));
            const previous = runObservations.current;
            const current = Object.fromEntries(Object.entries(previous).filter(([runId]) => visible.has(runId)));
            if (Object.keys(current).length !== Object.keys(previous).length) {
              runObservations.current = current;
              setObservations(current);
            }
            pageCursor.current = { before: beforeTurn, cursor: next.cursor };
            setSnapshot(old => old && old.version > next.version ? old : next);
          },
          onRun: update => {
            const previous = runObservations.current[update.run_id];
            let process = previous?.process ?? emptyProcess();
            for (const frame of update.frames) process = reduceProcess(process, frame);
            const run = update.run && previous?.run ? mergeRunSnapshot(previous.run, update.run) : update.run ?? previous?.run;
            const resourceSequence = Math.max(update.resource_sequence, previous?.resourceSequence ?? 0);
            const approvalRevision = update.approval_revision;
            if (previous && process === previous.process && run === previous.run
                && resourceSequence === previous.resourceSequence && approvalRevision === previous.approvalRevision) return;
            const next = { ...runObservations.current, [update.run_id]: { process, run, resourceSequence, approvalRevision } };
            runObservations.current = next;
            setObservations(next);
          },
        });
      } catch (e) {
        if (!signal.aborted) {
          setLoadError(failureText(e));
          if (e instanceof ApiError && [401, 403, 404].includes(e.status)) {
            pageCursor.current = undefined;
            runObservations.current = {};
            setObservations(runObservations.current);
            setSnapshot(undefined);
            if (e.status !== 401) connection.stop();
          }
        }
      }
    }, 1000);
    return connection.stop;
  }, [path, beforeTurn, expanded]);

  const running = snapshot && (snapshot.active_turn != null || snapshot.turns.some(turn => !terminalRunStates.has(turn.state))
    || Object.values(snapshot.coordination).some(item => item.state === "pending"));
  const chosen = members.find(item => item.id === member);
  const ready = snapshot && !snapshot.archived && content.trim() && files.every(file => file.state === "ready");
  const composerDisabled = sending || mutating || Boolean(retry);
  const grouped = new Map<number, Turn[]>();
  for (const turn of visiblePage?.turns ?? []) {
    const group = grouped.get(turn.turn) ?? [];
    group.push(turn);
    grouped.set(turn.turn, group);
  }
  for (const number of Object.keys(visiblePage?.coordination ?? {})) {
    if (!grouped.has(Number(number))) grouped.set(Number(number), []);
  }
  const groups = [...grouped].sort(([left], [right]) => left - right);
  const latestTurn = groups.at(-1)?.[0];

  useEffect(() => {
    if (!sourceTarget) return;
    const element = document.getElementById(`workspace-run-${sourceTarget}`);
    if (!element) return;
    element.scrollIntoView({ block: "start" });
    setSourceTarget(undefined);
  }, [sourceTarget, visiblePage]);

  useEffect(() => {
    if (focusTurn === undefined) return;
    const element = document.getElementById(`workspace-round-${id}-${focusTurn}`);
    if (!element) return;
    element.scrollIntoView({ block: "start" });
    setFocusTurn(undefined);
  }, [focusTurn, id, visiblePage]);

  function showSource(source: SummarySource, reference?: WorkspaceExcerpt) {
    follow.current = false;
    if (!visiblePage?.page_turns.includes(source.turn)) setPageHistory([source.turn + 1]);
    setExpanded(items => items.includes(source.turn) ? items : [...items, source.turn]);
    setExcerpt(reference && { ...reference, dismiss: () => setExcerpt(undefined) });
    setSourceTarget(reference ? undefined : source.run_id);
  }

  async function stopTurn(turn: number) {
    setStopping(turn);
    try {
      await request(`${path}/turns/${turn}/cancel`, { method: "POST" });
      refresh(value => value + 1);
    } catch (e) {
      message.error(failureText(e));
    } finally {
      setStopping(undefined);
    }
  }

  async function changeThread(changes?: { title?: string; archived?: boolean; model_id?: number }) {
    if (!snapshot || submitting.current || changing.current) return;
    changing.current = true;
    setMutating(true);
    try {
      if (changes) {
        const next = await request<Thread>(path, {
          method: "PUT", body: JSON.stringify({ ...changes, expected_version: snapshot.version }),
        });
        if (!active.current) return;
        setSnapshot(current => current && current.version <= next.version ? { ...current, ...next } : current);
        setRetry(undefined);
        setEditing(false);
        onChanged(changes.archived);
      } else {
        await request(`${path}?expected_version=${snapshot.version}`, { method: "DELETE" });
        if (active.current) onChanged(undefined, true);
      }
    } catch (e) {
      if (active.current) {
        message.error(failureText(e));
        refresh(value => value + 1);
      }
    } finally {
      changing.current = false;
      if (active.current) setMutating(false);
    }
  }

  async function send(resumeTurn?: number) {
    if (!snapshot || snapshot.archived || submitting.current || changing.current
        || (resumeTurn === undefined && !ready && !retry)) return;
    const explicitResume = resumeTurn !== undefined;
    const input: WorkspaceDispatchInput = retry ?? {
      mode: explicitResume ? "auto" : mode,
      request_id: createClientId(),
      expected_version: snapshot.version,
      message: explicitResume ? "继续执行" : content.trim(),
      resume_turn: resumeTurn,
      ...(!explicitResume && mode === "manual" ? {
        agent_id: chosen?.id,
        ...(capabilityDraft?.agentId === chosen?.id ? capabilityDraft?.value : {}),
      } : {}),
      ...(!explicitResume && mode === "collaborate" ? { member_ids: scope, consult_all: consultAll } : {}),
      artifact_ids: explicitResume ? [] : files.flatMap(item => item.artifact ? [item.artifact.id] : []),
      context_artifact_ids: explicitResume ? [] : files.flatMap(item => item.context && item.artifact ? [item.artifact.id] : []),
    };
    submitting.current = true;
    setSending(true);
    follow.current = true;
    setError("");
    setQuestion("");
    try {
      const result = await request<WorkspaceDispatchResult>(`${path}/dispatch`, { method: "POST", body: JSON.stringify(input) });
      if (!active.current) return;
      setQuestion(result.question || result.notice || "");
      if (result.question) { setRetry(undefined); return; }
      if (result.focus_turn !== undefined) {
        const turn = result.focus_turn;
        follow.current = false;
        setExpanded(items => items.includes(turn) ? items : [...items, turn]);
        setFocusTurn(turn);
      }
      setRetry(undefined);
      setPageHistory([]);
      if (input.resume_turn === undefined) {
        setContent("");
        setFiles([]);
        setCapabilityDraft(undefined);
      }
      onChanged();
      refresh(value => value + 1);
    } catch (e) {
      if (active.current) {
        setError(failureText(e));
        setRetry(e instanceof ApiError && e.status >= 400 && e.status < 500 ? undefined : input);
        refresh(value => value + 1);
      }
    } finally {
      submitting.current = false;
      if (active.current) setSending(false);
    }
  }

  return <section className="sessions-main workspace-thread" aria-label="主对话">
    <header className="sessions-current-header">
      <Link to="/chat" aria-label="返回主对话列表"><ArrowLeft size={18} /></Link>
      <strong>{snapshot?.title || "主对话"}</strong>
      {snapshot?.archived && <Tag>已归档</Tag>}
      {snapshot && <Link className="sessions-history-link" aria-label="执行历史" title="执行历史" to={workspaceHistoryHref(id, snapshot.archived)}><History size={17} aria-hidden /></Link>}
      {snapshot && <Dropdown trigger={["click"]} menu={{ items: [
        { key: "rename", label: "重命名", icon: <Pencil size={15} />, onClick: () => { setTitle(snapshot.title); setEditing(true); } },
        { key: "archive", label: snapshot.archived ? "恢复" : "归档", icon: snapshot.archived ? <RotateCcw size={15} /> : <Archive size={15} />,
          disabled: Boolean(running), onClick: () => void changeThread({ archived: !snapshot.archived }) },
        { key: "delete", label: "删除", icon: <Trash2 size={15} />, danger: true, disabled: Boolean(running), onClick: () => setConfirmDelete(true) },
      ] }}><Button type="text" className="workspace-thread-menu" aria-label="管理主对话" icon={<MoreHorizontal size={18} />} disabled={mutating || sending} /></Dropdown>}
    </header>
    {loadError && <Alert showIcon type="error" message={loadError} action={<Button onClick={() => refresh(n => n + 1)}>重试</Button>} />}
    <div className="workspace-turns" ref={scroll} onScroll={event => {
      follow.current = isNearConversationEnd(event.currentTarget);
    }}><div ref={messages}>
      {(beforeTurn !== null || visiblePage?.next_before != null) && <Space>
        {beforeTurn !== null && <Button onClick={() => { follow.current = false; setPageHistory(items => items.slice(0, -1)); }}>较新轮次</Button>}
        {visiblePage?.next_before != null && <Button onClick={() => {
          follow.current = false;
          const next = visiblePage.next_before;
          if (next !== null) setPageHistory(items => [...items, next]);
        }}>较早轮次</Button>}
      </Space>}
      {!visiblePage && !loadError && <Spin />}
      {visiblePage && !groups.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={beforeTurn === null ? "描述你想完成的任务" : "此页没有可查看的轮次"} />}
      {groups.map(([number, turns]) => {
        const first = turns[0];
        const coordination = snapshot?.coordination[number];
        const workflow = snapshot?.workflows?.[number];
        const summary = coordination?.summary;
        const references = summary?.excerpt_refs ?? [];
        const quoteOffsets = summary && excerptQuoteOffsets(summary.answer, summary.sources, references);
        const routing = snapshot?.routing?.[number];
        const routingLabel = routing && routingLabels[routing.reason_type];
        const catalog = coordination?.catalog;
        const followup = coordination?.followup;
        const turnMode = coordination?.mode ?? first?.mode;
        const turnMessage = coordination?.message ?? first?.message;
        const resumed = snapshot?.resumed_from?.[number];
        const round = snapshot?.round_numbers?.[number];
        const resumedRound = resumed === undefined ? undefined : snapshot?.round_numbers?.[resumed];
        const canContinue = snapshot?.continuable_turns?.includes(number) && !snapshot.archived && !running;
        const uncovered = snapshot?.uncovered?.[number];
        const busy = coordination?.state === "pending" || turns.some(turn => !terminalRunStates.has(turn.state));
        const pendingApprovals = turns.filter(turn => turn.state === "waiting_for_approval").length;
        const allWaiting = busy && turns.every(turn => terminalRunStates.has(turn.state)
          || turn.state === "waiting_for_approval" || turn.waiting_for_predecessor) && pendingApprovals > 0;
        const orderedTurns = turns.some(turn => turn.step != null)
          ? [...turns].sort((a, b) => (a.step ?? Infinity) - (b.step ?? Infinity)) : turns;
        const completedSteps = workflow ? turns.filter(turn => turn.state === "completed").length : 0;
        const workflowOutcome = workflow && (completedSteps === workflow.steps ? "已完成" : completedSteps ? "部分完成" : "未完成");
        const roundStatus = allWaiting ? "等待你处理" : busy ? (turns.every(turn => terminalRunStates.has(turn.state)) ? "正在整理本轮结果" : "处理中")
          : workflowOutcome || (coordination?.state === "cancelled" ? "本轮已停止" : summary?.missing.length && summary.sources.length ? "部分完成"
            : turns.some(turn => turn.state === "completed") ? "已完成" : "未完成");
        const latest = number === latestTurn;
        const open = latest || expanded.includes(number);
        const panelId = `workspace-turn-${id}-${number}`;
        return <article key={number} id={`workspace-round-${id}-${number}`} aria-label={round === undefined ? "工作区轮次" : `第 ${round} 轮`}>
          {turnMode ? <div className="workspace-request">
            <small>{round !== undefined && `第 ${round} 轮 · `}{workflow ? <Link to={"/workflows/" + workflow.id}>{workflow.name} · v{workflow.version}</Link> : modeLabels[turnMode]}
              {first?.step != null && " · 依次执行"}
              {resumedRound !== undefined && ` · 接续第 ${resumedRound} 轮`}</small>
            {routingLabel && <Tooltip title={routing.reason}><Tag className="workspace-routing-label" tabIndex={0}>{routingLabel}</Tag></Tooltip>}
            <p>{turnMessage}</p>
          </div> : round !== undefined && <small className="trace-muted">第 {round} 轮</small>}
          {!latest && <button type="button" aria-expanded={open} aria-controls={panelId} className="workspace-turn-toggle"
            onClick={() => setExpanded(items => open ? items.filter(value => value !== number) : [...items, number])}>
            <span className="workspace-turn-toggle-label">{open ? <ChevronDown size={18} /> : <ChevronRight size={18} />}{open ? "收起本轮" : "展开本轮"}</span>
            <span className="workspace-turn-summary">{catalog ? `Agent 目录 · ${catalog.length} 个`
              : turnMode ? [...new Set(turns.map(turn => turn.name))].join("、") : first?.title}</span>
            {!open && !catalog && <span className="workspace-turn-state">{roundStatus}</span>}
          </button>}
          <div id={panelId} hidden={!open}>
            {open && <>
              {!catalog && (busy || coordination || workflow || turns.length > 1 || canContinue) && <div className="workspace-round-controls">
                <span role="status">{roundStatus}{workflow && ` · ${completedSteps} / ${workflow.steps} 步`}
                  {pendingApprovals > 0 && ` · ${pendingApprovals} 项待审批`}
                </span>
                {busy && <Button size="small" danger disabled={stopping !== undefined} loading={stopping === number} onClick={() => void stopTurn(number)}>停止本轮</Button>}
                {canContinue && <Button size="small" disabled={composerDisabled} onClick={() => void send(number)}>继续执行</Button>}
              </div>}
              {catalog && <section className="workspace-round-result" aria-label="Agent 目录">
                <strong>你有权限的 Agent（{catalog.length} 个）</strong>
                {catalog.length ? <ul>{catalog.map(agent => <li key={agent.id}>
                  <strong>{agent.name}</strong> <small>#{agent.id}</small> {!agent.enabled && <Tag>已停用</Tag>}
                  {agent.description && <span> · {agent.description}</span>}
                </li>)}</ul> : <p>当前没有可查看的 Agent。</p>}
              </section>}
              {!!uncovered?.length && <Alert type="warning" showIcon message={`缺少可处理的阶段：${uncovered.join("、")}`} />}
              {followup && <div className="workspace-round-result">
                <strong>成员补证</strong>
                <p>{turns.find(turn => turn.agent_id === followup.requester_agent_id)?.name} → {turns.find(turn => turn.agent_id === followup.target_agent_id)?.name}</p>
                <p>{followup.question}</p>
                {followup.reason && <p>{followup.reason}</p>}
              </div>}
              {orderedTurns.map(turn => <div key={turn.run_id} id={`workspace-run-${turn.run_id}`} className="workspace-run">
                <Link className="session-trace-link" to={workspaceRunHref(turn.run_id, id, turn.turn)}>查看执行追踪</Link>
                {turn.agent_id !== null && turn.session_id ? <>
                  <h3>{turn.step != null && !turn.title.startsWith("补证：") && !turn.title.startsWith("复核：") && `${turn.step}. `}
                    {turn.name}{turn.mode && <small> · {turn.title}</small>}</h3>
                  {turn.state === "queued" && turn.waiting_for_predecessor ? <p className="workspace-step-status">等待前序步骤完成</p>
                    : turn.failure_code === "workspace_dependency_failed" ? <p className="workspace-step-status">前序步骤未成功，本步骤已跳过</p>
                    : <Sessions task={{ agentId: turn.agent_id, sessionId: turn.session_id, workspacePath: path,
                      observation: observations[turn.run_id], onState: reportState,
                      excerpt: excerpt?.source_id === turn.run_id ? excerpt : undefined }} />}
                </> : <WorkspaceModelReply runId={turn.run_id} path={path} modelName={turn.name} state={turn.state}
                  observation={observations[turn.run_id]} onState={reportState} excerpt={excerpt?.source_id === turn.run_id ? excerpt : undefined} />}
              </div>)}
              {summary && <section className="workspace-round-result" aria-label="本轮汇总">
                <strong>本轮汇总</strong>
                {summary.summary_status === "failed" && <Alert type="warning" showIcon message="成员摘录未生成" />}
                {!!summary.rejected_excerpts && <Alert type="warning" showIcon
                  message={`已剔除 ${new Intl.NumberFormat("zh-CN").format(summary.rejected_excerpts)} 条无法核实的摘录，可查看下方各成员原答。`} />}
                {summary.answer ? <MessageContent text={summary.answer} quoteAction={quoteOffsets?.size ? offset => {
                  const ref = quoteOffsets.get(offset);
                  const source = ref && summary.sources.find(item => item.run_id === ref.source_id);
                  return source && <Button type="link" onClick={() => showSource(source, ref)} aria-label={`定位${source.name}的摘录`}>定位原文</Button>;
                } : undefined} /> : summary.sources.length > 0 && <p>可查看各成员已交付的结果。</p>}
                {summary.sources.length > 0 && <ul>{summary.sources.map((source, sourceIndex) => <li key={source.run_id}>
                  <Button type="link" onClick={() => showSource(source)}>
                    [{sourceIndex + 1}] {source.name}{source.turn !== number && ` · 历史交付`}{source.task && ` · ${source.task}`}
                  </Button>
                  {!quoteOffsets?.size && references.filter(ref => ref.source_id === source.run_id).map((ref, index) =>
                    <Button key={`${ref.start}:${ref.end}`} className="workspace-excerpt-link" type="link" onClick={() => showSource(source, ref)}
                      aria-label={`定位${source.name}的摘录 ${index + 1}`}>定位摘录 {index + 1}</Button>)}
                </li>)}</ul>}
                {summary.missing.length > 0 && <div><strong>未取得的结果</strong><ul>{summary.missing.map(source =>
                  <li key={source.run_id}>{source.name} · {source.task}</li>)}</ul></div>}
              </section>}
            </>}
          </div>
        </article>;
      })}
    </div></div>
    {snapshot?.archived ? <footer className="sessions-composer workspace-archived-footer"><span>此对话已归档</span>
      <Button icon={<RotateCcw size={15} />} loading={mutating} onClick={() => void changeThread({ archived: false })}>恢复对话</Button>
    </footer> : <div className="sessions-composer">
      {mode !== "auto" && membersError && <Alert type="error" message={membersError} action={<Button onClick={() => refresh(n => n + 1)}>重试</Button>} />}
      {error && <Alert type="error" message={error} />}
      {question && <Alert type="info" showIcon message={question} />}
      {mode !== "manual" && modelError && <Alert type="warning" message={modelError} action={<Button onClick={() => refresh(n => n + 1)}>重试</Button>} />}
      <div className="workspace-composer-tools">
        <Select aria-label="Agent 协同模式" value={mode} disabled={composerDisabled}
          onChange={value => { setMode(value); setQuestion(""); setError(""); }} options={Object.entries(modeLabels).map(([value, label]) => ({ value, label }))} />
        {mode === "manual" && <Select aria-label="指定 Agent" placeholder="指定 Agent" value={chosen?.id} showSearch optionFilterProp="label"
        disabled={composerDisabled} onChange={setMember} notFoundContent="没有可用 Agent"
        options={members.map(item => ({ value: item.id, label: `${item.name} · #${item.id}`, title: item.description || item.name }))} />}
        {mode === "collaborate" && <>
          <Select aria-label="协作范围" placeholder="全部可用 Agent" placement="topLeft" mode="multiple" value={scope}
            disabled={composerDisabled} optionFilterProp="label" onChange={values => { setScope(values); if (values.length < 2) setConsultAll(false); }}
            options={members.map(item => ({ value: item.id, label: `${item.name} · #${item.id}` }))} />
          {scope.length >= 2 && <Checkbox checked={consultAll} disabled={composerDisabled} onChange={event => setConsultAll(event.target.checked)}>同题征询</Checkbox>}
        </>}
        {mode !== "manual" && <Tooltip title="用于语义分派、普通对话和协作汇总">
          <ModelSelector aria-label={mode === "auto" ? "普通对话模型" : "协作模型"} popupMatchSelectWidth={false} missingLabel="暂不可用"
            placeholder={mode === "auto" ? "普通对话模型" : "协作模型"} loading={mutating} disabled={!snapshot || composerDisabled || Boolean(running) || !models.length}
            value={snapshot?.model_id ?? models[0]?.id} onChange={value => void changeThread({ model_id: value })}
            options={models.map(model => ({ value: model.id,
              label: `${model.display_name} · ${model.provider_name}${model.verified_capabilities.includes("tools") ? "" : " · 仅文本"}` }))} />
        </Tooltip>}
        {mode === "manual" && chosen && <RunCapabilityPicker key={chosen.id} agentId={chosen.id}
          disabled={composerDisabled || Boolean(retry)} value={capabilityDraft?.agentId === chosen.id ? capabilityDraft.value : {}}
          onChange={value => setCapabilityDraft({ agentId: chosen.id, value })} />}
        <ChatAttachments items={files} onChange={setFiles} disabled={composerDisabled} /></div>
      <ConversationInput aria-label="任务内容" value={content} onChange={e => setContent(e.target.value)} autoSize={{ minRows: 2, maxRows: 5 }}
        disabled={composerDisabled} placeholder="描述任务、提供数据，或直接提问" canSubmit={Boolean(ready)} onSubmit={() => void send()} />
      <div className="sessions-composer-footer"><span>{running ? "当前任务进行中" : sending && mode !== "manual" ? "正在按任务匹配成员…" : mode === "manual" ? "由指定成员处理" : "按任务内容匹配成员"}</span><Space>
        {retry && <Button onClick={() => setRetry(undefined)} disabled={sending}>编辑任务</Button>}
        <Button type="primary" loading={sending} disabled={mutating || (!ready && !retry)} icon={<SendHorizontal size={16} />} onClick={() => void send()}>{retry ? "重试提交" : "发送"}</Button>
      </Space></div>
    </div>}
    <Modal title="重命名主对话" open={editing} cancelText="取消" okText="保存" onCancel={() => { if (!mutating) setEditing(false); }}
      onOk={() => void changeThread({ title: title.trim() })} okButtonProps={{ loading: mutating, disabled: !title.trim() }}>
      <Input aria-label="主对话名称" maxLength={128} value={title} onChange={event => setTitle(event.target.value)}
        onPressEnter={() => { if (title.trim()) void changeThread({ title: title.trim() }); }} />
    </Modal>
    <Modal title={`删除「${snapshot?.title ?? "主对话"}」？`} open={confirmDelete} cancelText="取消" okText="删除"
      onCancel={() => { if (!mutating) setConfirmDelete(false); }} onOk={() => void changeThread()}
      okButtonProps={{ danger: true, loading: mutating }}>删除后无法从工作区恢复此对话。</Modal>
  </section>;
}

export default function WorkspaceChat() {
  const { threadId } = useParams();
  const navigate = useNavigate();
  const [directory, setDirectory] = useState<DirectoryPage>();
  const [loadingDirectory, setLoadingDirectory] = useState(true);
  const [archived, setArchived] = useState(false);
  const [directoryHistory, setDirectoryHistory] = useState<DirectoryCursor[]>([]);
  const before = directoryHistory.at(-1);
  const [revision, refresh] = useState(0);
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const creatingId = useRef<string>();
  const busy = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({ keyset: "true", archived: String(archived) });
    if (before) {
      query.set("before_updated_at", before.updated_at);
      query.set("before_id", before.id);
    }
    setLoadingDirectory(true);
    setError("");
    request<DirectoryPage>(`/workspace/threads?${query}`, { signal: controller.signal }).then(page => {
      if (!controller.signal.aborted) setDirectory(page);
    }).catch(e => { if (!controller.signal.aborted) setError(failureText(e)); })
      .finally(() => { if (!controller.signal.aborted) setLoadingDirectory(false); });
    return () => controller.abort();
  }, [before, revision, threadId, archived]);

  function resetDirectory() {
    setDirectory(undefined);
    setLoadingDirectory(true);
    setDirectoryHistory([]);
  }

  async function create() {
    if (busy.current) return;
    busy.current = true;
    setCreating(true);
    creatingId.current ??= createClientId();
    try {
      const result = await request<Thread>("/workspace/threads", { method: "POST", body: JSON.stringify({ id: creatingId.current }) });
      creatingId.current = undefined;
      resetDirectory();
      setArchived(false);
      refresh(n => n + 1);
      navigate(`/chat/${result.id}`);
    } catch (e) { setError(failureText(e)); }
    finally { busy.current = false; setCreating(false); }
  }

  return <div className="workspace sessions-page"><div className={`sessions-surface ${threadId ? "sessions-has-selection" : ""}`}>
    <aside className="sessions-rail" aria-label="主对话列表">
      <div className="sessions-rail-top"><strong>工作区对话</strong><Button icon={<Plus size={16} />} onClick={() => void create()} loading={creating}>新建对话</Button></div>
      <Tabs activeKey={archived ? "archived" : "active"} items={[{ key: "active", label: "进行中" }, { key: "archived", label: "已归档" }]}
        onChange={key => { resetDirectory(); setArchived(key === "archived"); }} />
      {error && <Alert type="error" message={error} action={<Button onClick={() => refresh(n => n + 1)}>重试</Button>} />}
      <div className="sessions-list" aria-busy={loadingDirectory}>
        {loadingDirectory && !directory && <Spin />}
        {directory?.items.map(item => <Link key={item.id} className={`sessions-list-open ${item.id === threadId ? "sessions-list-row-active" : ""}`}
        to={`/chat/${item.id}`}><MessageSquareText size={16} /><span><strong>{item.title}</strong></span></Link>)}
        {!loadingDirectory && !directory?.items.length && !error && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={archived ? "暂无已归档的对话" : "暂无进行中的对话"} />}
      </div>
      {(before || directory?.next_before) && <Space>
        <Button disabled={loadingDirectory || !before} onClick={() => {
          setLoadingDirectory(true);
          setDirectory(undefined);
          setDirectoryHistory(history => history.slice(0, -1));
        }}>上一页</Button>
        <Button disabled={loadingDirectory || !directory?.next_before} onClick={() => {
          const next = directory?.next_before;
          if (!next) return;
          setLoadingDirectory(true);
          setDirectory(undefined);
          setDirectoryHistory(history => [...history, next]);
        }}>下一页</Button>
      </Space>}
    </aside>
    {threadId ? <Conversation key={threadId} id={threadId} onChanged={(nextArchived, deleted) => {
      resetDirectory();
      if (nextArchived !== undefined) setArchived(nextArchived);
      if (deleted) navigate("/chat");
      refresh(n => n + 1);
    }} /> : <div className="sessions-placeholder"><Empty description="选择或新建主对话" /></div>}
  </div></div>;
}
