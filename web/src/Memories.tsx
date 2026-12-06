import { useEffect, useState } from "react";
import { App as AntApp, Alert, Button, Drawer, Empty, Form, Input, Modal, Pagination, Select, Skeleton, Space, Switch, Tag, Typography } from "antd";
import { NotebookPen, Plus } from "lucide-react";
import { ApiError, downloadMemories, listAgents, listSharedAgents } from "./api";
import { PageHeader, ResourceCard, ResourceCollection } from "./components/ResourcePage";
import {
  clearMemories, correctMemory, createMemory, deleteMemory, listMemories, listMemoryVersions, readMemory, readMemorySettings, reviewMemoryConflict, saveMemorySettings,
  type MemoryConflictDecision, type MemoryDraft, type MemorySettings, type MemoryVersion, type PersonalMemory,
} from "./memory-api";
import "./styles/memories.css";

const PAGE_SIZE = 20;
const errorText = (error: unknown) => error instanceof Error ? error.message : "请求失败，请重试";
const scopeLabel = (memory: MemoryVersion) => memory.scope === "account" ? "我的所有 Agent" : `Agent #${memory.agent_id}`;
const sourceLabel = (memory: PersonalMemory) => memory.source === "extracted" ? "从历史提炼" : "手动录入";

type AgentPickerProps =
  | { multiple?: false; value?: number; onChange?: (id: number) => void; current?: PersonalMemory }
  | { multiple: true; value: number[]; onChange: (ids: number[]) => void; current?: undefined };

