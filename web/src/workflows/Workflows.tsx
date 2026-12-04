import { useCallback } from "react";
import { Button, Skeleton, Tag } from "antd";
import { ArrowUpRight, Plus } from "lucide-react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { PageHeader, ResourceEmpty } from "../components/ResourcePage";
import { useResourceQuery } from "../hooks/useResourceQuery";
import { LoadError } from "../runs/SessionDirectory";
import { positiveInteger, traceTime } from "../runs/run-view";
import WorkflowEditor from "./WorkflowEditor";
import { getWorkflow, listWorkflows } from "./workflow-api";
import "../styles/run-trace.css";
import "../styles/workflows.css";

function WorkflowDirectory() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const before = positiveInteger(params.get("before"));
  const load = useCallback(() => listWorkflows(before), [before]);
  const { data, error, loading, refresh } = useResourceQuery(load, null);

  return <>
    <PageHeader title="Workflow" actions={
      <Button type="primary" icon={<Plus size={16} />} onClick={() => navigate("/workflows/new")}>新建 Workflow</Button>
    } />
    <section className="history-results" aria-label="我的 Workflow">
      {error ? <LoadError error={error} retry={refresh} /> : loading ? <Skeleton active />
        : !data?.items.length ? <ResourceEmpty description={before ? "没有更早的 Workflow" : "暂无 Workflow"} />
        : <ul className="history-run-list">{data.items.map(row => <li key={row.id}>
          <Link to={"/workflows/" + row.id} state={{ directorySearch: before ? "?before=" + before : "" }}>
            <div><strong>{row.name}</strong><small>{row.step_count} 步 · {traceTime(row.updated_at)}</small></div>
            <Tag color={row.published_version ? "success" : "default"}>
              {row.published_version ? "已发布 v" + row.published_version : "草稿"}
            </Tag>
            <ArrowUpRight size={16} aria-hidden />
          </Link>
        </li>)}</ul>}
      {!error && !loading && <div className="history-pager">
        {before && <Button onClick={() => setParams({})}>最新 Workflow</Button>}
        {data?.next_before != null && <Button onClick={() => setParams({ before: String(data.next_before) })}>更早的 Workflow</Button>}
      </div>}
    </section>
  </>;
}

function SavedWorkflow({ id }: { id: number }) {
  const load = useCallback(() => getWorkflow(id), [id]);
  const { data, error, loading, refresh } = useResourceQuery(load, null);
  if (error) return <><PageHeader title="Workflow" /><LoadError error={error} retry={refresh} /></>;
  if (loading || !data) return <Skeleton active />;
  return <WorkflowEditor initial={data} />;
}

export default function Workflows({ create = false }: { create?: boolean }) {
  const { workflowId } = useParams();
  const id = positiveInteger(workflowId ?? null);
  return <div className="workspace trace-page workflow-page">
    {create ? <WorkflowEditor initial={null} /> : id ? <SavedWorkflow key={id} id={id} /> : workflowId
      ? <><PageHeader title="Workflow" /><ResourceEmpty description="Workflow 不存在"><Link to="/workflows">返回目录</Link></ResourceEmpty></>
      : <WorkflowDirectory />}
  </div>;
}
