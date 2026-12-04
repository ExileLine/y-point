import { useCallback, useState, type ReactNode } from "react";
import { Button, Select, Skeleton } from "antd";
import { ArrowUpRight, Bot, Plus } from "lucide-react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { getSessionMetrics, listSessionRuns } from "./api";
import { EnabledStatus, PageHeader, ResourceEmpty } from "./components/ResourcePage";
import { useResourceQuery } from "./hooks/useResourceQuery";
import RunStatus from "./runs/RunStatus";
import { PlatformRunList } from "./runs/PlatformHistory";
import { listPlatformRuns, platformWindows, type PlatformWindow } from "./runs/platform-api";
import { LoadError, SessionDirectory, useRunAgentDirectory, type Update } from "./runs/SessionDirectory";
import { positiveInteger, runHref, sessionHref, traceTime } from "./runs/run-view";
import "./styles/run-trace.css";
import "./styles/overview.css";

const number = new Intl.NumberFormat("zh-CN");
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 });
const sampleStates = new Set(["completed", "failed", "timed_out"]);

function Metric({ label, children, detail }: { label: string; children: ReactNode; detail?: ReactNode }) {
  return <div className="overview-metric">
    <dt>{label}</dt><dd>{children}</dd>
    {detail && <dd className="overview-note">{detail}</dd>}
  </div>;
}

function AgentOverview({ directory }: { directory: ReturnType<typeof useRunAgentDirectory> }) {
  const { recentOwned: owned, sharedAgents: shared } = directory;
  return <section className="overview-panel" aria-labelledby="overview-agents">
    <header className="overview-section-heading">
      <h2 id="overview-agents">Agent</h2>
      <Link className="trace-link" to="/agents">管理 Agent <ArrowUpRight size={14} aria-hidden /></Link>
    </header>
    <dl className="overview-metrics">
      <Metric label="我创建的 Agent">{owned.loadedAt && !owned.error ? number.format(owned.data.total) : "—"}</Metric>
      <Metric label="共享给我">{shared.loadedAt && !shared.error ? number.format(shared.data.length) : "—"}</Metric>
    </dl>
    {shared.error && <LoadError error="共享 Agent 暂时无法加载" retry={shared.refresh} />}
    <h3 className="overview-list-title">最近创建的 Agent</h3>
    {owned.error ? <LoadError error="自有 Agent 暂时无法加载" retry={owned.refresh} />
      : owned.loading ? <Skeleton active paragraph={{ rows: 3 }} />
      : !owned.data.items.length ? <ResourceEmpty description="还没有创建 Agent">
        <Link className="trace-link" to="/agents/new">创建 Agent</Link>
      </ResourceEmpty>
      : <ul className="history-run-list" aria-label="最近创建的 Agent">{owned.data.items.slice(0, 5).map(agent =>
        <li key={agent.id}><Link to={`/agents/${agent.id}/studio`}>
          <div className="overview-agent-name"><Bot size={17} aria-hidden /><div>
            <strong>{agent.name}</strong><small>{agent.create_time ? traceTime(agent.create_time) : "创建时间未记录"}</small>
          </div></div>
          <EnabledStatus enabled={agent.enabled} /><ArrowUpRight size={16} aria-hidden />
        </Link></li>
      )}</ul>}
  </section>;
}

function SessionOverview({ agent, session, historySearch }: { agent: number; session: string; historySearch: string }) {
  const fetchRuns = useCallback(() => listSessionRuns(agent, session), [agent, session]);
  const fetchMetrics = useCallback(() => getSessionMetrics(agent, session), [agent, session]);
  const runs = useResourceQuery(fetchRuns, null);
  const metrics = useResourceQuery(fetchMetrics, null);
  const recent = runs.error ? [] : Array.from(new Map(runs.data?.items.map(run => [run.id, run])).values());
  const sample = recent.filter(run => sampleStates.has(run.state));
  const successes = sample.filter(run => run.state === "completed").length;
  const totalTokens = metrics.error ? null : metrics.data?.total_tokens;
  return <>
    <dl className="overview-metrics">
      <Metric label="会话执行次数" detail={metrics.data && !metrics.error ? `${number.format(metrics.data.active_run_count)} 次进行中` : undefined}>
        {metrics.data && !metrics.error ? number.format(metrics.data.run_count) : "—"}
      </Metric>
      <Metric label="已报告 Token" detail={totalTokens === null && !metrics.error ? "暂无用量记录" : undefined}>
        {totalTokens != null ? number.format(totalTokens) : "—"}
      </Metric>
      <Metric label="最近 20 次执行成功率" detail={runs.loadedAt && !runs.error
        ? sample.length ? `${successes} / ${sample.length} 次符合统计条件` : "暂无可计算样本" : undefined}>
        {sample.length ? percent.format(successes / sample.length) : "—"}
      </Metric>
    </dl>
    {metrics.loading && <Skeleton active title={false} paragraph={{ rows: 1 }} />}
    {metrics.error && <LoadError error="会话统计暂时无法加载" retry={metrics.refresh} />}
    <div className="overview-list-heading">
      <h3 className="overview-list-title">此会话最近执行</h3>
      <Link className="trace-link" to={sessionHref(agent, session)}>打开会话</Link>
    </div>
    {runs.error ? <LoadError error="最近执行暂时无法加载" retry={runs.refresh} />
      : runs.loading ? <Skeleton active paragraph={{ rows: 3 }} />
      : !recent.length ? <ResourceEmpty description="此会话暂无运行记录" />
      : <ul className="history-run-list" aria-label="此会话最近执行">{recent.slice(0, 6).map(run =>
        <li key={run.id}><Link to={runHref(run.id)} state={{ historySearch }}>
          <div><code>{run.id}</code><small>{traceTime(run.create_time)} · {run.model_id != null ? "模型 #" + run.model_id : "模型未记录"}</small></div>
          <RunStatus state={run.state} /><ArrowUpRight size={16} aria-hidden />
        </Link></li>
      )}</ul>}
  </>;
}

