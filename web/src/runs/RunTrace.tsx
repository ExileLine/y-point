import { useCallback, useMemo } from "react";
import { Alert, Button, Drawer, Empty, Skeleton } from "antd";
import { Activity, ArrowLeft, Bot, ChevronRight, Clock3, Cpu, FileText, GitBranch, ListTree, RefreshCw, ShieldCheck, Wrench } from "lucide-react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { request, type SessionRun } from "../api";
import { CopyButton } from "../components/MessageContent";
import { elapsedLabel, serverTime } from "../components/chat-format";
import PageDiagnostic from "../components/RunDiagnosticStatus";
import { PageHeader } from "../components/ResourcePage";
import { useMediaMatch } from "../hooks/useMediaMatch";
import { useResourceQuery } from "../hooks/useResourceQuery";
import { sessionDirectoryParams, usePageLocation } from "../layout/page-location";
import { terminalRunStates } from "../run-diagnostics";
import RunStatus from "./RunStatus";
import RunTraceDetails from "./RunTraceDetails";
import { callLabels, callStates, historyReturnHref, positiveInteger, runHref, sessionHref, traceTime, workspaceRunHref, workspaceSourceHref, type TraceNode, type WorkspaceRunPage } from "./run-view";
import { useRunTrace } from "./useRunTrace";
import "../styles/sessions.css";
import "../styles/run-trace.css";

const icons = { run: Activity, model: Cpu, io: FileText, state: Clock3, attempt: GitBranch, approval: ShieldCheck, call: Wrench };
const summaryNode: TraceNode = { id: "run", label: "运行摘要", type: "run" };
const ioNode: TraceNode = { id: "io", label: "输入、输出与产物", type: "io" };
const modelNode: TraceNode = { id: "model", label: "模型调用", type: "model" };

function TraceTree({ nodes, selected, select }: { nodes: TraceNode[]; selected: string; select: (node: TraceNode) => void }) {
  function row(node: TraceNode) {
    const Icon = icons[node.type];
    return <button type="button" className="trace-node" aria-pressed={selected === node.id} onClick={() => select(node)}>
      <Icon size={15} aria-hidden /><span title={node.label}>{node.label}</span>
    </button>;
  }
  return <nav className="trace-tree trace-pane" aria-label="事件树">
    <h2><ListTree size={16} aria-hidden />事件树</h2>
    {row(summaryNode)}
    <ul className="trace-tree-children">
      {[modelNode, ioNode, ...nodes].map(node => <li key={node.id}>{row(node)}</li>)}
    </ul>
  </nav>;
}

function Timeline({ nodes, selected, select, base, end, loading }: {
  nodes: TraceNode[]; selected: string; select: (node: TraceNode) => void; base: number; end: number; loading: boolean;
}) {
  const percent = (value: number) => Math.max(0, Math.min(100, (value - base) * 100 / (end - base)));
  const hasScale = Number.isFinite(base) && Number.isFinite(end) && end > base;
  return <section className="trace-pane trace-timeline" aria-label="事件时间线">
    <h2><Clock3 size={16} aria-hidden />时间线{hasScale && <small>{elapsedLabel(end - base)}</small>}</h2>
    <div className="trace-compact-links">{[summaryNode, modelNode, ioNode].map(node =>
      <Button size="small" key={node.id} aria-pressed={selected === node.id} onClick={() => select(node)}>{node.label}</Button>)}</div>
    {loading && !nodes.length ? <Skeleton active paragraph={{ rows: 4 }} />
      : !nodes.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未记录公开事件" />
      : <ol className="trace-event-list">{nodes.map(node => {
        const Icon = icons[node.type];
        const duration = node.call?.elapsed_ms;
        const timed = hasScale && node.time != null && Number.isFinite(node.time);
        const left = timed ? percent(node.time!) : 0;
        return <li key={node.id}>
          <button type="button" className="trace-event" aria-pressed={selected === node.id} onClick={() => select(node)}>
            <Icon size={16} aria-hidden />
            <span className="trace-event-name"><strong>{node.label}</strong>
              <small>{node.call ? callLabels[node.call.kind] + " · " + callStates[node.call.status] : traceTime(node.time)}</small></span>
            <span className="trace-chart" aria-hidden="true" data-outcome={node.call?.status}>{timed && <i className={duration != null && duration > 0 ? "trace-duration" : "trace-point"}
              style={{ left: left + "%", width: duration != null && duration > 0 ? Math.max(0, percent(node.time! + duration) - left) + "%" : undefined }} />}</span>
            <span className="trace-event-duration">{duration != null ? elapsedLabel(duration) : node.call ? "耗时未知" : ""}</span>
            <ChevronRight className="trace-event-arrow" size={15} aria-hidden />
          </button>
        </li>;
      })}</ol>}
  </section>;
}

