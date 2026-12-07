import { useEffect, useState } from "react";
import { App as AntApp, Alert, Button, Drawer, Empty, Input, Popconfirm, Select, Space, Switch, Tag, Typography } from "antd";
import { Plug, Plus, RefreshCw } from "lucide-react";
import { createMcpConnection, deleteMcpConnection, discoverMcpConnection, listMcpConnections, listMcpConnectionCatalog, listMcpStdioProfiles, toolDisplayName, updateMcpConnection, finishMcpOAuth, revokeMcpOAuth, startMcpOAuth,
  type DiscoveredTool, type McpConnection, type McpConnectionDraft, type UserTool } from "./api";

import { useResourceQuery } from "./hooks/useResourceQuery";
import { McpAddDiscoveredTools, McpConnectionSync } from "./McpToolSync";
import { McpConnectionShares } from "./McpConnectionAccess";
import { EnabledStatus } from "./components/ResourcePage";
import "./styles/mcp-connections.css";

type Draft = { item: McpConnection | null; name: string; transport: "streamable_http" | "stdio"; url: string; profile: string; stateful: boolean;
  args: string; env: string; token: string; shared: boolean; enabled: boolean; clear: boolean; authType: NonNullable<McpConnectionDraft["auth_type"]>; issuer: string; clientId: string; keyHeader: string; headers: string; secrets: string; approvalMode: "writes" | "always" | "never" };
const blank = (): Draft => ({ item: null, name: "", transport: "streamable_http", url: "", profile: "", stateful: true, args: "[]", env: "{}", token: "", shared: false, enabled: true, clear: false, authType: "bearer", issuer: "", clientId: "", keyHeader: "X-API-Key", headers: "", secrets: "{}", approvalMode: "writes" });
const errorText = (error: unknown) => error instanceof Error ? error.message : "操作失败";

type Props = {
  userId: number;
  tools: UserTool[];
  catalogLoading: boolean;
  catalogError: string;
  onRefreshTools: () => void;
  onPublishTool: (connection: McpConnection, tool: DiscoveredTool) => void;
  onOpenTool: (tool: UserTool) => void;
};

