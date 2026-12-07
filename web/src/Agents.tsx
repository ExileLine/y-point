import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  App as AntApp,
  Alert,
  Button,
  Card,
  Descriptions,
  Divider,
  Drawer,
  Empty,
  Input,
  List,
  Popconfirm,
  Segmented,
  Select,
  Skeleton,
  Space,
  Tabs,
  Tooltip,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { ArrowUpRight, Bot, LayoutGrid, List as ListIcon, MessageSquareText, Pencil, Plus, RefreshCw, Search, Trash2, UserPlus, UserRoundX } from "lucide-react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import {
  ApiError,
  deleteAgent,
  getAgent,
  getSharedAgent,
  grantAgentShare,
  listAgents,
  listAgentModels,
  listAgentShares,
  listSharedAgents,
  revokeAgentShare,
  searchShareTargets,
  updateAgent,
  type Agent,
  type AgentPage,
  type AgentModelOption,
  type AgentShare,
  type SharedAgent,
} from "./api";
import { EnabledStatus, PageHeader, ResourceCollection, ResourceEmpty } from "./components/ResourcePage";
import { useResourceQuery } from "./hooks/useResourceQuery";
import PromptHistory from "./components/PromptHistory";
import "./styles/agents.css";
import { AgentToolUpgrades } from "./McpToolSync";

type DirectoryAgent = Agent | SharedAgent;
type Tab = "my" | "shared";
type Detail = { kind: Tab; agent: DirectoryAgent };

function isOwned(agent: DirectoryAgent): agent is Agent {
  return "default_model_id" in agent;
}

function modelLabel(id: number, models: AgentModelOption[]): string {
  const model = models.find((item) => item.id === id);
  return model?.display_name || `模型 #${id}`;
}

function AgentCard({
  agent,
  models,
  onView,
  onEdit,
  onSessions,
}: {
  agent: DirectoryAgent;
  models: AgentModelOption[];
  onView: () => void;
  onEdit?: () => void;
  onSessions: () => void;
}) {
  return (
    <Card className="agent-card" size="small">
      <div className="agent-card-head">
        <div className="agent-avatar"><Bot size={23} aria-hidden /></div>
        <div className="agent-card-title-group">
          <div className="agent-card-title" title={agent.name}>{agent.name}</div>
          <EnabledStatus enabled={agent.enabled} />
        </div>
      </div>
      <p className="agent-card-description">{agent.description || "暂无描述"}</p>
      <div className="agent-card-meta">
        {isOwned(agent) ? modelLabel(agent.default_model_id, models) : `由用户 #${agent.owner_id} 共享`}
      </div>
      <div className="agent-card-actions">
        <Button type="link" icon={<MessageSquareText size={15} />} onClick={onSessions}>会话</Button>
        <Button type="text" icon={<ArrowUpRight size={15} />} onClick={onView}>查看详情</Button>
        {onEdit && <Button type="text" icon={<Pencil size={15} />} onClick={onEdit}>编辑</Button>}
      </div>
    </Card>
  );
}

