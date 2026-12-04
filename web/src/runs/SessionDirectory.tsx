import { useCallback } from "react";
import { Alert, Button, Pagination, Select, Tabs } from "antd";
import { listAgents, listAgentSessions, listSharedAgents } from "../api";
import { useResourceQuery } from "../hooks/useResourceQuery";
import { positiveInteger } from "./run-view";

export type Update = (changes: Record<string, string | number | undefined>, replace?: boolean) => void;

export function LoadError({ error, retry }: { error: string; retry: () => void }) {
  return <Alert type="error" showIcon message={error} action={<Button size="small" onClick={retry}>重试</Button>} />;
}

const initialPage = { items: [], total: 0, page: 1, page_size: 20 };
const loadRecentAgents = () => listAgents(1);

export function useRunAgentDirectory(params: URLSearchParams, active: boolean, summary = false) {
  const shared = params.get("scope") === "shared";
  const page = positiveInteger(params.get("agentPage")) ?? 1;
  const recentOwned = useResourceQuery(loadRecentAgents, initialPage, active && (summary || !shared && page === 1));
  const ownedPage = useResourceQuery(useCallback(() => listAgents(page), [page]), initialPage, active && !shared && page > 1);
  const sharedAgents = useResourceQuery(listSharedAgents, [], active && (summary || shared));
  return { recentOwned, ownedPage, sharedAgents };
}

function AgentSessions({ agent, session, page, archived, update }: {
  agent: number; session?: string; page: number; archived: boolean; update: Update;
}) {
  const load = useCallback(() => listAgentSessions(agent, page, archived, ""), [agent, page, archived]);
  const { data, error, loading, refresh } = useResourceQuery(load, { items: [], total: 0, page: 1, page_size: 20 });
  const options = (loading || error ? [] : data.items).map(item => ({ label: item.title, value: item.id }));
  if (session && !options.some(item => item.value === session)) options.unshift({ label: session, value: session });
  return <div className="history-filter">
    <Tabs activeKey={archived ? "archive" : "active"} items={[{ key: "active", label: "进行中" }, { key: "archive", label: "已归档" }]}
      onChange={key => update({ archive: key === "archive" ? 1 : undefined, session: undefined, sessionPage: undefined, page: undefined })} />
    <label htmlFor="history-session">会话</label>
    <Select id="history-session" aria-label="会话" value={session} options={options} loading={loading}
      placeholder="选择会话" showSearch optionFilterProp="label" onChange={value => update({ session: value, page: undefined })} />
    {error && <LoadError error={error} retry={refresh} />}
    {!loading && data.total > data.page_size && <Pagination size="small" simple current={page} total={data.total} pageSize={data.page_size}
      showSizeChanger={false} onChange={value => update({ sessionPage: value })} />}
  </div>;
}

export function SessionDirectory({ params, update, directory, showErrors = true }: {
  params: URLSearchParams; update: Update; directory: ReturnType<typeof useRunAgentDirectory>; showErrors?: boolean;
}) {
  const shared = params.get("scope") === "shared";
  const agent = positiveInteger(params.get("agent"));
  const agentPage = positiveInteger(params.get("agentPage")) ?? 1;
  const owned = agentPage === 1 ? directory.recentOwned : directory.ownedPage;
  const incoming = directory.sharedAgents;
  const currentPage = shared ? incoming : owned;
  const options = (currentPage.loading || currentPage.error ? [] : shared ? incoming.data : owned.data.items).map(item => ({ value: item.id, label: item.name }));
  if (agent && !options.some(item => item.value === agent)) options.unshift({ value: agent, label: "Agent #" + agent });
  return <>
    <div className="history-filter">
      <label htmlFor="history-scope">Agent 范围</label>
      <Select id="history-scope" aria-label="Agent 范围" value={shared ? "shared" : "owned"}
        options={[{ value: "owned", label: "我的 Agent" }, { value: "shared", label: "共享给我" }]}
        onChange={value => update({ scope: value === "shared" ? value : undefined, agent: undefined, agentPage: undefined, session: undefined, sessionPage: undefined, page: undefined })} />
      <label htmlFor="history-agent">Agent</label>
      <Select id="history-agent" aria-label="Agent" value={agent} options={options} loading={currentPage.loading}
        placeholder="选择 Agent" showSearch optionFilterProp="label"
        onChange={value => update({ agent: value, session: undefined, sessionPage: undefined, page: undefined })} />
      {(showErrors || !shared && agentPage > 1) && currentPage.error && <LoadError error={currentPage.error} retry={currentPage.refresh} />}
      {!shared && !owned.loading && owned.data.total > owned.data.page_size && <Pagination size="small" simple current={agentPage}
        total={owned.data.total} pageSize={owned.data.page_size} showSizeChanger={false} onChange={value => update({ agentPage: value })} />}
    </div>
    {agent && <AgentSessions key={agent + ":" + (params.get("sessionPage") ?? "1") + ":" + params.has("archive")} agent={agent} session={params.get("session") ?? undefined} archived={params.has("archive")}
      page={positiveInteger(params.get("sessionPage")) ?? 1} update={update} />}
  </>;
}