export default function McpConnections({ userId, tools, catalogLoading, catalogError, onRefreshTools, onPublishTool, onOpenTool }: Props) {
  const { message } = AntApp.useApp();
  const { data: items, loading, error: listError, refresh: reload } = useResourceQuery(listMcpConnections, []);
  const { data: connectionCatalog, refresh: refreshCatalog } = useResourceQuery(listMcpConnectionCatalog, []);
  const sharedOAuth = connectionCatalog.filter(item => !item.can_edit && item.requires_oauth);
  const { data: profiles, error: profileError } = useResourceQuery(listMcpStdioProfiles, []);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [discovery, setDiscovery] = useState<{ connection: McpConnection; tools: DiscoveredTool[] } | null>(null);
  const [discovering, setDiscovering] = useState<number | null>(null);
  const [authorizing, setAuthorizing] = useState<number | null>(null);
  useEffect(() => {
    const url = new URL(window.location.href);
    const state = url.searchParams.get("state");
    const code = url.searchParams.get("code");
    const denied = url.searchParams.has("error");
    if (!state || (!code && !denied)) return;

    const pending = sessionStorage.getItem("yp.mcp.oauth")?.split(":");
    const connectionId = pending?.[0] === state ? Number(pending[1]) : 0;
    if (connectionId) sessionStorage.removeItem("yp.mcp.oauth");
    const issuer = url.searchParams.get("iss") ?? undefined;
    for (const field of ["state", "code", "error", "error_description", "error_uri", "iss"]) url.searchParams.delete(field);
    window.history.replaceState(window.history.state, "", url);
    if (!Number.isSafeInteger(connectionId) || connectionId < 1 || !code || denied) {
      setError("OAuth 授权未完成，请从当前连接重新发起");
      return;
    }
    setAuthorizing(connectionId);
    void finishMcpOAuth(connectionId, { oauth_code: code, oauth_state: state, issuer })
      .then(() => message.success("MCP 用户授权成功"))
      .catch(failure => setError(errorText(failure)))
      .finally(() => setAuthorizing(null));
  }, [message]);

  async function authorize(connectionId: number) {
    setError("");
    setAuthorizing(connectionId);
    try {
      const { authorization_url } = await startMcpOAuth(connectionId);
      const target = new URL(authorization_url);
      const state = target.searchParams.get("state");
      const callback = target.searchParams.get("redirect_uri");
      if (!state || !callback || target.protocol !== "https:" || new URL(callback).origin !== window.location.origin) {
        throw new Error("OAuth 回调需要使用当前站点的 HTTPS 地址");
      }
      sessionStorage.setItem("yp.mcp.oauth", `${state}:${connectionId}`);
      window.location.assign(target.href);
    } catch (failure) {
      setError(errorText(failure));
      setAuthorizing(null);
    }
  }

  const ownedMcpTools = tools.filter(tool => tool.owner_id === userId && tool.kind === "mcp");
  const update = (change: Partial<Draft>) => setDraft(current => current ? { ...current, ...change } : current);
  async function save() {
    if (!draft) return;
    setSaving(true); setSaveError("");
    try {
      if (!draft.name.trim()) throw new Error("请填写连接名称");
      const body: McpConnectionDraft = { name: draft.name.trim(), transport: draft.transport, enabled: draft.enabled, share_credentials: draft.shared, approval_mode: draft.approvalMode };
      if (draft.transport === "streamable_http") {
        body.url = draft.url.trim();
        body.stateful = draft.stateful;
        body.auth_type = draft.authType;
        if (draft.authType === "api_key") body.api_key_header = draft.keyHeader;
        if (draft.token && draft.authType === "bearer") body.bearer_token = draft.token;
        if (draft.token && draft.authType === "api_key") body.api_key = draft.token;
        if (draft.authType === "oauth") {
          body.share_credentials = false;
          body.oauth_issuer = draft.issuer.trim();
          body.oauth_client_id = draft.clientId.trim();
          body.headers = {};
        } else {
          if (draft.headers.trim()) body.headers = JSON.parse(draft.headers);
          body.sensitive_headers = JSON.parse(draft.secrets);
        }
        for (const [label, values] of [["普通 Headers", body.headers], ["敏感 Headers", body.sensitive_headers]] as const) {
          if (values != null && (typeof values !== "object" || Array.isArray(values))) throw new Error(`${label} 须为 JSON 对象`);
        }
      } else {
        body.stdio_profile = draft.profile;
        const args: unknown = JSON.parse(draft.args), env: unknown = JSON.parse(draft.env);
        if (!Array.isArray(args) || !args.every(item => typeof item === "string")) throw new Error("启动参数必须是 JSON 字符串数组");
        if (!env || Array.isArray(env) || typeof env !== "object" || !Object.values(env).every(value => typeof value === "string")) throw new Error("环境变量必须是 JSON 字符串对象");
        body.args = args; body.env = env as Record<string, string>;
      }
      if (draft.item) await updateMcpConnection(draft.item.id, { ...body, expected_version: draft.item.version, clear_credentials: draft.clear });
      else await createMcpConnection(body);
      setDraft(null); setDiscovery(null); setError(""); await reload(); onRefreshTools(); message.success("MCP 连接已保存");
    } catch (failure) { setSaveError(failure instanceof SyntaxError ? "参数、环境变量或 Headers 不是有效 JSON" : errorText(failure)); }
    finally { setSaving(false); }
  }
  function edit(item: McpConnection) {
    setSaveError(""); setDraft({ item, name: item.name, transport: item.transport, url: item.url || "", profile: item.stdio_profile || "", stateful: item.stateful ?? true,
      args: JSON.stringify(item.args, null, 2), env: "{}", token: "", shared: item.share_credentials, enabled: item.enabled, clear: false, authType: item.auth_type || (item.has_credentials ? "bearer" : "none"), issuer: item.oauth_issuer || "", clientId: item.oauth_client_id || "", keyHeader: item.api_key_header || "X-API-Key", headers: "", secrets: "{}", approvalMode: item.approval_mode || "writes" });
  }
  return <section className="resource-surface mcp-directory" aria-label="MCP 连接管理" aria-busy={loading}>
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <div className="mcp-directory-toolbar">
          <span className="resource-count">{!listError && (!loading || items.length > 0) ? `${items.length} 条连接` : "连接目录"}</span>
          <Space wrap>
            <Button icon={<RefreshCw size={16} />} loading={loading} onClick={() => { setError(""); void reload(); void refreshCatalog(); onRefreshTools(); }}>刷新连接</Button>
            <Button type="primary" icon={<Plus size={16} />} onClick={() => { setSaveError(""); setDraft(blank()); }}>新建 MCP 连接</Button>
          </Space>
        </div>
        {listError && <Alert type="error" showIcon message={listError} action={<Button size="small" onClick={reload}>重试</Button>} />}
        {error && <Alert type="error" showIcon message={error} />}
        {loading && !items.length && <Typography.Text role="status">正在加载 MCP 连接…</Typography.Text>}
        {!loading && !listError && !items.length && !sharedOAuth.length && <Empty description="尚未配置 MCP 连接" />}
        {items.map(item => <article className="mcp-connection-row" aria-label={item.name} key={item.id}>
          <header className="mcp-connection-heading">
            <div className="mcp-connection-identity">
              <span className="resource-icon"><Plug size={17} aria-hidden /></span>
              <div><h2>{item.name}</h2><p>{item.url || item.stdio_profile}</p></div>
            </div>
            <Space wrap size="small"><Tag>{item.transport === "stdio" ? "stdio" : "Streamable HTTP"}</Tag>
              <Tag>v{item.version}</Tag><EnabledStatus enabled={item.enabled} /></Space>
          </header>
          <Space wrap className="mcp-row-actions"><Button onClick={() => edit(item)}>编辑连接</Button><McpConnectionShares connection={item} />
            {item.auth_type === "oauth" && <>
              <Button disabled={!item.enabled || authorizing !== null && authorizing !== item.id} loading={authorizing === item.id}
                onClick={() => void authorize(item.id)}>授权当前用户</Button>
              <Popconfirm title="撤销会停止当前用户的相关运行，确定撤销？" onConfirm={async () => {
                try {
                  await revokeMcpOAuth(item.id);
                  setDiscovery(null);
                  message.success("已撤销 MCP 用户授权");
                } catch (failure) {
                  setError(errorText(failure));
                }
              }}><Button disabled={!item.enabled || authorizing !== null}>撤销我的授权</Button></Popconfirm>
            </>}
            <Button disabled={!item.enabled || discovering !== null} loading={discovering === item.id} onClick={async () => {
              setDiscovering(item.id); setDiscovery(null); setError("");
              try { const found = await discoverMcpConnection(item.id); setDiscovery({ connection: item, tools: found }); }
              catch (failure) { setError(errorText(failure)); } finally { setDiscovering(null); }
            }}>测试连接并发现工具</Button>
            <McpConnectionSync connectionId={item.id} onChanged={onRefreshTools} disabled={!item.enabled || discovering === item.id} />
            <Popconfirm title="删除连接会停止相关运行，确定删除？" onConfirm={async () => {
              try { await deleteMcpConnection(item.id); setDiscovery(null); await reload(); onRefreshTools(); } catch (failure) { setError(errorText(failure)); }
            }}><Button danger>删除连接</Button></Popconfirm>
          </Space>
          {discovery?.connection.id === item.id && discovery.connection.version === item.version && <Space direction="vertical" size={12} className="mcp-discovered">
            <Alert type="success" showIcon message={discovery.tools.length ? `已发现 ${discovery.tools.length} 个远端函数` : "连接成功，未发现远端函数"} />
            {discovery.tools.length > 0 && <McpAddDiscoveredTools connectionId={item.id} connectionVersion={discovery.connection.version}
              tools={discovery.tools} disabled={!item.enabled} onChanged={onRefreshTools} />}
            {catalogError && <Alert type="warning" showIcon message={`无法核对工具发布状态：${catalogError}`}
              action={<Button onClick={onRefreshTools}>重试目录</Button>} />}
            {discovery.tools.map(tool => {
              const published = ownedMcpTools.filter(candidate => candidate.mcp_connection_id === item.id && candidate.mcp_tool_name === tool.name);
              return <div className="mcp-discovered-tool" key={tool.name}>
                <Space wrap><Typography.Text strong style={{ overflowWrap: "anywhere" }}>{tool.name}</Typography.Text>
                  {published.length > 0 && <Tag color="success">已发布</Tag>}</Space>
                {tool.description && <Typography.Paragraph style={{ overflowWrap: "anywhere", whiteSpace: "pre-wrap" }}>{tool.description}</Typography.Paragraph>}
                {published.map(candidate => <div key={candidate.id}><Space wrap>
                  <Typography.Text>{toolDisplayName(candidate)} · v{candidate.current_version}{candidate.enabled ? "" : " · 已停用"}</Typography.Text>
                  <Button onClick={() => onOpenTool(candidate)}>查看工具</Button>
                  <McpConnectionSync connectionId={item.id} toolId={candidate.id} onChanged={onRefreshTools} />
                </Space></div>)}
                {!published.length && <Button type="primary" loading={catalogLoading} disabled={!item.enabled || Boolean(catalogError)}
                  onClick={() => onPublishTool(item, tool)}>发布为工具</Button>}
              </div>;
            })}
          </Space>}
        </article>)}
        {sharedOAuth.map(item => <article className="mcp-connection-row" aria-label={item.name} key={item.id}>
          <header className="mcp-connection-heading"><h2>{item.name}</h2><Tag>指定共享</Tag></header>
          <Space wrap className="mcp-row-actions">
            <Button disabled={!item.enabled || authorizing !== null && authorizing !== item.id} loading={authorizing === item.id}
              onClick={() => void authorize(item.id)}>授权当前用户</Button>
            <Popconfirm title="撤销会停止当前用户的相关运行，确定撤销？" onConfirm={async () => {
              try {
                await revokeMcpOAuth(item.id);
                message.success("已撤销 MCP 用户授权");
              } catch (failure) {
                setError(errorText(failure));
              }
            }}><Button disabled={!item.enabled || authorizing !== null}>撤销我的授权</Button></Popconfirm>
          </Space>
        </article>)}
      </Space>
    <Drawer rootClassName="resource-editor" title={draft?.item ? "编辑 MCP 连接" : "新建 MCP 连接"} open={draft !== null} width="min(100vw, 560px)" onClose={() => { if (!saving) setDraft(null); }}
      extra={<Button type="primary" loading={saving} onClick={() => void save()}>保存连接</Button>}>
      {draft && <Space direction="vertical" size={16} style={{ width: "100%" }}>
        {saveError && <Alert type="error" showIcon message={saveError} />}
        <label>连接名称<Input aria-label="连接名称" value={draft.name} onChange={event => update({ name: event.target.value })} maxLength={64} /></label>
        <label>传输方式<Select aria-label="MCP 传输方式" style={{ width: "100%" }} value={draft.transport}
          onChange={transport => update({ transport, token: "", env: "{}", headers: "", secrets: "{}" })} options={[{ value: "streamable_http", label: "Streamable HTTP" }, { value: "stdio", label: "stdio（受控容器）" }]} /></label>
        {draft.transport === "streamable_http" ? <>
          <label>MCP 地址<Input aria-label="连接 MCP 地址" value={draft.url} placeholder="http://example.com:8080/mcp 或 https://example.com/mcp" onChange={event => update({ url: event.target.value })} /></label>
          <Typography.Text type="secondary">支持 HTTP/HTTPS、公网、内网及本机地址和自定义端口，凭据请填写在下方独立字段中。</Typography.Text>
          <label className="resource-switch-row">保留服务端会话状态<Switch aria-label="保留服务端会话状态" checked={draft.stateful} onChange={stateful => update({ stateful })} /></label>
          <Typography.Text type="secondary">浏览器和长事务等依赖会话状态的服务应开启。确认服务无需保留会话状态后可关闭，连接失效时将重新建立会话。</Typography.Text>
          <label>鉴权方式<Select aria-label="MCP 鉴权方式" style={{ width: "100%" }} value={draft.authType} onChange={authType => update({ authType, token: "" })}
            options={[{ value: "none", label: "无主密钥" }, { value: "bearer", label: "Bearer" }, { value: "api_key", label: "API Key" }, { value: "oauth", label: "OAuth 2.1" }]} /></label>
          {draft.authType === "api_key" && <label>API Key Header<Input aria-label="API Key Header 名称" value={draft.keyHeader} onChange={event => update({ keyHeader: event.target.value })} /></label>}
          {(draft.authType === "bearer" || draft.authType === "api_key") && <label>{draft.authType === "bearer" ? "Bearer 凭据" : "API Key"}<Input.Password aria-label={draft.authType === "bearer" ? "连接 Bearer 凭据" : "连接 API Key"}
            autoComplete="new-password" value={draft.token} placeholder={draft.item?.has_credentials ? "留空保留当前凭据" : "填写密钥后可发现工具"} onChange={event => update({ token: event.target.value })} /></label>}
          {draft.authType === "oauth" ? <>
            <label>OAuth 发行方<Input value={draft.issuer} maxLength={512} placeholder="https://auth.example.com" onChange={event => update({ issuer: event.target.value })} /></label>
            <label>公共客户端 ID<Input value={draft.clientId} maxLength={256} onChange={event => update({ clientId: event.target.value })} /></label>
          </> : <>
          <label>普通 Headers（JSON 对象）<Input.TextArea aria-label="普通 MCP Headers" value={draft.headers} rows={3} placeholder='留空保留；{} 清空，例如 {"X-Tenant":"team-a"}' onChange={event => update({ headers: event.target.value })} /></label>
          <label>敏感 Headers（JSON 对象）<Input.TextArea aria-label="敏感 MCP Headers" value={draft.secrets} autoComplete="off" rows={3} onChange={event => update({ secrets: event.target.value })} /></label>
          <Typography.Text type="secondary">普通已配置：{draft.item?.header_names?.join("、") || "无"}；敏感已配置：{draft.item?.sensitive_header_names?.join("、") || "无"}。只显示名称；敏感字段值为 null 时删除该项，空对象保留。密钥或租户 Headers 变化后，旧配置失效，需同步重新发布工具。</Typography.Text>
          </>}
        </> : <>
          {profileError && <Alert type="error" showIcon message={profileError} />}
          <label>启动配置<Select aria-label="stdio 启动配置" style={{ width: "100%" }} value={draft.profile || undefined} onChange={profile => update({ profile })}
            options={profiles.map(profile => ({ value: profile.name, label: profile.name }))} /></label>
          {!profiles.length && <Alert type="info" showIcon message="请管理员先配置 stdio 固定镜像与启动命令，再创建连接。" />}
          <label>追加参数（JSON 数组）<Input.TextArea aria-label="stdio 追加参数" value={draft.args} rows={3} onChange={event => update({ args: event.target.value })} /></label>
          <label>凭据环境变量（JSON 对象）<Input.TextArea aria-label="stdio 凭据环境变量" autoComplete="off" value={draft.env} rows={4} onChange={event => update({ env: event.target.value })} /></label>
          <Typography.Text type="secondary">允许的键：{profiles.find(profile => profile.name === draft.profile)?.env_keys.join("、") || "无"}。环境变量加密保存，不回显；空对象保留已有凭据。容器不访问网络或宿主机业务目录。</Typography.Text>
        </>}
        {draft.item && !(draft.transport === "streamable_http" && draft.authType === "oauth") && <label className="resource-switch-row">清除凭据并撤销历史版本<Switch aria-label="清除连接凭据" checked={draft.clear} onChange={clear => update({ clear })} /></label>}
        <label>默认审批策略<Select aria-label="连接默认审批策略" style={{ width: "100%" }} value={draft.approvalMode}
          onChange={approvalMode => update({ approvalMode })} options={[{ value: "writes", label: "写入和未知操作需审批（默认）" }, { value: "always", label: "每次调用均审批" }, { value: "never", label: "无需审批（强制约束除外）" }]} /></label>
        <Typography.Text type="secondary">审批以工具覆盖或连接默认配置为准，幂等契约仅用于恢复。部署、本轮要求及他人使用可强制审批；收紧策略会停止原先免审批的相关运行。</Typography.Text>
        {!(draft.transport === "streamable_http" && draft.authType === "oauth") && <label className="resource-switch-row">允许公开工具使用连接凭据<Switch aria-label="共享 MCP 连接凭据" checked={draft.shared} onChange={shared => update({ shared })} /></label>}
        <label className="resource-switch-row">启用连接<Switch aria-label="启用 MCP 连接" checked={draft.enabled} onChange={enabled => update({ enabled })} /></label>
      </Space>}
    </Drawer>
  </section>;
}
