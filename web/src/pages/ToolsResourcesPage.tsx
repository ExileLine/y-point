import {
  App as AntdApp,
  AutoComplete,
  Button,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
} from "antd";
import { Pencil, Play, Plus, RefreshCw, Trash2, Upload, Wrench } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";

import {
  ApiError,
  fetchSandboxStatus,
  getCachedUser,
  request,
  type PaginatedResult,
  type ToolTestRunResult,
} from "../api";
import { StatusBadge } from "../components/StatusBadge";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

interface ToolRow {
  tool_uid: string;
  code: string;
  name: string;
  description: string;
  source_type: string;
  execution_type: string;
  risk_level: string;
  callability: string;
  input_schema_json: Record<string, unknown>;
  execution_config_json: Record<string, unknown>;
  default_requires_approval: boolean;
  allow_auto_match: boolean;
  tags_json: string[];
  timeout_seconds: number;
  is_enabled: boolean;
  is_builtin: boolean;
  is_shared?: boolean;
  can_manage?: boolean;
}

interface CachedMcpTool {
  name: string;
  description?: string;
}

interface McpRow {
  mcp_uid: string;
  code: string;
  name: string;
  description: string | null;
  transport_type: string;
  endpoint_url: string | null;
  command_json: Record<string, unknown> | null;
  auth_type: string;
  auth_config_masked: string | null;
  has_auth_config: boolean;
  timeout_seconds: number;
  health_state: string;
  cached_tools_json: CachedMcpTool[];
  default_requires_approval: boolean;
  allow_auto_match: boolean;
  is_enabled: boolean;
  is_shared?: boolean;
  can_manage?: boolean;
}

const DEFAULT_TOOL_SCHEMA_TEXT = JSON.stringify(
  {
    type: "object",
    properties: {
      query: { type: "string", description: "检索关键词或查询参数" },
    },
    required: ["query"],
  },
  null,
  2,
);

const DEFAULT_PYTHON_SCRIPT = `import json
import sys

# Y-Point 会将模型传入的参数以 JSON 形式写入 stdin
raw = sys.stdin.read().strip()
args = json.loads(raw) if raw else {}

query = args.get("query", "")
result = {
    "ok": True,
    "echo": query,
    "length": len(str(query)),
}
print(json.dumps(result, ensure_ascii=False))
`;

const DEFAULT_SHELL_SCRIPT = `#!/usr/bin/env bash
set -euo pipefail

# Y-Point 会将参数 JSON 通过 stdin 传入，且可通过 YP_ARGS_FILE 读取
payload="$(cat)"
echo "received: \${payload}"
`;

function renderExecTypeTag(executionType: string, isBuiltin: boolean) {
  if (isBuiltin) return <Tag style={{ marginInlineEnd: 0 }}>内置</Tag>;
  if (executionType === "python_script") {
    return (
      <Tag color="green" style={{ marginInlineEnd: 0 }}>
        Python
      </Tag>
    );
  }
  if (executionType === "shell_script") {
    return (
      <Tag color="purple" style={{ marginInlineEnd: 0 }}>
        Shell
      </Tag>
    );
  }
  return (
    <Tag color="blue" style={{ marginInlineEnd: 0 }}>
      HTTP
    </Tag>
  );
}