function WorkspaceRelation({ run, thread, turn }: { run: SessionRun; thread: string; turn: number }) {
  const load = useCallback(() => request<WorkspaceRunPage>("/workspace/threads/" + encodeURIComponent(thread) + "?" +
    new URLSearchParams({ limit: "20", before_turn: String(turn + 1) })), [thread, turn]);
  const { data, loading, error, refresh } = useResourceQuery(load, null);
  const match = data?.turns.find(row => row.turn === turn && row.run_id === run.id);
  if (loading) return <Skeleton.Input size="small" active />;
  if (error) return <Alert showIcon type="warning" message="工作区轮次暂时不可读"
    action={<Button size="small" onClick={() => void refresh()}>重试</Button>} />;
  if (!match || !data) return null;
  const members = data.turns.filter(row => row.turn === turn);
  const summary = data.coordination?.[turn]?.summary?.sources ?? [];
  const resumedFrom = data.resumed_from?.[turn];
  const round = data.round_numbers?.[turn];
  const resumedRound = resumedFrom === undefined ? undefined : data.round_numbers?.[resumedFrom];
  const followup = data.coordination?.[turn]?.followup;
  return <section className="trace-relation" aria-label="工作区轮次">
    <header><strong><Bot size={16} aria-hidden />{data.title}{round !== undefined && ` · 第 ${round} 轮`}</strong>
      <Link to={workspaceSourceHref(thread, turn, run.id)}>返回工作区轮次</Link></header>
    {members.length > 1 && <ul>{members.map(row => <li key={row.run_id}>
      {row.run_id === run.id ? <strong>{row.name}</strong> : <Link to={workspaceRunHref(row.run_id, thread, row.turn)}>{row.name}</Link>}
      <RunStatus state={row.state} />
    </li>)}</ul>}
    {resumedRound !== undefined && <p>续自第 {resumedRound} 轮</p>}
    {followup && <p>成员补证 · <Link to={workspaceRunHref(followup.requester_run_id, thread, turn)}>发起补证的 Run</Link></p>}
    {summary.some(source => source.turn !== turn) && <p>历史交付来源 · {summary.filter(source => source.turn !== turn).map(source =>
      <Link key={source.run_id} to={workspaceRunHref(source.run_id, thread, source.turn)}>{source.name}
        {data.round_numbers?.[source.turn] !== undefined && `（第 ${data.round_numbers[source.turn]} 轮）`}</Link>)}</p>}
  </section>;
}

