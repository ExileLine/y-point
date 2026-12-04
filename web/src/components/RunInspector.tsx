import { Button, Empty, Skeleton, Tag } from "antd";
import { X } from "lucide-react";
import { Link } from "react-router-dom";
import type { SessionRun } from "../api";
import type { ProcessState } from "../ag-ui";
import RunActivity, { HistoricalRunActivity } from "./RunActivity";
import RunDiagnosticStatus from "./RunDiagnosticStatus";
import RunMetrics from "./RunMetrics";
import RunToolResults from "./RunToolResults";
import RunKnowledgeEvidence from "../knowledge/RunKnowledgeEvidence";
import { serverTime } from "./chat-format";
import { runHref } from "../runs/run-view";

function dateTime(value: string) {
  const time = serverTime(value);
  return Number.isFinite(time) ? new Date(time).toLocaleString("zh-CN") : "未记录";
}

export default function RunInspector({ run, process, active, status, loading, onClose, traceOrigin }: {
  run: SessionRun | null;
  loading: boolean;
  process?: ProcessState;
  active: boolean;
  status?: string;
  onClose?: () => void;
  traceOrigin?: { sessionOrigin: unknown; sessionSearch: string };
}) {
  return <div className="run-inspector-content">
    {onClose && <header><h2>本轮执行</h2><Button type="text" icon={<X size={17} />} aria-label="关闭本轮执行" onClick={onClose} /></header>}
    {loading ? <section className="run-inspector-section" role="status" aria-label="正在读取执行记录"><Skeleton active /></section> : run ? <>
      <section className="run-inspector-section">
        <Tag>{status}</Tag>
        <dl>
          <dt>Run ID</dt><dd><code>{run.id}</code></dd>
          {run.model_id != null && <><dt>模型</dt><dd>#{run.model_id}</dd></>}
          <dt>提交时间</dt><dd>{dateTime(run.create_time)}</dd>
        </dl>
        <RunDiagnosticStatus run={run} />
        {run.failure_code && <p className="run-inspector-error">{run.failure_code}</p>}
        <Link className="session-trace-link" to={runHref(run.id)} state={traceOrigin}>查看执行追踪</Link>
      </section>
      <section className="run-inspector-section"><h3>运行用量</h3><RunMetrics run={run} active={active} /></section>
      <section className="run-inspector-section"><h3>运行活动</h3>
        {process ? <RunActivity runId={run.id} state={process} active={active} defaultExpanded />
          : active ? <p>正在同步执行活动</p> : <HistoricalRunActivity runId={run.id} defaultOpen />}
      </section>
      <section className="run-inspector-section"><h3>证据与产物</h3>
        <RunKnowledgeEvidence runId={run.id} />
        <RunToolResults runId={run.id} active={active} allArtifacts />
      </section>
    </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="发送消息后，这里会显示本轮执行。" />}
  </div>;
}