export default function ToolsResourcesPage() {
  const { message } = AntdApp.useApp();
  const isAdmin = Boolean(getCachedUser()?.is_admin);
  const [tools, setTools] = useState<ToolRow[]>([]);
  const [toolsTotal, setToolsTotal] = useState(0);
  const [toolsPage, setToolsPage] = useState(1);
  const [toolsPageSize, setToolsPageSize] = useState(20);
  const [toolSearch, setToolSearch] = useState("");
  const [appliedToolQuery, setAppliedToolQuery] = useState("");
  const debouncedToolSearch = useDebouncedValue(toolSearch, 300);
  const prevToolSearchRef = useRef(debouncedToolSearch.trim());
  const [mcps, setMcps] = useState<McpRow[]>([]);
  const [mcpsTotal, setMcpsTotal] = useState(0);
  const [mcpsPage, setMcpsPage] = useState(1);
  const [mcpsPageSize, setMcpsPageSize] = useState(20);
  const [mcpSearch, setMcpSearch] = useState("");
  const [appliedMcpQuery, setAppliedMcpQuery] = useState("");
  const debouncedMcpSearch = useDebouncedValue(mcpSearch, 300);
  const prevMcpSearchRef = useRef(debouncedMcpSearch.trim());
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const trimmed = debouncedToolSearch.trim();
    if (trimmed === prevToolSearchRef.current) return;
    prevToolSearchRef.current = trimmed;
    setAppliedToolQuery((cur) => {
      if (cur === trimmed) return cur;
      setToolsPage(1);
      return trimmed;
    });
  }, [debouncedToolSearch]);

  useEffect(() => {
    const trimmed = debouncedMcpSearch.trim();
    if (trimmed === prevMcpSearchRef.current) return;
    prevMcpSearchRef.current = trimmed;
    setAppliedMcpQuery((cur) => {
      if (cur === trimmed) return cur;
      setMcpsPage(1);
      return trimmed;
    });
  }, [debouncedMcpSearch]);

  const [toolOpen, setToolOpen] = useState(false);
  const [editingTool, setEditingTool] = useState<ToolRow | null>(null);
  const [savingTool, setSavingTool] = useState(false);
  const [toolForm] = Form.useForm();
  const watchedExecType = (Form.useWatch("execution_type", toolForm) as string | undefined) || "http_webhook";
  const watchedSandboxMode = (Form.useWatch("sandbox_mode", toolForm) as string | undefined) || "";
  const scriptFileInputRef = useRef<HTMLInputElement | null>(null);

  const [testToolTarget, setTestToolTarget] = useState<ToolRow | null>(null);
  const [testArgsText, setTestArgsText] = useState('{\n  "query": "hello"\n}');
  const [testingTool, setTestingTool] = useState(false);
  const [testToolResult, setTestToolResult] = useState<ToolTestRunResult | null>(null);

  const [mcpOpen, setMcpOpen] = useState(false);
  const [editingMcp, setEditingMcp] = useState<McpRow | null>(null);
  const [savingMcp, setSavingMcp] = useState(false);
  const [syncingMcpUid, setSyncingMcpUid] = useState<string | null>(null);
  const [inspectMcpTools, setInspectMcpTools] = useState<McpRow | null>(null);
  const [mcpForm] = Form.useForm();
  const watchedTransport = Form.useWatch("transport_type", mcpForm) as string | undefined;
  const [allowedSandboxImages, setAllowedSandboxImages] = useState<string[]>(["python:3.12-slim"]);

  useEffect(() => {
    void fetchSandboxStatus()
      .then((st) => {
        if (st.allowed_images?.length) {
          setAllowedSandboxImages(st.allowed_images);
        }
      })
      .catch(() => {
        // 忽略白名单提示加载失败
      });
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const tParams = new URLSearchParams({
        page: String(toolsPage),
        page_size: String(toolsPageSize),
      });
      if (appliedToolQuery) {
        tParams.set("q", appliedToolQuery);
      }
      const mParams = new URLSearchParams({
        page: String(mcpsPage),
        page_size: String(mcpsPageSize),
      });
      if (appliedMcpQuery) {
        mParams.set("q", appliedMcpQuery);
      }
      const [tPage, mPage] = await Promise.all([
        request<PaginatedResult<ToolRow>>(`/api/v1/tools?${tParams.toString()}`),
        request<PaginatedResult<McpRow>>(`/api/v1/mcp-servers?${mParams.toString()}`),
      ]);
      let clamped = false;
      if (tPage.items.length === 0 && tPage.total > 0 && toolsPage > 1) {
        setToolsPage(Math.max(1, Math.ceil(tPage.total / toolsPageSize)));
        clamped = true;
      }
      if (mPage.items.length === 0 && mPage.total > 0 && mcpsPage > 1) {
        setMcpsPage(Math.max(1, Math.ceil(mPage.total / mcpsPageSize)));
        clamped = true;
      }
      if (clamped) {
        return;
      }
      setTools(tPage.items);
      setToolsTotal(tPage.total);
      setMcps(mPage.items);
      setMcpsTotal(mPage.total);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载工具与 MCP 配置失败");
    } finally {
      setLoading(false);
    }
  }, [appliedMcpQuery, appliedToolQuery, mcpsPage, mcpsPageSize, message, toolsPage, toolsPageSize]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // --- 自定义 Tool（HTTP / Python 脚本 / Shell 脚本） ---
  const openCreateToolModal = () => {
    setEditingTool(null);
    toolForm.resetFields();
    toolForm.setFieldsValue({
      execution_type: "http_webhook",
      http_method: "GET",
      risk_level: "read_only",
      default_requires_approval: false,
      allow_auto_match: true,
      tags_json: [],
      timeout_seconds: 30,
      is_enabled: true,
      is_shared: false,
      input_schema_text: DEFAULT_TOOL_SCHEMA_TEXT,
      headers_text: "{}",
      script_content: DEFAULT_PYTHON_SCRIPT,
      sandbox_mode: "",
      sandbox_image: "",
      allowed_env_text: "{}",
    });
    setToolOpen(true);
  };

  const openEditToolModal = (row: ToolRow) => {
    setEditingTool(row);
    const cfg = row.execution_config_json || {};
    toolForm.resetFields();
    toolForm.setFieldsValue({
      execution_type: row.execution_type || "http_webhook",
      name: row.name,
      code: row.code,
      description: row.description,
      tags_json: row.tags_json || [],
      http_url: String(cfg.url || ""),
      http_method: String(cfg.method || "POST").toUpperCase(),
      headers_text: JSON.stringify(cfg.headers || {}, null, 2),
      script_content: String(cfg.script_content || ""),
      sandbox_mode: String(cfg.sandbox_mode || ""),
      sandbox_image: String(cfg.sandbox_image || ""),
      allowed_env_text: JSON.stringify(cfg.allowed_env || {}, null, 2),
      input_schema_text: JSON.stringify(row.input_schema_json || { type: "object", properties: {} }, null, 2),
      risk_level: row.risk_level,
      default_requires_approval: Boolean(row.default_requires_approval),
      allow_auto_match: row.allow_auto_match ?? true,
      timeout_seconds: row.timeout_seconds ?? 30,
      is_enabled: row.is_enabled,
      is_shared: Boolean(row.is_shared),
    });
    setToolOpen(true);
  };

  const handleExecTypeChange = (nextType: string) => {
    toolForm.setFieldValue("execution_type", nextType);
    if (!editingTool) {
      if (nextType === "python_script" || nextType === "shell_script") {
        toolForm.setFieldsValue({
          risk_level: "external_side_effect",
          default_requires_approval: true,
        });
        const currentScript = String(toolForm.getFieldValue("script_content") || "").trim();
        if (!currentScript || currentScript === DEFAULT_PYTHON_SCRIPT.trim() || currentScript === DEFAULT_SHELL_SCRIPT.trim()) {
          toolForm.setFieldValue("script_content", nextType === "python_script" ? DEFAULT_PYTHON_SCRIPT : DEFAULT_SHELL_SCRIPT);
        }
      } else {
        toolForm.setFieldsValue({
          risk_level: "read_only",
          default_requires_approval: false,
        });
      }
    }
  };

  const handleImportScriptFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    if (file.size > 128 * 1024) {
      message.error("脚本文件不能超过 128 KB");
      return;
    }
    const text = await file.text();
    const lower = file.name.toLowerCase();
    if (lower.endsWith(".py")) {
      toolForm.setFieldValue("execution_type", "python_script");
    } else if (lower.endsWith(".sh")) {
      toolForm.setFieldValue("execution_type", "shell_script");
    }
    toolForm.setFieldValue("script_content", text);
    if (!editingTool && !toolForm.getFieldValue("code")) {
      const stem = file.name.replace(/\.[^.]+$/, "").replace(/[^a-zA-Z0-9_]+/g, "_").toLowerCase();
      if (stem) toolForm.setFieldValue("code", stem);
    }
    message.success(`已导入脚本：${file.name}`);
  };

  const handleSaveTool = async () => {
    const values = await toolForm.validateFields();
    const execType = String(values.execution_type || "http_webhook");
    const isScript = execType === "python_script" || execType === "shell_script";

    let parsedSchema: Record<string, unknown> = { type: "object", properties: {} };
    try {
      const rawSchema = String(values.input_schema_text || "").trim();
      if (rawSchema) parsedSchema = JSON.parse(rawSchema) as Record<string, unknown>;
    } catch {
      message.error("参数 JSON Schema 格式不正确");
      return;
    }

    let executionConfig: Record<string, unknown> = {};
    if (isScript) {
      const scriptContent = String(values.script_content || "");
      if (!scriptContent.trim()) {
        message.error("请输入脚本源码内容");
        return;
      }
      let parsedEnv: Record<string, unknown> = {};
      try {
        const rawEnv = String(values.allowed_env_text || "").trim();
        if (rawEnv) parsedEnv = JSON.parse(rawEnv) as Record<string, unknown>;
      } catch {
        message.error("白名单环境变量 JSON 格式不正确");
        return;
      }
      executionConfig = {
        script_content: scriptContent,
        allowed_env: parsedEnv,
      };
      const sbMode = String(values.sandbox_mode || "").trim();
      if (sbMode) executionConfig.sandbox_mode = sbMode;
      const sbImage = String(values.sandbox_image || "").trim();
      if (sbImage) executionConfig.sandbox_image = sbImage;
    } else {
      let parsedHeaders: Record<string, unknown> = {};
      try {
        const rawHeaders = String(values.headers_text || "").trim();
        if (rawHeaders) parsedHeaders = JSON.parse(rawHeaders) as Record<string, unknown>;
      } catch {
        message.error("自定义请求头 JSON 格式不正确");
        return;
      }
      executionConfig = {
        url: String(values.http_url || "").trim(),
        method: values.http_method || "POST",
        headers: parsedHeaders,
      };
    }

    setSavingTool(true);
    try {
      const common: Record<string, unknown> = {
        name: String(values.name || "").trim(),
        description: String(values.description || "").trim(),
        execution_type: execType,
        risk_level: values.risk_level,
        default_requires_approval: Boolean(values.default_requires_approval),
        allow_auto_match: Boolean(values.allow_auto_match),
        tags_json: Array.isArray(values.tags_json) ? values.tags_json : [],
        input_schema_json: parsedSchema,
        execution_config_json: executionConfig,
        timeout_seconds: values.timeout_seconds ?? 30,
        is_enabled: Boolean(values.is_enabled),
      };
      if (isAdmin && !editingTool?.is_builtin) {
        common.is_shared = Boolean(values.is_shared);
      }
      if (editingTool) {
        await request(`/api/v1/tools/${editingTool.tool_uid}`, {
          method: "PUT",
          body: JSON.stringify(common),
        });
        message.success("已更新自定义工具");
      } else {
        await request("/api/v1/tools", {
          method: "POST",
          body: JSON.stringify({
            ...common,
            code: String(values.code || "").trim(),
            source_type: "custom_tool",
          }),
        });
        message.success("已新增自定义工具");
      }
      setToolOpen(false);
      setEditingTool(null);
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存工具失败");
    } finally {
      setSavingTool(false);
    }
  };

  const openTestToolModal = (row: ToolRow) => {
    setTestToolTarget(row);
    setTestToolResult(null);
    const props = (row.input_schema_json?.properties || {}) as Record<string, { type?: string }>;
    const sample: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(props)) {
      if (v?.type === "number" || v?.type === "integer") sample[k] = 1;
      else if (v?.type === "boolean") sample[k] = true;
      else sample[k] = "test";
    }
    setTestArgsText(JSON.stringify(sample, null, 2));
  };

  const handleRunToolTest = async () => {
    if (!testToolTarget) return;
    let parsedArgs: Record<string, unknown> = {};
    try {
      const raw = testArgsText.trim();
      if (raw) parsedArgs = JSON.parse(raw) as Record<string, unknown>;
    } catch {
      message.error("试运行参数必须为合法 JSON 对象");
      return;
    }
    setTestingTool(true);
    setTestToolResult(null);
    try {
      const res = await request<ToolTestRunResult>(`/api/v1/tools/${testToolTarget.tool_uid}/test`, {
        method: "POST",
        body: JSON.stringify({ arguments: parsedArgs }),
      });
      setTestToolResult(res);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "试运行失败");
    } finally {
      setTestingTool(false);
    }
  };

  const handleDeleteTool = async (toolUid: string) => {
    try {
      await request(`/api/v1/tools/${toolUid}`, { method: "DELETE" });
      message.success("已删除工具");
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除工具失败");
    }
  };

  // --- MCP Server ---
  const openCreateMcpModal = () => {
    setEditingMcp(null);
    mcpForm.resetFields();
    mcpForm.setFieldsValue({
      transport_type: "streamable_http",
      auth_type: "none",
      timeout_seconds: 30,
      default_requires_approval: false,
      allow_auto_match: true,
      is_enabled: true,
      is_shared: false,
    });
    setMcpOpen(true);
  };

  const openEditMcpModal = (row: McpRow) => {
    setEditingMcp(row);
    const cmd = row.command_json || {};
    mcpForm.resetFields();
    mcpForm.setFieldsValue({
      name: row.name,
      code: row.code,
      description: row.description || "",
      transport_type: row.transport_type,
      endpoint_url: row.endpoint_url || "",
      stdio_command: String(cmd.command || ""),
      stdio_args: Array.isArray(cmd.args) ? (cmd.args as string[]).join(" ") : "",
      auth_type: row.auth_type || "none",
      auth_config_raw: "",
      timeout_seconds: row.timeout_seconds ?? 30,
      default_requires_approval: Boolean(row.default_requires_approval),
      allow_auto_match: row.allow_auto_match ?? true,
      is_enabled: row.is_enabled,
      is_shared: Boolean(row.is_shared),
    });
    setMcpOpen(true);
  };

  const handleSaveMcp = async () => {
    const values = await mcpForm.validateFields();
    setSavingMcp(true);
    try {
      const isStdio = values.transport_type === "stdio";
      const commandJson = isStdio
        ? {
            command: String(values.stdio_command || "").trim(),
            args: String(values.stdio_args || "")
              .split(/\s+/)
              .map((s) => s.trim())
              .filter(Boolean),
          }
        : null;

      const common: Record<string, unknown> = {
        name: String(values.name || "").trim(),
        description: String(values.description || "").trim() || null,
        transport_type: values.transport_type,
        endpoint_url: isStdio ? null : String(values.endpoint_url || "").trim() || null,
        command_json: commandJson,
        auth_type: values.auth_type || "none",
        timeout_seconds: values.timeout_seconds ?? 30,
        default_requires_approval: Boolean(values.default_requires_approval),
        allow_auto_match: Boolean(values.allow_auto_match),
        is_enabled: Boolean(values.is_enabled),
      };
      if (isAdmin) {
        common.is_shared = Boolean(values.is_shared);
      }
      const rawAuth = String(values.auth_config_raw || "").trim();
      if (rawAuth) {
        common.auth_config_raw = rawAuth;
      }

      if (editingMcp) {
        await request(`/api/v1/mcp-servers/${editingMcp.mcp_uid}`, {
          method: "PUT",
          body: JSON.stringify(common),
        });
        message.success("已更新 MCP Server");
      } else {
        await request("/api/v1/mcp-servers", {
          method: "POST",
          body: JSON.stringify({
            ...common,
            code: String(values.code || "").trim(),
          }),
        });
        message.success("已注册 MCP Server");
      }
      setMcpOpen(false);
      setEditingMcp(null);
      mcpForm.resetFields();
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存 MCP Server 失败");
    } finally {
      setSavingMcp(false);
    }
  };

  const handleDeleteMcp = async (mcpUid: string) => {
    try {
      await request(`/api/v1/mcp-servers/${mcpUid}`, { method: "DELETE" });
      message.success("已删除 MCP Server");
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除失败");
    }
  };

  const handleSyncMcp = async (mcpUid: string) => {
    setSyncingMcpUid(mcpUid);
    try {
      const res = await request<{ ok: boolean; message: string; tool_count?: number }>(
        `/api/v1/mcp-servers/${mcpUid}/sync-tools`,
        { method: "POST" },
      );
      if (res.ok) {
        message.success(res.message);
      } else {
        message.warning(res.message);
      }
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "探测同步失败");
    } finally {
      setSyncingMcpUid(null);
    }
  };

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">工具与 MCP</h1>
            <p className="yp-page-subtitle">集中管理平台外部 MCP Server 连接器与自定义工具（HTTP / Python / Shell 脚本）。</p>
          </div>
          <Space wrap>
            <Button icon={<Plus size={14} />} onClick={openCreateToolModal}>
              新增自定义工具
            </Button>
            <Button type="primary" icon={<Plus size={14} />} onClick={openCreateMcpModal}>
              注册 MCP Server
            </Button>
          </Space>
        </div>

        <div className="yp-panel">
          <Tabs
            items={[
              {
                key: "tools",
                label: `Tools (${toolsTotal})`,
                children: (
                  <>
                    <div style={{ marginBottom: 12 }}>
                      <Input.Search
                        allowClear
                        placeholder="搜索工具名称、编码或用途说明"
                        style={{ maxWidth: 320 }}
                        value={toolSearch}
                        onChange={(e) => {
                          const v = e.target.value;
                          setToolSearch(v);
                          if (!v.trim() && appliedToolQuery) {
                            setAppliedToolQuery("");
                            setToolsPage(1);
                          }
                        }}
                        onSearch={(v) => {
                          setAppliedToolQuery(v.trim());
                          setToolsPage(1);
                        }}
                      />
                    </div>
                    <Table<ToolRow>
                    rowKey="tool_uid"
                    loading={loading}
                    dataSource={tools}
                    pagination={
                      toolsTotal > toolsPageSize
                        ? {
                            current: toolsPage,
                            pageSize: toolsPageSize,
                            total: toolsTotal,
                            showSizeChanger: true,
                            showTotal: (t) => `共 ${t} 个`,
                            onChange: (p, ps) => {
                              setToolsPage(ps !== toolsPageSize ? 1 : p);
                              setToolsPageSize(ps);
                            },
                          }
                        : false
                    }
                    columns={[
                      {
                        title: "名称",
                        dataIndex: "name",
                        render: (_v, r) => (
                          <div>
                            <Space size={6} wrap>
                              <span style={{ fontWeight: 500 }}>{r.name}</span>
                              {renderExecTypeTag(r.execution_type, r.is_builtin)}
                              {!r.is_builtin && r.is_shared ? (
                                <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
                                  团队共享
                                </Tag>
                              ) : null}
                              {!r.is_builtin ? (
                                r.allow_auto_match ? (
                                  <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
                                    自动匹配
                                  </Tag>
                                ) : (
                                  <Tag style={{ marginInlineEnd: 0 }}>仅手动</Tag>
                                )
                              ) : null}
                              {r.default_requires_approval ? (
                                <Tag color="orange" style={{ marginInlineEnd: 0 }}>
                                  需审批
                                </Tag>
                              ) : null}
                            </Space>
                            <div className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                              {r.code}
                              {r.tags_json?.length ? ` · ${r.tags_json.join(", ")}` : ""}
                            </div>
                          </div>
                        ),
                      },
                      { title: "用途说明", dataIndex: "description" },
                      { title: "风险等级", dataIndex: "risk_level", width: 130, render: (v: string) => <Tag>{v}</Tag> },
                      {
                        title: "状态",
                        dataIndex: "is_enabled",
                        width: 90,
                        render: (v: boolean) => <StatusBadge value={v ? "active" : "disabled"} />,
                      },
                      {
                        title: "操作",
                        key: "actions",
                        width: 210,
                        render: (_v, r) =>
                          r.is_builtin ? (
                            <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>系统内置</span>
                          ) : (
                            <div className="yp-table-actions">
                              <Button
                                type="text"
                                size="small"
                                className="yp-action-primary"
                                icon={<Play size={13} />}
                                onClick={() => openTestToolModal(r)}
                              >
                                试运行
                              </Button>
                              {r.can_manage !== false ? (
                                <>
                                  <Button
                                    type="text"
                                    size="small"
                                    className="yp-action-secondary"
                                    icon={<Pencil size={13} />}
                                    onClick={() => openEditToolModal(r)}
                                  >
                                    编辑
                                  </Button>
                                  <span className="yp-table-action-divider" aria-hidden="true" />
                                  <Popconfirm title={`确定删除工具「${r.name}」吗？`} onConfirm={() => handleDeleteTool(r.tool_uid)}>
                                    <Button type="text" size="small" danger icon={<Trash2 size={13} />}>
                                      删除
                                    </Button>
                                  </Popconfirm>
                                </>
                              ) : (
                                <Tag style={{ marginInlineEnd: 0 }}>只读</Tag>
                              )}
                            </div>
                          ),
                      },
                    ]}
                  />
                  </>
                ),
              },
              {
                key: "mcp",
                label: `MCP Servers (${mcpsTotal})`,
                children: (
                  <>
                    <div style={{ marginBottom: 12 }}>
                      <Input.Search
                        allowClear
                        placeholder="搜索 MCP 名称、编码或端点地址"
                        style={{ maxWidth: 320 }}
                        value={mcpSearch}
                        onChange={(e) => {
                          const v = e.target.value;
                          setMcpSearch(v);
                          if (!v.trim() && appliedMcpQuery) {
                            setAppliedMcpQuery("");
                            setMcpsPage(1);
                          }
                        }}
                        onSearch={(v) => {
                          setAppliedMcpQuery(v.trim());
                          setMcpsPage(1);
                        }}
                      />
                    </div>
                    <Table<McpRow>
                    rowKey="mcp_uid"
                    loading={loading}
                    dataSource={mcps}
                    pagination={
                      mcpsTotal > mcpsPageSize
                        ? {
                            current: mcpsPage,
                            pageSize: mcpsPageSize,
                            total: mcpsTotal,
                            showSizeChanger: true,
                            showTotal: (t) => `共 ${t} 个`,
                            onChange: (p, ps) => {
                              setMcpsPage(ps !== mcpsPageSize ? 1 : p);
                              setMcpsPageSize(ps);
                            },
                          }
                        : false
                    }
                    columns={[
                      {
                        title: "名称",
                        dataIndex: "name",
                        render: (_v, r) => (
                          <div>
                            <Space size={6} wrap>
                              <span style={{ fontWeight: 500 }}>{r.name}</span>
                              {r.is_shared ? (
                                <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
                                  团队共享
                                </Tag>
                              ) : null}
                              {r.allow_auto_match ? (
                                <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                                  自动匹配
                                </Tag>
                              ) : (
                                <Tag style={{ marginInlineEnd: 0 }}>仅手动</Tag>
                              )}
                              {r.default_requires_approval ? (
                                <Tag color="orange" style={{ marginInlineEnd: 0 }}>
                                  需审批
                                </Tag>
                              ) : null}
                            </Space>
                            <div className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                              {r.code} · {r.transport_type}
                            </div>
                          </div>
                        ),
                      },
                      {
                        title: "端点 / 命令",
                        key: "target",
                        render: (_v, r) => (
                          <span className="yp-mono" style={{ fontSize: 12 }}>
                            {r.transport_type === "stdio"
                              ? `${String(r.command_json?.command || "-")} ${Array.isArray(r.command_json?.args) ? (r.command_json?.args as string[]).join(" ") : ""}`.trim()
                              : r.endpoint_url || "-"}
                          </span>
                        ),
                      },
                      {
                        title: "已同步工具",
                        key: "cached_tools",
                        width: 120,
                        render: (_v, r) => {
                          const cnt = r.cached_tools_json?.length || 0;
                          return cnt > 0 ? (
                            <Button type="link" size="small" style={{ paddingInline: 0 }} onClick={() => setInspectMcpTools(r)}>
                              {cnt} 个工具
                            </Button>
                          ) : (
                            <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>未同步</span>
                          );
                        },
                      },
                      { title: "健康状态", dataIndex: "health_state", width: 110, render: (v: string) => <StatusBadge value={v} /> },
                      {
                        title: "操作",
                        key: "actions",
                        width: 224,
                        render: (_v, r) =>
                          r.can_manage === false ? (
                            <Tag style={{ marginInlineEnd: 0 }}>团队共享 · 只读</Tag>
                          ) : (
                            <div className="yp-table-actions">
                              <Button
                                type="text"
                                size="small"
                                className="yp-action-primary"
                                icon={<RefreshCw size={13} />}
                                loading={syncingMcpUid === r.mcp_uid}
                                onClick={() => handleSyncMcp(r.mcp_uid)}
                              >
                                探测同步
                              </Button>
                              <Button
                                type="text"
                                size="small"
                                className="yp-action-secondary"
                                icon={<Pencil size={13} />}
                                onClick={() => openEditMcpModal(r)}
                              >
                                编辑
                              </Button>
                              <span className="yp-table-action-divider" aria-hidden="true" />
                              <Popconfirm title={`确定删除 MCP「${r.name}」吗？`} onConfirm={() => handleDeleteMcp(r.mcp_uid)}>
                                <Button type="text" size="small" danger icon={<Trash2 size={13} />}>
                                  删除
                                </Button>
                              </Popconfirm>
                            </div>
                          ),
                      },
                    ]}
                  />
                  </>
                ),
              },
            ]}
          />
        </div>

        <Modal
          title={editingMcp ? "编辑 MCP Server" : "注册 MCP Server"}
          open={mcpOpen}
          confirmLoading={savingMcp}
          onOk={handleSaveMcp}
          onCancel={() => {
            setMcpOpen(false);
            setEditingMcp(null);
          }}
        >
          <Form form={mcpForm} layout="vertical" initialValues={{ transport_type: "streamable_http", auth_type: "none", timeout_seconds: 30, allow_auto_match: true, is_enabled: true }}>
            <Form.Item label="名称" name="name" rules={[{ required: true, message: "请输入名称" }]}>
              <Input placeholder="例如：GitHub MCP" />
            </Form.Item>
            <Form.Item label="唯一编码" name="code" rules={[{ required: !editingMcp, message: "请输入唯一编码" }]}>
              <Input placeholder="例如：github_mcp" disabled={Boolean(editingMcp)} />
            </Form.Item>
            <Form.Item
              label="用途说明（可选，有助于对话自动匹配）"
              name="description"
              extra="建议保存后点击「探测同步」，同步工具描述可显著提升自动匹配准确度。"
            >
              <Input placeholder="例如：查询开源框架与库的最新官方文档和代码示例" maxLength={512} />
            </Form.Item>
            <Form.Item label="传输协议" name="transport_type">
              <Select
                options={[
                  { value: "streamable_http", label: "Streamable HTTP（推荐）" },
                  { value: "sse", label: "SSE" },
                  { value: "stdio", label: "stdio（本机进程）" },
                ]}
              />
            </Form.Item>
            {watchedTransport === "stdio" ? (
              <>
                <Form.Item label="启动命令" name="stdio_command" rules={[{ required: true, message: "请输入可执行程序路径或命令" }]}>
                  <Input placeholder="例如：uvx 或 npx" />
                </Form.Item>
                <Form.Item label="启动参数（空格分隔）" name="stdio_args">
                  <Input placeholder="例如：mcp-server-fetch" />
                </Form.Item>
              </>
            ) : (
              <Form.Item label="端点 URL" name="endpoint_url" rules={[{ required: true, message: "请输入端点 URL" }]}>
                <Input placeholder="https://mcp.example.com/mcp" />
              </Form.Item>
            )}
            <Form.Item label="鉴权方式" name="auth_type">
              <Select
                options={[
                  { value: "none", label: "无鉴权" },
                  { value: "bearer_token", label: "Bearer Token" },
                  { value: "api_key_header", label: "API Key Header" },
                  { value: "custom_headers", label: "自定义 Headers（JSON）" },
                ]}
              />
            </Form.Item>
            <Form.Item
              label="凭据（可选，加密保存）"
              name="auth_config_raw"
              extra={editingMcp?.has_auth_config ? `当前已配置：${editingMcp.auth_config_masked || "已加密"}；留空保留原凭据。` : undefined}
            >
              <Input.Password placeholder={editingMcp?.has_auth_config ? "留空保持原凭据不变" : "Token / API Key / JSON Headers"} />
            </Form.Item>
            <Space size={16} wrap>
              <Form.Item label="超时秒数" name="timeout_seconds">
                <InputNumber min={5} max={300} style={{ width: 120 }} />
              </Form.Item>
              <Form.Item
                label="允许对话自动匹配"
                name="allow_auto_match"
                valuePropName="checked"
                tooltip="开启后对话将按用户消息自动召回该 MCP；高危或私密 MCP 建议关闭，仅手动勾选时使用"
              >
                <Switch />
              </Form.Item>
              <Form.Item
                label="默认需人工审批"
                name="default_requires_approval"
                valuePropName="checked"
                tooltip="开启后调用该 MCP 下任意工具前都会暂停等待用户人工批准"
              >
                <Switch />
              </Form.Item>
              <Form.Item label="启用" name="is_enabled" valuePropName="checked">
                <Switch />
              </Form.Item>
              {isAdmin ? (
                <Form.Item
                  label="团队共享"
                  name="is_shared"
                  valuePropName="checked"
                  tooltip="开启后全体团队成员可在对话与 Agent 中只读使用该 MCP Server（鉴权凭据对成员隐藏）"
                >
                  <Switch />
                </Form.Item>
              ) : null}
            </Space>
          </Form>
        </Modal>

        <Modal
          title={editingTool ? "编辑自定义工具" : "新增自定义工具"}
          open={toolOpen}
          confirmLoading={savingTool}
          onOk={handleSaveTool}
          onCancel={() => {
            setToolOpen(false);
            setEditingTool(null);
          }}
          width={680}
        >
          <input
            ref={scriptFileInputRef}
            type="file"
            accept=".py,.sh,.txt"
            style={{ display: "none" }}
            onChange={(e) => void handleImportScriptFile(e)}
          />
          <Form form={toolForm} layout="vertical">
            <Form.Item label="执行类型" name="execution_type">
              <Segmented
                block
                value={watchedExecType}
                onChange={(val) => handleExecTypeChange(String(val))}
                options={[
                  { value: "http_webhook", label: "HTTP Webhook" },
                  { value: "python_script", label: "Python 脚本 (.py)" },
                  { value: "shell_script", label: "Shell 脚本 (.sh)" },
                ]}
              />
            </Form.Item>
            <Space size={12} style={{ width: "100%", display: "flex" }} align="start">
              <Form.Item label="工具名称" name="name" rules={[{ required: true, message: "请输入工具名称" }]} style={{ flex: 1 }}>
                <Input placeholder="例如：日志关键字统计" />
              </Form.Item>
              <Form.Item label="唯一编码（模型调用函数名）" name="code" rules={[{ required: !editingTool, message: "请输入唯一编码" }]} style={{ flex: 1 }}>
                <Input placeholder="例如：count_log_errors" disabled={Boolean(editingTool)} />
              </Form.Item>
            </Space>
            <Form.Item label="用途说明（影响对话自动匹配与模型决策）" name="description" rules={[{ required: true, message: "请描述工具用途供模型判断何时调用" }]}>
              <Input.TextArea rows={2} placeholder="例如：对传入日志片段按级别统计错误次数并返回 JSON 摘要" />
            </Form.Item>
            <Form.Item label="触发标签（可选，用于增强 Layer 1 自动匹配）" name="tags_json">
              <Select mode="tags" placeholder="输入关键词后回车，例如：日志、统计、运维" tokenSeparators={[",", "，"]} />
            </Form.Item>
            <Space size={12} style={{ width: "100%" }} wrap>
              <Form.Item label="风险等级" name="risk_level" style={{ width: 185 }}>
                <Select
                  options={[
                    { value: "read_only", label: "只读 (read_only)" },
                    { value: "write_safe", label: "安全写 (write_safe)" },
                    { value: "external_side_effect", label: "外部副作用 (external_side_effect)" },
                    { value: "write_destructive", label: "高危破坏 (write_destructive)" },
                  ]}
                />
              </Form.Item>
              <Form.Item label="超时秒数" name="timeout_seconds">
                <InputNumber min={1} max={300} style={{ width: 96 }} />
              </Form.Item>
              <Form.Item
                label="允许对话自动匹配"
                name="allow_auto_match"
                valuePropName="checked"
                tooltip="开启后对话将按用户消息自动召回该工具进入候选池；关闭则仅手动勾选或 Agent 绑定时生效"
              >
                <Switch />
              </Form.Item>
              <Form.Item
                label="默认需人工审批"
                name="default_requires_approval"
                valuePropName="checked"
                tooltip="开启后，在 Agent 审批策略为「按工具配置/风险审批」时，调用前会暂停等待用户确认；关闭则免审批直接执行"
              >
                <Switch />
              </Form.Item>
              <Form.Item label="启用" name="is_enabled" valuePropName="checked">
                <Switch />
              </Form.Item>
              {isAdmin ? (
                <Form.Item
                  label="团队共享"
                  name="is_shared"
                  valuePropName="checked"
                  tooltip="开启后全体团队成员可在对话自动匹配、试运行与 Agent 绑定中只读使用该工具（静态请求头对成员隐藏）"
                >
                  <Switch disabled={Boolean(editingTool?.is_builtin)} />
                </Form.Item>
              ) : null}
            </Space>

            {watchedExecType === "http_webhook" ? (
              <>
                <Space size={12} style={{ width: "100%", display: "flex" }} align="start">
                  <Form.Item label="HTTP 方法" name="http_method" style={{ width: 120 }}>
                    <Select options={["GET", "POST", "PUT", "PATCH", "DELETE"].map((m) => ({ value: m, label: m }))} />
                  </Form.Item>
                  <Form.Item label="请求 URL（支持 {param} 占位符）" name="http_url" rules={[{ required: true, message: "请输入 http/https URL" }]} style={{ flex: 1 }}>
                    <Input placeholder="https://api.example.com/tickets?q={query}" />
                  </Form.Item>
                </Space>
                <Form.Item label="静态请求头（JSON，可选）" name="headers_text">
                  <Input.TextArea rows={2} className="yp-mono" style={{ fontSize: 12 }} />
                </Form.Item>
              </>
            ) : (
              <>
                <Form.Item
                  label={
                    <Space size={8}>
                      <span>{watchedExecType === "python_script" ? "Python 脚本源码 (.py)" : "Shell 脚本源码 (.sh)"}</span>
                      <Button size="small" icon={<Upload size={12} />} onClick={() => scriptFileInputRef.current?.click()}>
                        导入本地脚本
                      </Button>
                    </Space>
                  }
                  name="script_content"
                  rules={[{ required: true, message: "请输入脚本内容" }]}
                  extra="运行时参数以 JSON 写入 stdin（并可通过环境变量 YP_ARGS_FILE 读取文件路径），标准输出将作为工具返回值交给模型。"
                >
                  <Input.TextArea rows={10} className="yp-mono" style={{ fontSize: 12 }} spellCheck={false} />
                </Form.Item>
                <Space size={12} style={{ width: "100%", display: "flex" }} align="start">
                  <Form.Item label="沙箱后端" name="sandbox_mode" style={{ width: 200 }}>
                    <Select
                      options={[
                        { value: "", label: "跟随全局配置（默认）" },
                        { value: "subprocess", label: "本地隔离进程 (subprocess)" },
                        { value: "opensandbox", label: "OpenSandbox 容器池" },
                      ]}
                    />
                  </Form.Item>
                  {watchedSandboxMode === "opensandbox" ? (
                    <Form.Item
                      label="容器镜像（白名单内，可选）"
                      name="sandbox_image"
                      style={{ flex: 1 }}
                      extra="仅允许使用管理员配置的白名单镜像，留空使用默认镜像。"
                    >
                      <AutoComplete
                        placeholder="留空使用默认 python:3.12-slim"
                        options={allowedSandboxImages.map((img) => ({ value: img }))}
                      />
                    </Form.Item>
                  ) : null}
                </Space>
                <Form.Item label="白名单环境变量（JSON，可选；系统敏感 Key 自动剥离）" name="allowed_env_text">
                  <Input.TextArea rows={2} className="yp-mono" style={{ fontSize: 12 }} />
                </Form.Item>
              </>
            )}

            <Form.Item label="参数 JSON Schema（描述模型传参结构）" name="input_schema_text">
              <Input.TextArea rows={5} className="yp-mono" style={{ fontSize: 12 }} />
            </Form.Item>
          </Form>
        </Modal>

        <Modal
          title={testToolTarget ? `在线试运行 · ${testToolTarget.name} (${testToolTarget.code})` : "在线试运行"}
          open={Boolean(testToolTarget)}
          confirmLoading={testingTool}
          okText="执行试运行"
          cancelText="关闭"
          onOk={handleRunToolTest}
          onCancel={() => {
            setTestToolTarget(null);
            setTestToolResult(null);
          }}
          width={640}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <div>
              <div style={{ fontSize: 12, color: "var(--yp-color-text-secondary)", marginBottom: 6 }}>输入参数（JSON 对象）</div>
              <Input.TextArea
                rows={4}
                className="yp-mono"
                style={{ fontSize: 12 }}
                value={testArgsText}
                onChange={(e) => setTestArgsText(e.target.value)}
                spellCheck={false}
              />
            </div>
            {testToolResult ? (
              <div
                style={{
                  border: "1px solid var(--yp-color-border)",
                  borderRadius: "var(--yp-radius-md)",
                  padding: 12,
                  background: "var(--yp-color-surface-muted)",
                  display: "flex",
                  flexDirection: "column",
                  gap: 8,
                }}
              >
                <Space size={8} wrap>
                  <Tag color={testToolResult.ok ? "green" : "red"} style={{ marginInlineEnd: 0 }}>
                    {testToolResult.ok ? "执行成功" : "执行失败"}
                  </Tag>
                  <Tag style={{ marginInlineEnd: 0 }}>sandbox: {testToolResult.sandbox_mode}</Tag>
                  <Tag style={{ marginInlineEnd: 0 }}>exit: {testToolResult.exit_code ?? "-"}</Tag>
                  <Tag style={{ marginInlineEnd: 0 }}>{testToolResult.duration_ms} ms</Tag>
                  {testToolResult.timed_out ? <Tag color="orange">已超时终止</Tag> : null}
                  {testToolResult.truncated ? <Tag color="gold">输出已截断</Tag> : null}
                </Space>
                {testToolResult.error_message ? (
                  <div style={{ fontSize: 12, color: "var(--yp-color-danger)" }}>{testToolResult.error_message}</div>
                ) : null}
                <div>
                  <div style={{ fontSize: 11, color: "var(--yp-color-text-muted)", marginBottom: 4 }}>stdout</div>
                  <pre
                    className="yp-mono"
                    style={{
                      margin: 0,
                      padding: 10,
                      borderRadius: "var(--yp-radius-sm)",
                      background: "var(--yp-color-surface)",
                      border: "1px solid var(--yp-color-border)",
                      fontSize: 12,
                      maxHeight: 220,
                      overflow: "auto",
                      whiteSpace: "pre-wrap",
                      wordBreak: "break-word",
                    }}
                  >
                    {testToolResult.stdout || "(空)"}
                  </pre>
                </div>
                {testToolResult.stderr ? (
                  <div>
                    <div style={{ fontSize: 11, color: "var(--yp-color-text-muted)", marginBottom: 4 }}>stderr</div>
                    <pre
                      className="yp-mono"
                      style={{
                        margin: 0,
                        padding: 10,
                        borderRadius: "var(--yp-radius-sm)",
                        background: "var(--yp-color-surface)",
                        border: "1px solid var(--yp-color-border)",
                        fontSize: 12,
                        maxHeight: 160,
                        overflow: "auto",
                        whiteSpace: "pre-wrap",
                        wordBreak: "break-word",
                        color: "var(--yp-color-danger)",
                      }}
                    >
                      {testToolResult.stderr}
                    </pre>
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
        </Modal>

        <Modal
          title={inspectMcpTools ? `${inspectMcpTools.name} · 已同步工具 (${inspectMcpTools.cached_tools_json?.length || 0})` : "已同步工具"}
          open={Boolean(inspectMcpTools)}
          footer={null}
          onCancel={() => setInspectMcpTools(null)}
          width={560}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 400, overflowY: "auto" }}>
            {(inspectMcpTools?.cached_tools_json || []).map((t) => (
              <div key={t.name} className="yp-inspector-tool-row">
                <Space size={6}>
                  <Wrench size={13} />
                  <span className="yp-mono" style={{ fontWeight: 500 }}>
                    {t.name}
                  </span>
                </Space>
                {t.description ? <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>{t.description}</div> : null}
              </div>
            ))}
          </div>
        </Modal>
      </div>
    </div>
  );
}
