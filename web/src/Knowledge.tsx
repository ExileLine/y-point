import { useCallback, useEffect, useRef, useState } from "react";
import { App as AntApp, Alert, Button, Input, Select, Tag } from "antd";
import { ArrowUpRight, FolderOpen, Plus, RefreshCw, Search } from "lucide-react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import type { User } from "./api";
import { PageHeader, ResourceCard, ResourceCollection, ResourceEmpty } from "./components/ResourcePage";
import { useDirectoryParams } from "./hooks/useDirectoryParams";
import { listKnowledgeBases, type KnowledgeBase, type KnowledgePage } from "./knowledge-api";
import KnowledgeEditor from "./knowledge/KnowledgeEditor";
import KnowledgeWorkspace from "./knowledge/KnowledgeWorkspace";
import { resourceDirectoryHref } from "./layout/page-location";
import "./styles/knowledge.css";

export default function Knowledge({ user }: { user: User }) {
  const { message } = AntApp.useApp();
  const navigate = useNavigate();
  const { state, search } = useLocation();
  const { knowledgeId } = useParams();
  const { params, page, update, changePage } = useDirectoryParams();
  const query = params.get("q") ?? "";
  const scopeParam = params.get("scope");
  const scope = scopeParam === "owned" || scopeParam === "shared" ? scopeParam : "all";
  const [data, setData] = useState<KnowledgePage | null>(null);
  const [loadedAt, setLoadedAt] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const sequence = useRef(0);
  const refresh = useCallback(async () => {
    const seq = ++sequence.current;
    setLoading(true);
    setError("");
    try {
      const result = await listKnowledgeBases(page);
      if (seq !== sequence.current) return;
      setData(result);
      setLoadedAt(new Date().toISOString());
      setError("");
    } catch (failure) {
      if (seq === sequence.current) {
        setData(null);
        setLoadedAt(undefined);
        setError(failure instanceof Error ? failure.message : "知识库列表加载失败");
      }
    } finally { if (seq === sequence.current) setLoading(false); }
  }, [page]);
  useEffect(() => {
    if (!knowledgeId) void refresh();
    return () => { sequence.current++; };
  }, [refresh, knowledgeId]);
  useEffect(() => {
    if (knowledgeId || loading || data?.page !== page || data.items.length) return;
    const lastPage = Math.max(1, Math.ceil(data.total / data.page_size));
    if (page > lastPage) changePage(lastPage, true);
  }, [changePage, data, knowledgeId, loading, page]);
  const directoryHref = resourceDirectoryHref("/knowledge-bases", state);
  const unavailable = useCallback(() => {
    message.warning("知识库已删除或访问权限已变化，已清除当前资料");
    navigate(directoryHref, { replace: true });
  }, [directoryHref, message, navigate]);
  const back = useCallback(() => navigate(directoryHref), [directoryHref, navigate]);
  const changed = useCallback(() => { setData(null); setLoadedAt(undefined); }, []);
  if (knowledgeId) {
    const id = Number(knowledgeId);
    if (!Number.isSafeInteger(id) || id < 1) return <Alert type="error" showIcon message="无效的知识库地址" action={<Button onClick={back}>返回列表</Button>} />;
    return <KnowledgeWorkspace key={id} id={id} user={user} onBack={back} onUnavailable={unavailable} onChanged={changed} />;
  }

  const current = data?.page === page ? data : null;
  const items = (current?.items ?? []).filter(item =>
    (scope === "all" || (scope === "owned" ? item.owner_id === user.id : item.owner_id !== user.id))
      && `${item.name} ${item.description || ""}`.toLowerCase().includes(query.trim().toLowerCase()));
  const filtered = Boolean(query.trim() || scope !== "all");
  function filter(nextQuery: string, nextScope: string) {
    update({ q: nextQuery, scope: nextScope === "all" ? undefined : nextScope });
  }
  function open(id: number) {
    navigate(`/knowledge-bases/${id}`, { state: { directorySearch: search } });
  }
  const ownership = (item: KnowledgeBase) => <Tag>{item.owner_id === user.id ? "我的" : "共享 · 只读"}</Tag>;
  const mode = (item: KnowledgeBase) => item.search_mode === "hybrid" ? "混合检索" : "关键词检索";
  const index = (item: KnowledgeBase) => <Tag color={item.active_index_id == null ? "default" : "success"}>
    {item.active_index_id == null ? "尚未发布" : `已发布 #${item.active_index_id}`}
  </Tag>;
  const action = (item: KnowledgeBase) => <Button type="link" aria-label={`打开知识库 ${item.name}`}
    icon={<ArrowUpRight size={16} />} onClick={() => open(item.id)}>打开知识库</Button>;
  return <div className="resource-page kb-page">
    <PageHeader title="知识库" actions={<>
      <Button icon={<RefreshCw size={16} />} aria-label="刷新知识库列表" loading={loading} onClick={() => void refresh()}>刷新</Button>
      <Button type="primary" icon={<Plus size={16} />} onClick={() => setCreating(true)}>新建知识库</Button>
    </>} />
    <section className="resource-surface" aria-label="知识库目录">
      <div className="resource-toolbar">
        <div className="resource-filters">
          <Input prefix={<Search size={16} />} aria-label="搜索本页知识库" placeholder="搜索本页知识库" allowClear value={query} onChange={event => filter(event.target.value, scope)} />
          <Select aria-label="按本页权限筛选" value={scope} onChange={value => filter(query, value)} options={[{ value: "all", label: "全部权限" }, { value: "owned", label: "我创建的" }, { value: "shared", label: "共享给我" }]} />
        </div>
        {current && <span className="resource-count">{current.total} 个可访问知识库{filtered && ` · 本页匹配 ${items.length} 个`}</span>}
      </div>
      <ResourceCollection items={items} rowKey="id" loading={!error && (loading || !current)} loadedAt={current ? loadedAt : undefined}
        error={error} onRetry={refresh}
        empty={filtered
          ? <ResourceEmpty description="本页没有匹配结果，可清除筛选或切换分页"><Button onClick={() => filter("", "all")}>清除筛选</Button></ResourceEmpty>
          : <ResourceEmpty description="还没有可访问的知识库"><Button onClick={() => setCreating(true)}>创建第一个知识库</Button></ResourceEmpty>}
        serverPagination={data ? { current: page, pageSize: data.page_size, total: data.total,
          onChange: value => changePage(value) } : undefined}
        columns={[
          { title: "名称", width: "35%", render: (_, item) => <div className="resource-title-cell"><FolderOpen size={18} aria-hidden /><div className="kb-stack-tight">
            <strong>{item.name}</strong>{item.description && <small className="kb-muted">{item.description}</small>}
          </div></div> },
          { title: "归属", render: (_, item) => ownership(item) },
          { title: "检索配置", render: (_, item) => mode(item) },
          { title: "索引状态", render: (_, item) => index(item) },
          { title: "配置版本", render: (_, item) => `r${item.revision}` },
          { title: "操作", render: (_, item) => action(item) },
        ]}
        renderCard={item => <ResourceCard icon={<FolderOpen size={20} />} title={item.name} description={item.description ?? ""}
          tags={<>{ownership(item)}{index(item)}</>} meta={`${mode(item)} · 配置 r${item.revision}`} actions={action(item)} />} />
    </section>
    {creating && <KnowledgeEditor item={null} user={user} onClose={() => setCreating(false)} onSaved={id => { setCreating(false); open(id); }} />}
  </div>;
}