function AgentPicker(props: AgentPickerProps) {
  const { current } = props;
  const [agents, setAgents] = useState<{ value: number; label: string }[]>([]);
  const [page, setPage] = useState(1);
  const [ownedTotal, setOwnedTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    void Promise.all([listAgents(page), page === 1 ? listSharedAgents() : Promise.resolve([])])
      .then(([owned, shared]) => {
        if (!active) return;
        const options = [...owned.items, ...shared].filter(agent => agent.enabled).map(agent => ({ label: agent.name, value: agent.id }));
        setAgents(previous => [...new Map([...(page === 1 ? [] : previous), ...options].map(option => [option.value, option])).values()]);
        setOwnedTotal(owned.total);
      })
      .catch(problem => { if (active) setError(errorText(problem)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [page, retry]);

  const options = current?.agent_id && !agents.some(agent => agent.value === current.agent_id)
    ? [...agents, { label: current.agent_name ?? `Agent #${current.agent_id}（范围不可用）`, value: current.agent_id }]
    : agents;

  return <div className="memory-stack">
    {props.multiple
      ? <Select<number[]> className="memory-scope-picker" aria-label="提炼来源 Agent" mode="multiple" value={props.value} onChange={props.onChange}
        options={options} loading={loading} showSearch optionFilterProp="label" placeholder="请选择 Agent" />
      : <Select<number> className="memory-scope-picker" aria-label="Agent" value={props.value} onChange={props.onChange} options={options}
        loading={loading} showSearch optionFilterProp="label" placeholder="请选择 Agent" />}
    {error ? <Alert type="error" message={error}
      action={<Button onClick={() => setRetry(number => number + 1)}>重试</Button>} />
      : page * PAGE_SIZE < ownedTotal && <Button loading={loading} onClick={() => setPage(number => number + 1)}>加载更多 Agent</Button>}
  </div>;
}

function MemoryEditor({ current, onClose, onSaved }: { current?: PersonalMemory; onClose: () => void; onSaved: (item: PersonalMemory) => void }) {
  const [form] = Form.useForm<MemoryDraft>();
  const scope = Form.useWatch("scope", form);
  const [baseline, setBaseline] = useState(current);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [conflict, setConflict] = useState(false);
  const [latest, setLatest] = useState<PersonalMemory>();

  async function save(values: MemoryDraft) {
    setSaving(true);
    setError("");
    const draft = { ...values, agent_id: values.scope === "agent" ? values.agent_id : null };
    try {
      const item = baseline ? await correctMemory(baseline.id, baseline.version, draft) : await createMemory(draft);
      onSaved(item);
    } catch (problem) {
      setError(errorText(problem));
      setConflict(problem instanceof ApiError && problem.status === 409);
      setLatest(undefined);
    } finally {
      setSaving(false);
    }
  }

  async function loadLatest() {
    if (!baseline) return;
    setSaving(true);
    try {
      setLatest(await readMemory(baseline.id));
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setSaving(false);
    }
  }

  return <Drawer open className="memory-drawer" title={current ? "更正记忆" : "新建记忆"} width="min(100vw, 640px)"
    onClose={onClose} maskClosable={!saving} closable={!saving} keyboard={!saving}>
    <Form form={form} layout="vertical" initialValues={current ?? { scope: "account" }} onFinish={save} scrollToFirstError>
      {error && <Form.Item><Alert type="error" showIcon message={error}
        action={conflict && !latest && <Button loading={saving} onClick={() => void loadLatest()}>查看最新版本</Button>} /></Form.Item>}
      {latest && <Form.Item><Alert type="info" message={`当前已保存 v${latest.version} · ${latest.title}`}
        description={<div className="memory-stack">
          <p className="memory-text">{latest.memory_text}</p>
          <Button onClick={() => { setBaseline(latest); setLatest(undefined); setConflict(false); setError(""); }}>保留草稿并基于此版本编辑</Button>
        </div>} /></Form.Item>}
      <Form.Item name="title" label="标题" rules={[{ required: true, whitespace: true, message: "请输入标题" }]}>
        <Input maxLength={100} />
      </Form.Item>
      <Form.Item name="memory_text" label="记忆内容" rules={[{ required: true, whitespace: true, message: "请输入记忆内容" }]}>
        <Input.TextArea rows={5} maxLength={2000} showCount />
      </Form.Item>
      <Form.Item name="aliases" label="检索别名" extra="可选，最多 8 个，每个 2–40 字。开启使用记忆后，问到标题或别名时可自动引用。"
        rules={[{ validator: async (_, aliases: string[] = []) => {
          const phrases = aliases.map(alias => alias.normalize("NFKC").trim().toLowerCase().replace(/\s+/g, " "));
          if (phrases.length > 8 || aliases.some(alias => [...alias.trim()].length > 40)
            || phrases.some(phrase => [...phrase].length < 2) || new Set(phrases).size !== phrases.length) {
            throw new Error("请输入最多 8 个不同的别名，每个 2–40 字");
          }
        } }]}>
        <Select mode="tags" maxCount={8} placeholder="输入别名后按回车" />
      </Form.Item>
      <Form.Item name="scope" label="使用范围">
        <Select options={[{ value: "account", label: "我的所有 Agent" }, { value: "agent", label: "指定 Agent" }]} />
      </Form.Item>
      {scope === "agent" && <Form.Item name="agent_id" label="Agent" rules={[{ required: true, message: "请选择 Agent" }]}>
        <AgentPicker current={baseline} />
      </Form.Item>}
      <div className="memory-actions">
        <Button type="primary" htmlType="submit" loading={saving} disabled={conflict}>保存记忆</Button>
        <Button disabled={saving} onClick={onClose}>取消</Button>
      </div>
    </Form>
  </Drawer>;
}

function MemoryDetail({ id, onClose, onEdit, onDelete, onReviewed }: {
  id: string; onClose: () => void; onEdit: (item: PersonalMemory) => void; onDelete: (item: PersonalMemory) => void;
  onReviewed: () => void;
}) {
  const { message: notify } = AntApp.useApp();
  const [memory, setMemory] = useState<PersonalMemory>();
  const [versions, setVersions] = useState<MemoryVersion[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState("");
  const [reviewing, setReviewing] = useState<MemoryConflictDecision>();
  const [reviewError, setReviewError] = useState<{ message: string; stale: boolean }>();

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    void Promise.all([readMemory(id, controller.signal), listMemoryVersions(id, page, controller.signal)])
      .then(([item, history]) => {
        if (controller.signal.aborted) return;
        setMemory(item);
        setVersions(history.items);
        setTotal(history.total);
      })
      .catch(problem => {
        if (controller.signal.aborted) return;
        setMemory(undefined);
        setError(errorText(problem));
      });
    return () => controller.abort();
  }, [id, page, reload]);

  async function review(decision: MemoryConflictDecision) {
    if (!memory?.pending_conflict || reviewing) return;
    setReviewing(decision);
    setReviewError(undefined);
    try {
      const updated = await reviewMemoryConflict(memory.id, memory.version, memory.pending_conflict.id, decision);
      setMemory(updated);
      setPage(1);
      setReload(number => number + 1);
      onReviewed();
      void notify.success(decision === "accept" ? "已采用新内容" : "已保留当前记忆");
    } catch (problem) {
      setReviewError({
        message: errorText(problem),
        stale: problem instanceof ApiError && [404, 409].includes(problem.status),
      });
    } finally {
      setReviewing(undefined);
    }
  }

  return <Drawer open className="memory-drawer" title="记忆详情" width="min(100vw, 840px)" onClose={onClose}
    closable={!reviewing} maskClosable={!reviewing} keyboard={!reviewing}>
    {error ? <Alert type="error" message={error} action={<Button onClick={() => setReload(number => number + 1)}>重试</Button>} />
      : !memory ? <Skeleton active /> : <div className="memory-detail-grid">
        <section aria-label="当前记忆">
          <Typography.Title level={4} className="memory-title">{memory.title}</Typography.Title>
          <Tag>v{memory.version}</Tag><Tag>{sourceLabel(memory)}</Tag><Tag>{memory.agent_name ?? scopeLabel(memory)}</Tag>
          {memory.state === "scope_unavailable" && <Tag color="warning">范围不可用</Tag>}
          <p className="memory-text">{memory.memory_text}</p>
          {!!memory.aliases?.length && <p className="memory-text">检索别名 {memory.aliases.join("、")}</p>}
          {memory.expires_at && <Typography.Text type="secondary">{memory.expires_at.slice(0, 10)} 到期</Typography.Text>}
          {memory.pending_conflict && <section className="memory-conflict" aria-labelledby="memory-conflict-title" aria-busy={!!reviewing}>
            <div className="memory-conflict-heading">
              <strong id="memory-conflict-title">建议更新</strong>
              <Tag color="warning">待确认</Tag>
            </div>
            <p className="memory-text">{memory.pending_conflict.memory_text}</p>
            <div className="memory-actions">
              <Button type="primary" onClick={() => void review("accept")} loading={reviewing === "accept"}
                disabled={reviewing === "dismiss" || reviewError?.stale}>采用新内容</Button>
              <Button onClick={() => void review("dismiss")} loading={reviewing === "dismiss"}
                disabled={reviewing === "accept" || reviewError?.stale}>保留当前记忆</Button>
            </div>
            {reviewError && <Alert type="error" showIcon message={reviewError.message}
              action={reviewError.stale && <Button onClick={() => {
                setMemory(undefined);
                setReviewError(undefined);
                setReload(number => number + 1);
                onReviewed();
              }}>刷新详情</Button>} />}
          </section>}
          <div className="memory-actions">
            <Button disabled={!!reviewing} onClick={() => onEdit(memory)}>更正</Button>
            <Button danger disabled={!!reviewing} onClick={() => onDelete(memory)}>删除</Button>
          </div>
        </section>
        <section className="memory-history" aria-labelledby="memory-history-title">
          <h2 id="memory-history-title">更正历史</h2>
          {versions.length === 0 ? <Typography.Text type="secondary">暂无更正记录</Typography.Text> : versions.map(version => <article key={version.version}>
            <strong className="memory-title">v{version.version} · {version.title}</strong>
            <p className="memory-text">{version.memory_text}</p>
            <Typography.Text type="secondary">{scopeLabel(version)}</Typography.Text>
          </article>)}
          {total > PAGE_SIZE && <Pagination size="small" current={page} total={total} pageSize={PAGE_SIZE} showSizeChanger={false} onChange={setPage} />}
        </section>
      </div>}
  </Drawer>;
}

type Confirmation = { revision: number } | { item: PersonalMemory };

export default function Memories() {
  const { message: notify } = AntApp.useApp();
  const [settings, setSettings] = useState<MemorySettings>();
  const [items, setItems] = useState<PersonalMemory[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [reload, setReload] = useState(0);
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [exporting, setExporting] = useState(false);
  const [editor, setEditor] = useState<PersonalMemory | "new">();
  const [detail, setDetail] = useState<string>();
  const [confirmation, setConfirmation] = useState<Confirmation>();
  const [sourceDraft, setSourceDraft] = useState<{ baseline: MemorySettings; enable: boolean; ids: number[] | null }>();
  const [sourceError, setSourceError] = useState("");
  const refresh = () => setReload(number => number + 1);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    void Promise.all([listMemories(page, controller.signal), readMemorySettings(controller.signal)])
      .then(([result, preferences]) => {
        if (controller.signal.aborted) return;
        if (page > 1 && result.items.length === 0) setPage(Math.max(1, Math.ceil(result.total / PAGE_SIZE)));
        setItems(result.items);
        setTotal(result.total);
        setSettings(preferences);
      })
      .catch(problem => { if (!controller.signal.aborted) setError(errorText(problem)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [page, reload]);

  async function exportMemoryFile() {
    setExporting(true);
    try {
      await downloadMemories();
      notify.success("已下载记忆 JSON");
    } catch (problem) {
      notify.error(errorText(problem));
    } finally {
      setExporting(false);
    }
  }

  async function toggle(key: "allow_use" | "allow_extraction", checked: boolean) {
    if (!settings) return;
    setPending(true);
    try {
      setSettings(await saveMemorySettings({ allow_use: settings.allow_use, allow_extraction: settings.allow_extraction, [key]: checked }, settings.revision));
      void notify.success("设置已保存");
    } catch (problem) {
      void notify.error(errorText(problem));
      refresh();
    } finally {
      setPending(false);
    }
  }

  function editSources(enable: boolean) {
    if (!settings) return;
    setSourceError("");
    setSourceDraft({ baseline: settings, enable, ids: settings.extraction_agent_ids ?? null });
  }

  async function saveSources() {
    if (!sourceDraft) return;
    setPending(true);
    try {
      const { baseline, enable, ids } = sourceDraft;
      setSettings(await saveMemorySettings({ allow_use: baseline.allow_use, allow_extraction: enable, extraction_agent_ids: ids }, baseline.revision));
      setSourceDraft(undefined);
      void notify.success("提炼来源已保存");
    } catch (problem) {
      if (problem instanceof ApiError && problem.status === 409) {
        setSourceDraft(undefined);
        void notify.error(errorText(problem));
        refresh();
      } else setSourceError(errorText(problem));
    } finally {
      setPending(false);
    }
  }

  async function remove() {
    if (!confirmation) return;
    setPending(true);
    setActionError("");
    try {
      if ("item" in confirmation) {
        setSettings(await deleteMemory(confirmation.item.id, confirmation.item.version));
      } else {
        setSettings(await clearMemories(confirmation.revision));
        setPage(1);
      }
      setDetail(undefined);
      setConfirmation(undefined);
      refresh();
      void notify.success("个人记忆已删除");
    } catch (problem) {
      setActionError(errorText(problem));
    } finally {
      setPending(false);
    }
  }

  function beginDelete(item: PersonalMemory) {
    setActionError("");
    setConfirmation({ item });
  }

  const all = confirmation && "revision" in confirmation;
  const open = (item: PersonalMemory) => setDetail(item.id);
  const label = (item: PersonalMemory) => item.agent_name ?? scopeLabel(item);

  return <div className="memory-page resource-page">
    <PageHeader title="个人记忆" description="保存并管理仅归当前账号所有的事实和偏好。"
      actions={<Space wrap>
        <Button loading={exporting} onClick={() => void exportMemoryFile()}>导出记忆</Button>
        <Button type="primary" icon={<Plus size={16} />} onClick={() => setEditor("new")}>新建记忆</Button>
      </Space>} />
    {error && <Alert showIcon type="error" message={error} action={<Button onClick={refresh}>重试</Button>} />}
    <div className="memory-layout">
      <section className="resource-surface memory-directory" aria-labelledby="memory-list-title">
        <div className="memory-list-bar">
          <h2 id="memory-list-title">记忆 <span className="resource-count">{total} 条</span></h2>
          <Button danger disabled={!settings || pending || loading || !!error} onClick={() => {
            if (!settings) return;
            setActionError("");
            setConfirmation({ revision: settings.revision });
          }}>彻底清除</Button>
        </div>
        {!error && <ResourceCollection items={items} rowKey="id" loading={loading} empty={<Empty description="还没有个人记忆" />}
          serverPagination={{ current: page, total, pageSize: PAGE_SIZE, onChange: setPage }}
          columns={[
            { title: "标题", dataIndex: "title", render: (title: string, item) => <span className="memory-conflict-heading">
              <span className="memory-title">{title}</span>
              {item.pending_conflict && <Tag color="warning">待确认</Tag>}
            </span> },
            { title: "来源", render: (_, item) => sourceLabel(item) },
            { title: "使用范围", render: (_, item) => <>{label(item)} {item.state === "scope_unavailable" && <Tag color="warning">范围不可用</Tag>}</> },
            { title: "版本", render: (_, item) => `v${item.version}` },
            { title: "操作", render: (_, item) => <Button onClick={() => open(item)} aria-label={`查看 ${item.title}`}>查看</Button> },
          ]}
          renderCard={item => <ResourceCard icon={<NotebookPen size={18} aria-hidden />} title={item.title}
            meta={`${sourceLabel(item)} · v${item.version}`}
            tags={<><Tag>{label(item)}</Tag>{item.state === "scope_unavailable" && <Tag color="warning">范围不可用</Tag>}
              {item.pending_conflict && <Tag color="warning">待确认</Tag>}</>}
            actions={<Button onClick={() => open(item)} aria-label={`查看 ${item.title}`}>查看</Button>} />} />}
      </section>
      <aside className="resource-surface memory-preferences" aria-labelledby="memory-preferences-title">
        <h2 id="memory-preferences-title">记忆设置</h2>
        {settings ? <div className="memory-stack">
          <div className="memory-settings-row">
            <span>允许从历史提炼</span>
            <Switch aria-label="允许从历史提炼" checked={settings.allow_extraction} disabled={pending || loading || !!error}
              onChange={checked => checked ? editSources(true) : void toggle("allow_extraction", false)} />
          </div>
          <div className="memory-settings-row">
            <span>提炼来源 · {settings.extraction_agent_ids == null ? "全部 Agent" : `已选 ${settings.extraction_agent_ids.length} 个 Agent`}</span>
            <Button disabled={pending || loading || !!error} onClick={() => editSources(settings.allow_extraction)}>配置提炼来源</Button>
          </div>
          <div className="memory-settings-row">
            <span>允许检索与注入</span>
            <Switch aria-label="允许检索与注入" checked={settings.allow_use} disabled={pending || loading || !!error}
              onChange={checked => void toggle("allow_use", checked)} />
          </div>
          <Typography.Text type="secondary">提炼记忆默认用于来源 Agent。开启检索与注入后，匹配的记忆可用于新对话。</Typography.Text>
        </div> : loading && <Skeleton active paragraph={{ rows: 2 }} />}
      </aside>
    </div>
    {detail && <MemoryDetail key={detail} id={detail} onClose={() => setDetail(undefined)} onReviewed={refresh}
      onEdit={item => { setDetail(undefined); setEditor(item); }} onDelete={beginDelete} />}
    {editor && <MemoryEditor current={editor === "new" ? undefined : editor} onClose={() => setEditor(undefined)} onSaved={item => {
      setEditor(undefined);
      setDetail(item.id);
      setPage(1);
      refresh();
      void notify.success("记忆已保存");
    }} />}
    <Modal open={!!sourceDraft} title="配置提炼来源" okText={sourceDraft?.enable && !sourceDraft.baseline.allow_extraction ? "保存并开启" : "保存范围"}
      cancelText="取消" confirmLoading={pending} closable={!pending} maskClosable={!pending} keyboard={!pending}
      cancelButtonProps={{ disabled: pending }} okButtonProps={{ disabled: sourceDraft?.enable && sourceDraft.ids?.length === 0 }}
      onOk={() => void saveSources()} onCancel={() => setSourceDraft(undefined)}>
      {sourceDraft && <div className="memory-stack">
        {sourceError && <Alert type="error" message={sourceError} />}
        <Select aria-label="提炼来源范围" value={sourceDraft.ids === null ? "all" : "selected"}
          options={[{ value: "all", label: "全部 Agent" }, { value: "selected", label: "仅所选 Agent" }]}
          onChange={mode => setSourceDraft({ ...sourceDraft, ids: mode === "all" ? null : sourceDraft.baseline.extraction_agent_ids ?? [] })} />
        {sourceDraft.ids !== null && <AgentPicker multiple value={sourceDraft.ids} onChange={ids => setSourceDraft({ ...sourceDraft, ids })} />}
        <Typography.Text type="secondary">新范围适用于保存后发起的对话。已生成的记忆可在列表中管理。</Typography.Text>
      </div>}
    </Modal>
    <Modal open={!!confirmation} title={all ? "彻底清除个人记忆" : "删除记忆"} okText={all ? "确认清除" : "确认删除"}
      okButtonProps={{ danger: true, disabled: !!actionError }} cancelText="取消" confirmLoading={pending} closable={!pending} maskClosable={!pending}
      cancelButtonProps={{ disabled: pending }} onOk={() => void remove()} onCancel={() => { setConfirmation(undefined); if (actionError) { setDetail(undefined); refresh(); } }}>
      <p>{all ? "将永久删除本账号的全部个人记忆及更正历史。" : "将永久删除这条记忆及其更正历史。"}</p>
      {actionError && <Alert type="error" message={actionError} description="关闭此窗口并重新确认操作。" />}
    </Modal>
  </div>;
}