function AgentShares({ agentId }: { agentId: number }) {
  const { message } = AntApp.useApp();
  const [shares, setShares] = useState<AgentShare[]>([]);
  const [targets, setTargets] = useState<AgentShare[]>([]);
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<number>();
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    listAgentShares(agentId).then((items) => { if (active) setShares(items); }).catch((failure) => { if (active) setError(failure instanceof Error ? failure.message : "授权列表加载失败"); }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [agentId]);

  useEffect(() => {
    if (query.trim().length < 2) { setTargets([]); return; }
    let active = true;
    const timer = window.setTimeout(() => {
      searchShareTargets(query.trim()).then((items) => { if (active) setTargets(items.filter((item) => !shares.some((share) => share.user_id === item.user_id))); }).catch((failure) => { if (active) setError(failure instanceof Error ? failure.message : "用户搜索失败"); });
    }, 250);
    return () => { active = false; window.clearTimeout(timer); };
  }, [query, shares]);

  async function grant() {
    if (!selectedId) return;
    setBusy(true);
    setError("");
    try {
      const share = await grantAgentShare(agentId, selectedId);
      setShares((current) => current.some((item) => item.user_id === share.user_id) ? current : [...current, share]);
      setSelectedId(undefined);
      setQuery("");
      message.success("已授权");
    } catch (failure) { setError(failure instanceof Error ? failure.message : "授权失败"); }
    finally { setBusy(false); }
  }

  async function revoke(userId: number) {
    setBusy(true);
    setError("");
    try {
      await revokeAgentShare(agentId, userId);
      setShares((current) => current.filter((item) => item.user_id !== userId));
      message.success("授权已撤销");
    } catch (failure) { setError(failure instanceof Error ? failure.message : "撤销失败"); }
    finally { setBusy(false); }
  }

  return <div className="agent-shares">
    <Divider orientation="left">共享授权</Divider>
    {error && <Alert className="drawer-alert" type="error" showIcon message={error} />}
    <div className="agent-share-form">
      <Select aria-label="搜索用户名" showSearch filterOption={false} value={selectedId} searchValue={query} onSearch={setQuery} onChange={setSelectedId} placeholder="搜索用户名" options={targets.map((item) => ({ value: item.user_id, label: item.username }))} notFoundContent={query.length < 2 ? "输入至少 2 个字符" : "没有可选用户"} />
      <Button icon={<UserPlus size={16} />} loading={busy} disabled={!selectedId} onClick={() => void grant()}>授权</Button>
    </div>
    {loading ? <Skeleton active paragraph={{ rows: 2 }} /> : shares.length ? <List dataSource={shares} renderItem={(share) => <List.Item actions={[<Popconfirm key="revoke" title={`撤销 ${share.username} 的使用权限？`} description="该用户正在运行的任务会请求取消。" okText="撤销" cancelText="取消" onConfirm={() => void revoke(share.user_id)}><Button type="text" danger icon={<UserRoundX size={16} />} aria-label={`撤销授权 ${share.username}`} disabled={busy} /></Popconfirm>]}><List.Item.Meta title={share.username} description={`用户 #${share.user_id}`} /></List.Item>} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="尚未共享" />}
  </div>;
}