function PlatformOverview() {
  const [window, setWindow] = useState<PlatformWindow>("24h");
  const load = useCallback(() => listPlatformRuns(window, 5), [window]);
  const { data, error, loading, refresh } = useResourceQuery(load, null);
  const totals = data?.totals;
  const historySearch = "?" + new URLSearchParams({ view: "platform", window, ...data && { through: String(data.through) } });
  return <section className="overview-panel" aria-labelledby="overview-platform">
    <header className="overview-section-heading">
      <h2 id="overview-platform">平台执行</h2>
      <div className="platform-history-filters">
        <Select aria-label="平台统计窗口" value={window} options={platformWindows} onChange={setWindow} />
        <Link className="trace-link" to={"/history" + historySearch}>查看平台历史 <ArrowUpRight size={14} aria-hidden /></Link>
      </div>
    </header>
    {error ? <LoadError error={error} retry={refresh} /> : loading ? <Skeleton active title={false} paragraph={{ rows: 2 }} /> : totals && <>
      <dl className="overview-metrics">
        <Metric label="执行次数">{number.format(totals.runs)}</Metric>
        <Metric label="成功率" detail={totals.eligible ? `${totals.successes} / ${totals.eligible} 次已成功、失败或超时` : "暂无可计算样本"}>
          {totals.eligible ? percent.format(totals.successes / totals.eligible) : "—"}
        </Metric>
        <Metric label="已报告 Token">{totals.reported_tokens != null ? number.format(totals.reported_tokens) : "—"}</Metric>
        {data && <div className="overview-window">
          <dt>统计窗口</dt><dd>{traceTime(data.window_started_at)}<br />至 {traceTime(data.window_ended_at)}</dd>
        </div>}
      </dl>
      {data?.items.length ? <PlatformRunList rows={data.items} historySearch={historySearch} />
        : <ResourceEmpty description="当前窗口暂无执行记录" />}
    </>}
  </section>;
}

export default function Overview({ admin }: { admin: boolean }) {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const directory = useRunAgentDirectory(params, true, true);
  const agent = positiveInteger(params.get("agent"));
  const session = params.get("session");
  const historySearch = params.size ? "?" + params.toString() : "";
  const update: Update = changes => {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value === undefined) next.delete(key);
      else next.set(key, String(value));
    }
    setParams(next);
  };

  return <div className="workspace overview-page">
    <PageHeader title="我的工作区" actions={<Button type="primary" icon={<Plus size={16} />} onClick={() => navigate("/agents/new")}>新建 Agent</Button>} />
    <div className="overview-grid">
      <AgentOverview directory={directory} />
      <div className="overview-run-column">
        <section className="overview-panel" aria-labelledby="overview-runs">
          <header className="overview-section-heading">
            <h2 id="overview-runs">会话运行</h2>
            <Link className="trace-link" to={"/history" + historySearch}>执行历史 <ArrowUpRight size={14} aria-hidden /></Link>
          </header>
          <div className="overview-scope" role="group" aria-label="运行统计范围">
            <SessionDirectory params={params} update={update} directory={directory} showErrors={false} />
          </div>
          {agent && session ? <SessionOverview key={agent + ":" + session} agent={agent} session={session} historySearch={historySearch} /> :
            <p className="overview-note overview-prompt">选择会话后查看执行记录与用量。</p>}
        </section>
        {admin && <PlatformOverview />}
      </div>
    </div>
  </div>;
}
