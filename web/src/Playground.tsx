import { useCallback, useEffect } from "react";
import { Alert, Button, Empty, Input, Pagination, Skeleton, Tabs } from "antd";
import { ArrowUpRight, Bot, Search } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { listAgents, listSharedAgents } from "./api";
import { EnabledStatus, PageHeader } from "./components/ResourcePage";
import { useResourceQuery } from "./hooks/useResourceQuery";
import { useDirectoryParams } from "./hooks/useDirectoryParams";
import "./styles/playground.css";

export default function Playground() {
  const { params, page, update, changePage } = useDirectoryParams();
  const { search } = useLocation();
  const shared = params.get("tab") === "shared";
  const query = params.get("q") ?? "";
  const returnHref = `/playground${search}`;
  const loadOwned = useCallback(() => listAgents(page), [page]);
  const owned = useResourceQuery(loadOwned, { items: [], total: 0, page: 1, page_size: 20 }, !shared);
  const incoming = useResourceQuery(listSharedAgents, [], shared);
  const directory = shared ? incoming : owned;
  const agents = shared ? incoming.data : owned.data.items;
  const needle = query.trim().toLowerCase();
  const visible = agents.filter(agent => [agent.name, agent.description].some(value => value?.toLowerCase().includes(needle)));
  useEffect(() => {
    if (shared || owned.loading || owned.error || owned.data.page !== page || owned.data.items.length) return;
    const lastPage = Math.max(1, Math.ceil(owned.data.total / owned.data.page_size));
    if (page > lastPage) changePage(lastPage, true);
  }, [changePage, owned.data, owned.error, owned.loading, page, shared]);

  return <div className="workspace playground-picker">
    <PageHeader title="Playground" description="选择 Agent，打开会话并检查每轮执行。" />
    <section className="playground-directory" aria-label="选择 Agent">
      <Tabs activeKey={shared ? "shared" : "owned"} items={[
        { key: "owned", label: "我的 Agent" }, { key: "shared", label: "共享给我" },
      ]} onChange={key => update({ tab: key === "shared" ? key : undefined, page: undefined, q: undefined }, false)} />
      <Input className="playground-search" prefix={<Search size={16} aria-hidden />} value={query}
        aria-label="筛选 Agent" placeholder={shared ? "筛选共享 Agent" : "筛选当前页"} allowClear
        onChange={event => update({ q: event.target.value })} />
      {directory.error && <Alert type="error" showIcon message={directory.error}
        action={<Button size="small" onClick={() => void directory.refresh()}>重试</Button>} />}
      {directory.loading ? <Skeleton active /> : !directory.error && (visible.length
        ? <ul className="playground-agents">{visible.map(agent => <li key={agent.id}>
          <Link to={`/agents/${agent.id}/sessions`} state={{ playground: returnHref }}>
            <span className="playground-agent-icon"><Bot size={20} aria-hidden /></span>
            <span className="playground-agent-name"><strong>{agent.name}</strong>
              {agent.description && <span>{agent.description}</span>}
            </span>
            <EnabledStatus enabled={agent.enabled} /><ArrowUpRight size={17} aria-hidden />
          </Link>
        </li>)}</ul>
        : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={needle ? "没有匹配的 Agent" : "此处还没有 Agent"} />)}
      {!shared && !directory.loading && !directory.error && owned.data.total > owned.data.page_size &&
        <Pagination current={page} pageSize={owned.data.page_size} total={owned.data.total} showSizeChanger={false}
          onChange={value => changePage(value)} />}
    </section>
  </div>;
}