export default function Agents() {
  const { message } = AntApp.useApp();
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = searchParams.get("tab") === "shared" ? "shared" : "my";
  const view = searchParams.get("view") === "table" ? "table" : "card";
  const requestedPage = Number(searchParams.get("page"));
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1;
  const query = searchParams.get("q") ?? "";
  const [compositionValue, setCompositionValue] = useState<string | null>(null);
  const composing = useRef(false);
  const ownedQuery = tab === "my" ? query.trim() : "";
  const loadOwned = useCallback(async () => ({
    query: ownedQuery,
    page: await listAgents(page, ownedQuery),
  }), [page, ownedQuery]);
  const ownedDirectory = useResourceQuery(loadOwned, { query: "", page: { items: [], total: 0, page: 1, page_size: 20 } as AgentPage });
  const sharedDirectory = useResourceQuery(listSharedAgents, []);
  const owned = ownedDirectory.data.page;
  const shared = sharedDirectory.data;
  const ownedIsCurrent = ownedDirectory.data.query === ownedQuery && owned.page === page;
  const loading = tab === "my" ? ownedDirectory.loading || (!ownedIsCurrent && !ownedDirectory.error) : sharedDirectory.loading;
  const error = tab === "my" ? ownedDirectory.error : sharedDirectory.error;
  const [revision, setRevision] = useState(0);
  const [models, setModels] = useState<AgentModelOption[]>([]);
  const [detail, setDetail] = useState<Detail | null>(null);
  const detailRequest = useRef(0);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [statusPending, setStatusPending] = useState(false);

  function updateDirectory(updates: Record<string, string>) {
    const next = new URLSearchParams(searchParams);
    for (const [key, value] of Object.entries(updates)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setSearchParams(next, { replace: true });
  }

  function updateSearch(value: string) {
    if (value !== query) updateDirectory({ q: value, page: "" });
  }

  function openStudio(agentId?: number) {
    const path = agentId === undefined ? "/agents/new" : `/agents/${agentId}/studio`;
    navigate(path, { state: { agentDirectorySearch: location.search } });
  }

  function openSessions(agentId: number) {
    navigate(`/agents/${agentId}/sessions`, { state: { agentDirectorySearch: location.search } });
  }

  useEffect(() => {
    if (tab !== "my" || loading || error) return;
    const lastPage = Math.max(1, Math.ceil(owned.total / owned.page_size));
    if (page <= lastPage) return;
    const next = new URLSearchParams(searchParams);
    if (lastPage === 1) next.delete("page");
    else next.set("page", String(lastPage));
    setSearchParams(next, { replace: true });
  }, [tab, loading, error, owned.total, owned.page_size, page, searchParams, setSearchParams]);

  useEffect(() => {
    let active = true;
    listAgentModels().then(rows => { if (active) setModels(rows); }).catch(() => undefined);
    return () => { active = false; };
  }, [revision]);

  const sharedMatches = useMemo(() => {
    const needle = tab === "shared" ? query.trim().toLocaleLowerCase() : "";
    if (!needle) return shared;
    return shared.filter((agent) => `${agent.name} ${agent.description || ""}`.toLocaleLowerCase().includes(needle));
  }, [tab, shared, query]);
  const items: DirectoryAgent[] = tab === "my" ? owned.items : sharedMatches;
  const total = tab === "my" ? owned.total : sharedMatches.length;

  function closeDetail() {
    detailRequest.current += 1;
    setDetail(null);
  }

  async function openDetail(agent: DirectoryAgent) {
    const request = ++detailRequest.current;
    const kind = isOwned(agent) ? "my" : "shared";
    setDetail({ kind, agent });
    setDetailLoading(true);
    setDetailError("");
    try {
      const current = kind === "my" ? await getAgent(agent.id) : await getSharedAgent(agent.id);
      if (request === detailRequest.current) setDetail({ kind, agent: current });
    } catch (failure) {
      if (request !== detailRequest.current) return;
      setDetailError(failure instanceof Error ? failure.message : "详情加载失败");
      if (failure instanceof ApiError && failure.status === 404) refresh();
    } finally {
      if (request === detailRequest.current) setDetailLoading(false);
    }
  }

  function refresh() {
    void ownedDirectory.refresh();
    void sharedDirectory.refresh();
    setRevision((value) => value + 1);
  }

  async function removeAgent(agent: Agent) {
    const request = detailRequest.current;
    setDeleting(true);
    setDetailError("");
    try {
      await deleteAgent(agent.id);
      if (request === detailRequest.current) closeDetail();
      message.success("Agent 已删除");
      refresh();
    } catch (failure) {
      if (request === detailRequest.current) setDetailError(failure instanceof Error ? failure.message : "删除失败");
    }
    finally { setDeleting(false); }
  }

  async function toggleStatus(agent: Agent) {
    const request = detailRequest.current;
    setStatusPending(true);
    try {
      const next = await updateAgent(agent.id, agent.version, { enabled: !agent.enabled });
      if (request === detailRequest.current) setDetail({ kind: "my", agent: next });
      message.success(next.enabled ? "Agent 已启用" : "Agent 已停用");
      refresh();
    } catch (failure) {
      message.error(failure instanceof Error ? failure.message : "状态更新失败");
      if (request === detailRequest.current) void openDetail(agent);
    } finally {
      setStatusPending(false);
    }
  }

  const columns: ColumnsType<DirectoryAgent> = [
    {
      title: "Agent",
      key: "name",
      render: (_, agent) => <div className="agent-table-name"><Bot size={19} aria-hidden /><span title={agent.name}>{agent.name}</span></div>,
    },
    { title: "描述", dataIndex: "description", key: "description", responsive: ["md"], render: (value: string | null) => value || "暂无描述", ellipsis: true },
    { title: "状态", key: "status", width: 76, render: (_, agent) => <EnabledStatus enabled={agent.enabled} /> },
    { title: tab === "my" ? "默认模型" : "所有者", key: "owner", responsive: ["md"], width: 160, render: (_, agent) => isOwned(agent) ? modelLabel(agent.default_model_id, models) : `用户 #${agent.owner_id}` },
    { title: "操作", key: "actions", width: 128, render: (_, agent) => (
      <div className="agent-table-actions">
        <Button type="link" size="small" onClick={() => openSessions(agent.id)}>会话</Button>
        <Button type="link" size="small" onClick={() => void openDetail(agent)}>查看详情</Button>
        {isOwned(agent) && <Button type="link" size="small" onClick={() => openStudio(agent.id)}>编辑</Button>}
      </div>
    ) },
  ];

  return (
    <div className="workspace agent-page">
      <PageHeader title="Agent" description="配置专属助手，连接模型、知识与工具，开始协作。" actions={<Button type="primary" icon={<Plus size={17} />} onClick={() => openStudio()}>新建 Agent</Button>} />

      <div className="agent-page-surface">
        <Tabs
          className="agent-tabs"
          activeKey={tab}
          onChange={(key) => updateDirectory({ tab: key === "shared" ? key : "", q: "" })}
          items={[
            { key: "my", label: `我的 Agent (${owned.total})` },
            { key: "shared", label: `共享给我 (${shared.length})` },
          ]}
        />
        <div className="agent-toolbar">
          <div className="agent-count">{!loading && !error && `共 ${total} 个`}</div>
          <div className="agent-toolbar-actions">
            <Input
              className="agent-search"
              aria-label="搜索 Agent"
              prefix={<Search size={16} />}
              placeholder={tab === "my" ? "搜索我的 Agent" : "搜索共享 Agent"}
              value={compositionValue ?? query}
              onCompositionStart={(event) => {
                composing.current = true;
                setCompositionValue(event.currentTarget.value);
              }}
              onChange={(event) => {
                const value = event.target.value;
                if (composing.current) setCompositionValue(value);
                else updateSearch(value);
              }}
              onCompositionEnd={(event) => {
                composing.current = false;
                setCompositionValue(null);
                updateSearch(event.currentTarget.value);
              }}
              allowClear
            />
            <Segmented
              value={view}
              onChange={(value) => updateDirectory({ view: value === "table" ? value : "" })}
              options={[
                { value: "card", label: <span className="view-option"><LayoutGrid size={15} />卡片</span> },
                { value: "table", label: <span className="view-option"><ListIcon size={15} />表格</span> },
              ]}
            />
            <Tooltip title="刷新列表"><Button icon={<RefreshCw size={17} />} aria-label="刷新列表" onClick={refresh} /></Tooltip>
          </div>
        </div>

        <ResourceCollection className={view === "card" ? "agent-collection-cards" : "agent-table"} view={view === "card" ? "cards" : "table"}
          items={items} rowKey="id" columns={columns} tableLayout="fixed" scrollX={false} paginateLocally={false}
          loading={loading} error={error} onRetry={refresh}
          empty={<ResourceEmpty description={query ? "没有符合条件的 Agent" : tab === "my" ? "还没有 Agent" : "还没有共享给你的 Agent"} />}
          serverPagination={!loading && !error && tab === "my" ? { current: page, pageSize: owned.page_size, total: owned.total,
            onChange: next => updateDirectory({ page: next > 1 ? String(next) : "" }) } : undefined}
          renderCard={agent => <AgentCard agent={agent} models={models} onView={() => void openDetail(agent)}
            onSessions={() => openSessions(agent.id)} onEdit={isOwned(agent) ? () => openStudio(agent.id) : undefined} />} />
      </div>

      <Drawer
        title="Agent 详情"
        open={Boolean(detail)}
        onClose={closeDetail}
        width="min(100vw, var(--yp-detail-width))"
        extra={detail ? <Space><Button icon={<MessageSquareText size={16} />} onClick={() => openSessions(detail.agent.id)}>会话</Button>{detail.kind === "my" && isOwned(detail.agent) && !detailLoading && !detailError && <><Button icon={<Pencil size={16} />} onClick={() => openStudio(detail.agent.id)}>编辑</Button><Popconfirm title={`删除 ${detail.agent.name}？`} description="共享授权会撤销，已有会话无法继续使用。" okText="删除" cancelText="取消" onConfirm={() => void removeAgent(detail.agent as Agent)}><Button danger loading={deleting} icon={<Trash2 size={16} />} aria-label="删除 Agent" /></Popconfirm></>}</Space> : undefined}
      >
        {detailError && <Alert type="error" showIcon message={detailError} className="drawer-alert" />}
        {detailLoading ? <Skeleton active /> : detail && !detailError && (
          <Descriptions column={1} size="small" bordered items={[
            { key: "name", label: "名称", children: detail.agent.name },
            { key: "description", label: "描述", children: detail.agent.description || "暂无描述" },
            { key: "status", label: "状态", children: <Space>
              <EnabledStatus enabled={detail.agent.enabled} />
              {isOwned(detail.agent) && <Popconfirm title={detail.agent.enabled ? "停用此 Agent？" : "启用此 Agent？"}
                okText={detail.agent.enabled ? "确认停用" : "确认启用"} cancelText="取消"
                onConfirm={() => isOwned(detail.agent) && toggleStatus(detail.agent)}>
                <Button size="small" loading={statusPending}>{detail.agent.enabled ? "停用" : "启用"}</Button>
              </Popconfirm>}
            </Space> },
            ...(isOwned(detail.agent) ? [
              { key: "model", label: "默认模型", children: modelLabel(detail.agent.default_model_id, models) },
              { key: "prompt", label: "系统指令", children: <><div className="detail-long-text">{detail.agent.system_prompt || "未设置"}</div><PromptHistory agentId={detail.agent.id} latest={detail.agent.prompt_version ?? 1} /></> },
              { key: "temperature", label: "生成温度", children: detail.agent.temperature ?? "1" },
              { key: "output", label: "最大输出", children: detail.agent.max_output_tokens == null ? "由供应商决定" : `${detail.agent.max_output_tokens} Token` },
              { key: "knowledge_mode", label: "知识回答", children: detail.agent.knowledge_mode === "knowledge_only" ? "仅知识库" : "智能融合 · 按需检索" },
              { key: "thinking", label: "模型思考", children: detail.agent.thinking_mode === "enabled" ? "启用思考" : detail.agent.thinking_mode === "disabled" ? "关闭思考" : "跟随模型" },
              { key: "timeouts", label: "模型 / 工具超时", children: `${detail.agent.model_timeout_seconds == null ? "跟随供应商" : `${detail.agent.model_timeout_seconds} 秒`} / ${detail.agent.tool_timeout_seconds} 秒` },
              { key: "budget", label: "每轮预算", children: `模型 ${detail.agent.max_model_calls ?? "不限"} 次 · 工具 ${detail.agent.max_tool_calls ?? "不限"} 次 · Token ${detail.agent.max_total_tokens ?? "不限"} · 成本 ${detail.agent.max_estimated_cost ?? "不限"}` },
            ] : [{ key: "owner", label: "所有者", children: `用户 #${detail.agent.owner_id}` }]),
            { key: "welcome", label: "欢迎语", children: detail.agent.welcome_message || "未设置" },
          ]} />
        )}
        {detail?.kind === "my" && !detailLoading && !detailError && <AgentToolUpgrades key={`upgrades:${detail.agent.id}`} agentId={detail.agent.id} onChanged={refresh} />}
        {detail?.kind === "my" && !detailLoading && !detailError && <AgentShares key={`shares:${detail.agent.id}`} agentId={detail.agent.id} />}
      </Drawer>

    </div>
  );
}
