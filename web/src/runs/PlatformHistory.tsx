import { useCallback, useEffect } from "react";
import { Button, Empty, Pagination, Select, Skeleton } from "antd";
import { ArrowUpRight, RefreshCw } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { useResourceQuery } from "../hooks/useResourceQuery";
import { LoadError, type Update } from "./SessionDirectory";
import { listPlatformRuns, platformWindows } from "./platform-api";
import RunStatus from "./RunStatus";
import { positiveInteger, runHref, runLabels, traceTime } from "./run-view";

export function PlatformRunList({ rows, historySearch }: {
  rows: Awaited<ReturnType<typeof listPlatformRuns>>["items"]; historySearch: string;
}) {
  return <ul className="history-run-list" aria-label="平台运行记录">{rows.map(row => {
    const body = <>
      <div><code>{row.id}</code><small>{traceTime(row.create_time)}</small></div>
      <RunStatus state={row.state} />
    </>;
    return <li key={row.id}>{row.owned
      ? <Link to={runHref(row.id)} state={{ historySearch }}>{body}<ArrowUpRight size={16} aria-hidden /></Link>
      : <div className="history-readonly-run">{body}</div>}</li>;
  })}</ul>;
}

export default function PlatformHistory({ params, update }: { params: URLSearchParams; update: Update }) {
  const window = params.get("window") === "7d" ? "7d" : "24h";
  const page = Math.min(1_000_000, positiveInteger(params.get("page")) ?? 1);
  const through = positiveInteger(params.get("through"));
  const state = params.get("state") ?? undefined;
  const filter = state && Object.hasOwn(runLabels, state) ? state : undefined;
  const load = useCallback(() => listPlatformRuns(window, 20, page, filter, through), [window, page, filter, through]);
  const { data, loading, error, refresh } = useResourceQuery(load, null);
  const { search } = useLocation();
  const lastPage = Math.max(1, Math.ceil((data?.total ?? 0) / (data?.size ?? 20)));
  const outOfRange = !loading && !error && data?.page === page && page > lastPage;
  useEffect(() => {
    if (outOfRange) update({ page: lastPage === 1 ? undefined : lastPage, through: data?.through }, true);
  }, [outOfRange, update, lastPage, data?.through]);

  const historyParams = new URLSearchParams(search);
  if (data) historyParams.set("through", String(data.through));

  return <section className="history-results" aria-label="平台执行历史">
    <header className="history-results-heading">
      <h2>平台执行</h2>
      <Button size="small" disabled={loading} icon={<RefreshCw size={14} />} onClick={() => {
        if (through || page > 1) update({ through: undefined, page: undefined });
        else void refresh();
      }}>刷新</Button>
    </header>
    <div className="platform-history-filters">
      <Select aria-label="统计窗口" value={window} options={platformWindows}
        onChange={value => update({ window: value, page: undefined, through: undefined })} />
      <Select aria-label="运行状态" value={filter ?? ""} options={[{ value: "", label: "全部状态" },
        ...Object.entries(runLabels).map(([value, label]) => ({ value, label }))]}
        onChange={value => update({ state: value || undefined, page: undefined, through: data?.through })} />
    </div>
    {error ? <LoadError error={error} retry={refresh} /> : loading || outOfRange ? <Skeleton active /> : data && <>
      <p className="trace-muted">{traceTime(data.window_started_at)} 至 {traceTime(data.window_ended_at)} · {data.total} 条</p>
      {data.items.length ? <PlatformRunList rows={data.items} historySearch={"?" + historyParams.toString()} />
        : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前窗口与状态下暂无运行记录" />}
      {data.total > data.size && <Pagination size="small" current={page} pageSize={data.size} total={data.total}
        showSizeChanger={false} onChange={value => update({ page: value === 1 ? undefined : value, through: data.through })} />}
    </>}
  </section>;
}
