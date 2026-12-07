import { useState } from "react";
import { Alert, Button, Checkbox, Drawer, Empty, Input, Space, Tag, Typography } from "antd";
import { ApiError, applyAgentToolUpgrades, applyMcpSync, previewAgentToolUpgrades, previewMcpSync,
  type AgentToolUpgradePreview, type AgentToolUpgradeRequest, type DiscoveredTool, type McpBatchResult, type McpSyncPreview, type McpSyncRequest } from "./api";
import { createClientId } from "./browser-compat";

import "./styles/mcp-tool-sync.css";

const text = (error: unknown) => error instanceof Error ? error.message : "操作失败";
const changeNames: Record<string, string> = { description: "远端描述变化", schema: "参数结构变化", input_schema: "参数结构变化", annotations: "远端声明变化", mcp_annotations: "远端声明变化",
  execution_config: "连接或凭据变化", revoked_config: "历史配置已撤销", mcp_config: "执行配置变化", credential_sharing: "凭据共享变化", share_credentials: "凭据共享变化",
  approval_mode: "审批策略变化", effect: "动作性质变化", disabled: "工具已停用", access: "授权变化" };
const stateNames = { added: "新增", changed: "有变化", removed: "远端已移除", unchanged: "无变化" };
function SchemaDiff({ previous, current }: { previous: unknown; current: unknown }) {
  return <details><summary>查看参数结构差异</summary><Typography.Paragraph>原版本</Typography.Paragraph>
    <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify(previous, null, 2)}</pre>
    <Typography.Paragraph>目标版本</Typography.Paragraph><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify(current, null, 2)}</pre></details>;
}
function Results({ items }: { items?: McpBatchResult["items"] }) {
  if (!items?.length) return null;
  return <Space direction="vertical" style={{ width: "100%" }}>{items.map((row, index) => <Alert key={index} showIcon
    type={row.status === "failed" ? "error" : "success"} message={`${row.remote_name || `Tool #${row.tool_id}`} · ${row.status === "failed" ? "未完成" : row.status === "disabled" ? "已停用" : "已完成"}`}
    description={row.message || (row.version ? `版本 v${row.version}` : undefined)} />)}</Space>;
}

const maxSyncSelections = 128;

type AddProgress = {
  remaining: string[];
  items: McpBatchResult["items"];
  pending?: McpSyncRequest;
};

export function McpAddDiscoveredTools({ connectionId, connectionVersion, tools, disabled, onChanged }: {
  connectionId: number;
  connectionVersion: number;
  tools: DiscoveredTool[];
  disabled: boolean;
  onChanged: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [adding, setAdding] = useState(false);
  const [progress, setProgress] = useState<AddProgress | null>(null);
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);

  async function add(resume?: AddProgress) {
    let current: AddProgress = resume ?? { remaining: tools.map(tool => tool.name), items: [] };
    setOpen(true);
    setAdding(true);
    setError("");
    setStale(false);
    setProgress(current);
    try {
      while (current.remaining.length) {
        if (!current.pending) {
          const plan = await previewMcpSync(connectionId);
          if (plan.connection_version !== connectionVersion) {
            setError("连接已更新，请重新发现工具后再添加。");
            setStale(true);
            break;
          }
          const names = new Set(current.remaining);
          const additions = plan.items.filter(row => row.state === "added" && names.has(row.remote_name));
          current = { ...current, remaining: additions.map(row => row.remote_name) };
          if (!additions.length) break;
          current.pending = {
            request_id: createClientId(),
            expected_version: plan.connection_version,
            preview_hash: plan.preview_hash,
            selections: additions.slice(0, maxSyncSelections).map(row => ({
              remote_name: row.remote_name, tool_id: null, expected_version: null, action: "publish",
            })),
          };
        }
        const result = await applyMcpSync(connectionId, current.pending);
        const submitted = new Set(current.pending.selections.map(row => row.remote_name));
        current = {
          remaining: current.remaining.filter(name => !submitted.has(name)),
          items: [...current.items, ...result.items],
        };
        setProgress(current);
      }
    } catch (failure) {
      const conflict = failure instanceof ApiError && failure.status === 409;
      setStale(conflict);
      setError(conflict ? `${text(failure)}。请重新发现工具后再添加。` : text(failure));
    } finally {
      setProgress(current);
      setAdding(false);
      onChanged();
    }
  }

  const succeeded = progress?.items.filter(row => row.status === "published").length ?? 0;
  const failed = progress?.items.filter(row => row.status === "failed").length ?? 0;
  return <>
    <Button type="primary" loading={adding} disabled={disabled || stale}
      onClick={() => void add(error && progress ? progress : undefined)}>一键添加全部</Button>
    <Drawer rootClassName="resource-editor" title="批量添加 MCP 工具" open={open} width="min(100vw, 680px)" zIndex={1300}
      closable={!adding} keyboard={!adding} maskClosable={!adding} onClose={() => { if (!adding) setOpen(false); }}>
      <Space direction="vertical" size={12} style={{ width: "100%" }}>
        {adding && <Typography.Text role="status">正在添加工具，已添加 {succeeded} 个…</Typography.Text>}
        {error && <Alert type="error" showIcon message={error} />}
        {!adding && !error && <Alert type={failed ? "warning" : "success"} showIcon
          message={failed ? `已添加 ${succeeded} 个工具，${failed} 个未完成` : succeeded ? `已添加 ${succeeded} 个工具` : "没有待添加的工具"} />}
        <Results items={progress?.items} />
        {!adding && error && !stale && progress && <Button type="primary" onClick={() => void add(progress)}>重试批量添加</Button>}
      </Space>
    </Drawer>
  </>;
}

export function McpConnectionSync({ connectionId, toolId, onChanged, disabled = false }: {
  connectionId: number;
  toolId?: number;
  onChanged: () => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false), [plan, setPlan] = useState<McpSyncPreview | null>(null);
  const [selected, setSelected] = useState<string[]>([]), [reasons, setReasons] = useState<Record<string, string>>({});
  const [writes, setWrites] = useState<Record<string, boolean>>({}), [loading, setLoading] = useState(false), [saving, setSaving] = useState(false);
  const [error, setError] = useState(""), [result, setResult] = useState<McpBatchResult | null>(null), [pending, setPending] = useState<McpSyncRequest | null>(null);
  const rows = plan?.items.filter(row => toolId === undefined || row.tool_id === toolId) || [];
  const key = (row: { tool_id: number | null; remote_name: string }) => `${row.tool_id || "new"}:${row.remote_name}`;
  async function preview() {
    setOpen(true); setLoading(true); setError("");
    try { setPlan(await previewMcpSync(connectionId)); setSelected([]); setResult(null); setPending(null); setReasons({}); setWrites({}); }
    catch (failure) { setPlan(null); setError(text(failure)); }
    finally { setLoading(false); }
  }
  async function confirm() {
    if (!plan) return;
    const body = pending || { request_id: createClientId(), expected_version: plan.connection_version, preview_hash: plan.preview_hash,
      selections: rows.filter(row => selected.includes(key(row))).map(row => ({ tool_id: row.tool_id, remote_name: row.remote_name,
        expected_version: row.current_version, action: row.state === "removed" ? "disable" as const : "publish" as const,
        ...(reasons[key(row)] ? { read_only_reason: reasons[key(row)] } : {}), ...(writes[key(row)] ? { effect: "write" as const, recovery_policy: "manual" as const } : {}) })) };
    setPending(body); setSaving(true); setError("");
    try { setResult(await applyMcpSync(connectionId, body)); setPending(null); onChanged(); }
    catch (failure) { setError(`${text(failure)}。可重试本次提交；状态已变化时请重新预览。`); }
    finally { setSaving(false); }
  }
  return <><Button loading={loading} disabled={disabled || saving} onClick={() => void preview()}>{toolId === undefined ? "一键检查更新" : "检查更新"}</Button><Drawer rootClassName="resource-editor" title="MCP 工具同步预览" open={open} width="min(100vw, 680px)" zIndex={1300}
    onClose={() => { if (!saving) setOpen(false); }}><Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Typography.Paragraph>选择后才发布新版本；新工具默认私有，需再关联 Agent。已有 Agent 和历史运行保留原工具版本。远端移除项确认后停用并停止相关运行。</Typography.Paragraph>
      <Button loading={loading} disabled={saving} onClick={() => void preview()}>重新预览</Button>{error && <Alert type="error" showIcon message={error} />}
      {!loading && !result && rows.map(row => <div className="resource-surface" key={key(row)}>
        <Checkbox disabled={saving || Boolean(pending) || row.state === "unchanged"} checked={selected.includes(key(row))}
          onChange={event => setSelected(current => event.target.checked ? [...current, key(row)] : current.filter(value => value !== key(row)))}>
          {row.display_name} · {stateNames[row.state]}{row.current_version ? ` · v${row.current_version}` : ""}</Checkbox>
        <p>远端函数：{row.remote_name}</p><Space wrap>{row.changes.map(value => <Tag key={value}>{changeNames[value] || value}</Tag>)}</Space>
        {row.requires_read_confirmation && <><Alert type="warning" showIcon message="执行定义变化，保留只读需重新确认" />
          <Input aria-label={`${row.display_name} 只读确认理由`} disabled={saving || Boolean(pending)} value={reasons[key(row)] || ""}
            placeholder="填写已核对只读性质的理由" onChange={event => setReasons(current => ({ ...current, [key(row)]: event.target.value }))} /></>}
        {(row.requires_read_confirmation || row.requires_idempotency_verification) && <Checkbox disabled={saving || Boolean(pending)} checked={writes[key(row)] || false}
          onChange={event => setWrites(current => ({ ...current, [key(row)]: event.target.checked }))}>改按普通写发布，调用前审批</Checkbox>}
        {row.requires_idempotency_verification && <Typography.Paragraph type="warning">新版本需重新验收幂等恢复契约；也可改按普通写发布。</Typography.Paragraph>}
        {row.changes.includes("description") && <details>
          <summary>查看远端描述差异</summary>
          <Typography.Paragraph className="mcp-sync-description">原版本 {row.previous_description || "无描述"}</Typography.Paragraph>
          <Typography.Paragraph className="mcp-sync-description">远端版本 {row.description || "无描述"}</Typography.Paragraph>
        </details>}
        <SchemaDiff previous={row.previous_schema} current={row.schema} />
      </div>)}
      {plan && !loading && !rows.length && <Empty description={toolId === undefined ? "没有远端或已绑定工具" : "该工具已不在此连接下，请刷新工具目录"} />}
      {!result && <Button type="primary" loading={saving} disabled={loading || (!pending && !selected.length)} onClick={() => void confirm()}>{pending ? "重试本次提交" : "确认发布或停用所选工具"}</Button>}
      <Results items={result?.items} />{result && <Typography.Paragraph>未完成项修复后请重新预览；成功项已保存。Agent 版本升级需在 Agent 详情中单独确认。</Typography.Paragraph>}
    </Space></Drawer></>;
}
export function AgentToolUpgrades({ agentId, onChanged, disabled = false, showPinnedVersions = false }: {
  agentId: number; onChanged: () => void; disabled?: boolean; showPinnedVersions?: boolean;
}) {
  const [plan, setPlan] = useState<AgentToolUpgradePreview | null>(null), [selected, setSelected] = useState<number[]>([]);
  const [error, setError] = useState(""), [loading, setLoading] = useState(false), [saving, setSaving] = useState(false);
  const [pending, setPending] = useState<AgentToolUpgradeRequest | null>(null), [result, setResult] = useState<McpBatchResult | null>(null);
  async function preview() {
    setLoading(true); setError("");
    try { setPlan(await previewAgentToolUpgrades(agentId)); setSelected([]); setResult(null); setPending(null); }
    catch (failure) { setPlan(null); setError(text(failure)); }
    finally { setLoading(false); }
  }
  async function confirm() {
    if (!plan) return;
    const body = pending || { request_id: crypto.randomUUID(), expected_version: plan.agent_version, preview_hash: plan.preview_hash,
      selections: plan.items.filter(row => selected.includes(row.tool_id)).map(row => ({ tool_id: row.tool_id, expected_version: row.current_version, target_version: row.target_version })) };
    setPending(body); setSaving(true); setError("");
    try { setResult(await applyAgentToolUpgrades(agentId, body)); setPending(null); onChanged(); }
    catch (failure) { setError(`${text(failure)}。可重试本次提交，或重新预览。`); }
    finally { setSaving(false); }
  }
  return <Space direction="vertical" size={12} style={{ width: "100%", marginTop: 20 }}><Button loading={loading} disabled={disabled || saving} onClick={() => void preview()}>{showPinnedVersions ? "检查已绑定工具版本" : "检查工具版本更新"}</Button>
    {error && <Alert type="error" showIcon message={error} />}{plan && !result && plan.items.filter(row => row.changed).map(row => <div className="resource-surface" key={row.tool_id}>
      <Checkbox disabled={saving || Boolean(pending) || row.callability.status === "blocked"} checked={selected.includes(row.tool_id)} onChange={event =>
        setSelected(current => event.target.checked ? [...current, row.tool_id] : current.filter(id => id !== row.tool_id))}>{row.display_name} · v{row.current_version} → v{row.target_version}</Checkbox>
      <Typography.Paragraph>{row.callability.message}</Typography.Paragraph><Space wrap>{row.changes.map(value => <Tag key={value}>{changeNames[value] || value}</Tag>)}</Space>
      <SchemaDiff previous={row.previous_schema} current={row.schema} /></div>)}
    {showPinnedVersions && plan && !result && plan.items.some(row => !row.changed) && <ul className="studio-pinned-tools">
      {plan.items.filter(row => !row.changed).map(row => <li key={row.tool_id}>
        <Typography.Text strong>{row.display_name}</Typography.Text>
        <Typography.Text type="secondary"> · 已绑定 v{row.current_version} · {row.callability.message}</Typography.Text>
      </li>)}
    </ul>}
    {plan && !plan.items.some(row => row.changed) && <Typography.Paragraph>已关联工具暂无版本更新。</Typography.Paragraph>}
    {plan && !result && <Button type="primary" disabled={disabled || (!pending && !selected.length)} loading={saving} onClick={() => void confirm()}>{pending ? "重试工具升级" : "确认升级所选工具"}</Button>}
    <Results items={result?.items} />
  </Space>;
}