function Trace({ id }: { id: string }) {
  const { run, events, error, detailError, callsError, stream, refresh } = useRunTrace(id);
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const thread = params.get("thread");
  const turn = positiveInteger(params.get("turn"));
  const selected = params.get("node");
  const compact = useMediaMatch("(width < 900px)");
  const requestedNode = [summaryNode, modelNode, ioNode, ...events.nodes].find(item => item.id === selected);
  const node = requestedNode ?? summaryNode;
  const drawerOpen = compact && selected !== null;
  const openedFromTimeline = location.state?.traceDetailFromTimeline === true;
  const copyUrl = new URL(thread && turn ? workspaceRunHref(id, thread, turn) : runHref(id), window.location.origin);
  if (requestedNode) copyUrl.searchParams.set("node", requestedNode.id);
  usePageLocation({ title: "Execution Trace" });
  const end = run && terminalRunStates.has(run.state) && run.diagnostics?.phase === "terminal" ? run.diagnostics.phase_started_at : undefined;
  const baseTime = run ? serverTime(run.create_time) : NaN;
  const scaleEnd = useMemo(() => events.nodes.reduce((maximum, item) => Math.max(maximum,
    Number.isFinite(item.time) ? item.time! + Math.max(0, item.call?.elapsed_ms ?? 0) : -Infinity),
    end ? serverTime(end) : baseTime), [events.nodes, end, baseTime]);

  function select(item: TraceNode) {
    if (item.id === selected) return;
    const next = new URLSearchParams(params);
    next.set("node", item.id);
    setParams(next, { preventScrollReset: true, replace: openedFromTimeline,
      state: { ...location.state, traceDetailFromTimeline: openedFromTimeline || (compact && selected === null) } });
  }

  function closeDrawer() {
    if (openedFromTimeline) {
      navigate(-1);
      return;
    }
    const next = new URLSearchParams(params);
    next.delete("node");
    setParams(next, { replace: true, preventScrollReset: true, state: location.state });
  }

  const returnHistory = historyReturnHref(location.state);
  const sessionSearch = location.state?.sessionSearch;
  let sessionUrl: string | undefined;
  if (run?.agent_id != null && run.session_id) {
    const directory = sessionDirectoryParams(typeof sessionSearch === "string" ? sessionSearch : "");
    directory.set("run", run.id);
    sessionUrl = `${sessionHref(run.agent_id, run.session_id)}?${directory}`;
  }
  const body = run && (selected !== null && !requestedNode && stream === "loading" ? <Skeleton active /> : <>
    {selected !== null && !requestedNode && <Alert showIcon type="warning" message="链接中的事件暂不可用" />}
    <RunTraceDetails key={node.id} node={node} run={run} active={!terminalRunStates.has(run.state)} />
  </>);
  const copyTraceLink = <CopyButton text={copyUrl.href} label="复制追踪链接" />;
  return <div className="workspace trace-page">
    <PageHeader title="Execution Trace" actions={<>
      <Link className="trace-link" to={returnHistory}><ArrowLeft size={15} aria-hidden />执行历史</Link>
      {sessionUrl && <Link className="trace-link" to={sessionUrl} state={location.state?.sessionOrigin}>返回会话</Link>}
      {run && <>{copyTraceLink}<Button icon={<RefreshCw size={15} />} onClick={refresh}>刷新</Button></>}
    </>} />
    {error ? <Alert showIcon type="error" message={error}
      action={<Button size="small" onClick={refresh}>重试</Button>} />
      : !run ? <section className="trace-summary"><Skeleton active paragraph={{ rows: 3 }} /></section>
      : <>
        <section className="trace-summary" aria-label="运行标识">
          <div className="trace-identity"><div className="trace-run-icon"><Activity size={22} aria-hidden /></div>
            <div className="trace-identity-name"><span>Run ID</span><div><code>{run.id}</code><CopyButton text={run.id} label="复制 Run ID" /></div></div>
            <RunStatus state={run.state} />
          </div>
          <dl className="trace-summary-fields">
            <div><dt>Agent ID</dt><dd>{run.agent_id ?? "普通模型对话"}</dd></div>
            <div><dt>会话 ID</dt><dd>{run.session_id ? <code>{run.session_id}</code> : "无独立会话"}</dd></div>
            <div><dt>模型 ID</dt><dd>{run.model_id ?? "未记录"}</dd></div>
            <div><dt>提交时间</dt><dd>{traceTime(run.create_time)}</dd></div>
            <div><dt>执行开始</dt><dd>{traceTime(events.start)}</dd></div>
            <div><dt>执行结束</dt><dd>{traceTime(end)}</dd></div>
            <div><dt>最后更新</dt><dd>{traceTime(run.update_time)}</dd></div>
          </dl>
          <div className="trace-diagnostic"><PageDiagnostic run={run} />{run.failure_code && <code>{run.failure_code}</code>}</div>
        </section>
        {thread && turn && turn < Number.MAX_SAFE_INTEGER && <WorkspaceRelation run={run} thread={thread} turn={turn} />}
        {(detailError || callsError || stream === "retry") && <Alert type="warning" showIcon
          message={detailError || callsError || "事件连接中断，正在重新同步"}
          action={<Button size="small" onClick={refresh}>重新读取</Button>} />}
        <div className="trace-workbench">
          <TraceTree nodes={events.nodes} selected={node.id} select={select} />
          <Timeline nodes={events.nodes} selected={node.id} select={select} base={baseTime} end={scaleEnd} loading={stream === "loading"} />
          {!compact && <aside className="trace-pane trace-detail" aria-label="事件详情">{body}</aside>}
        </div>
        {compact && <Drawer title="事件详情" open={drawerOpen} width="min(100vw, 460px)" onClose={closeDrawer} extra={copyTraceLink} destroyOnHidden>
          {drawerOpen && body}
        </Drawer>}
      </>}
  </div>;
}

export default function RunTrace() {
  const { runId } = useParams();
  return runId && <Trace key={runId} id={runId} />;
}
