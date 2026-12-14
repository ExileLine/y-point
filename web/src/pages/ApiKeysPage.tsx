import {
  Alert,
  App as AntdApp,
  Button,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
} from "antd";
import { Check, Copy, KeyRound, Plus, Terminal, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState, type CSSProperties } from "react";

import { ApiError, request, type ApiKeyCreateResult, type ApiKeyItem, type PaginatedResult } from "../api";
import { StatusBadge } from "../components/StatusBadge";

interface CreateKeyFormValues {
  name: string;
  expiry_preset: "never" | "30" | "90" | "365" | "custom";
  custom_days?: number;
}

const EXPIRY_OPTIONS = [
  { value: "never", label: "永不过期" },
  { value: "30", label: "30 天" },
  { value: "90", label: "90 天" },
  { value: "365", label: "365 天" },
  { value: "custom", label: "自定义天数" },
];

const CODE_BLOCK_STYLE: CSSProperties = {
  margin: 0,
  padding: "10px 12px",
  borderRadius: 8,
  background: "var(--yp-color-surface-subtle)",
  border: "1px solid var(--yp-color-border)",
  fontSize: 12,
  maxWidth: "100%",
  overflowX: "auto",
  whiteSpace: "pre-wrap",
  wordBreak: "break-all",
  boxSizing: "border-box",
};

function isKeyExpired(expiresAt: string | null): boolean {
  if (!expiresAt) return false;
  const ts = Date.parse(expiresAt.replace(" ", "T"));
  return !Number.isNaN(ts) && ts < Date.now();
}

export default function ApiKeysPage() {
  const { message } = AntdApp.useApp();
  const [keys, setKeys] = useState<ApiKeyItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [loading, setLoading] = useState(true);
  const [createOpen, setCreateOpen] = useState(false);
  const [quickstartOpen, setQuickstartOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [createdKey, setCreatedKey] = useState<ApiKeyCreateResult | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [form] = Form.useForm<CreateKeyFormValues>();
  const expiryPreset = Form.useWatch("expiry_preset", form);

  const loadKeys = useCallback(async () => {
    setLoading(true);
    try {
      const res = await request<PaginatedResult<ApiKeyItem>>(
        `/api/v1/auth/api-keys?page=${page}&page_size=${pageSize}`,
      );
      if (res.items.length === 0 && res.total > 0 && page > 1) {
        setPage(Math.max(1, Math.ceil(res.total / pageSize)));
        return;
      }
      setKeys(res.items);
      setTotal(res.total);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载 API Key 列表失败");
    } finally {
      setLoading(false);
    }
  }, [message, page, pageSize]);

  useEffect(() => {
    loadKeys();
  }, [loadKeys]);

  const copyText = async (text: string, tag: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(tag);
      message.success("已复制到剪贴板");
      window.setTimeout(() => {
        setCopiedId((prev) => (prev === tag ? null : prev));
      }, 2000);
    } catch {
      message.error("复制失败，请手动选中复制");
    }
  };

  const handleOpenCreate = () => {
    form.resetFields();
    form.setFieldsValue({ expiry_preset: "90" });
    setCreateOpen(true);
  };

  const handleCreate = async (values: CreateKeyFormValues) => {
    let expiresInDays: number | null = null;
    if (values.expiry_preset === "custom") {
      expiresInDays = values.custom_days ?? null;
    } else if (values.expiry_preset !== "never") {
      expiresInDays = Number(values.expiry_preset);
    }

    setCreating(true);
    try {
      const created = await request<ApiKeyCreateResult>("/api/v1/auth/api-keys", {
        method: "POST",
        body: JSON.stringify({
          name: values.name.trim(),
          scopes: ["*"],
          expires_in_days: expiresInDays,
        }),
      });
      setCreateOpen(false);
      setCreatedKey(created);
      await loadKeys();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "创建 API Key 失败");
    } finally {
      setCreating(false);
    }
  };

  const handleRevoke = async (row: ApiKeyItem) => {
    try {
      await request(`/api/v1/auth/api-keys/${row.key_uid}`, { method: "DELETE" });
      message.success(`已吊销密钥「${row.name}」`);
      await loadKeys();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "吊销 API Key 失败");
    }
  };

  const origin = typeof window !== "undefined" ? window.location.origin : "http://localhost:8080";
  const bearerCurl = `curl -s ${origin}/api/v1/agents \\\n  -H "Authorization: Bearer ${createdKey?.api_key || "yp_sk_YOUR_API_KEY"}"`;
  const xApiKeyCurl = `curl -s ${origin}/api/v1/agents \\\n  -H "X-API-Key: ${createdKey?.api_key || "yp_sk_YOUR_API_KEY"}"`;
  const quickChatCurl = `curl -i -N -X POST ${origin}/api/v1/ag-ui/runs \\\n  -H "Authorization: Bearer yp_sk_YOUR_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{"messages":[{"role":"user","content":"你好"}]}'`;
  const createSessionCurl = `curl -s -X POST ${origin}/api/v1/sessions \\\n  -H "Authorization: Bearer yp_sk_YOUR_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{"title":"外部调用会话"}'`;
  const multiTurnCurl = `curl -N -X POST ${origin}/api/v1/ag-ui/runs \\\n  -H "Authorization: Bearer yp_sk_YOUR_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{"threadId":"<上一步返回的 session_uid>","messages":[{"role":"user","content":"继续上一轮的话题"}]}'`;

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">API Keys（程序调用密钥）</h1>
            <p className="yp-page-subtitle">
              创建与吊销长期程序调用凭证（<span className="yp-mono">yp_sk_</span> 前缀），用于脚本、CI 或外部服务调用平台 API 与 AG-UI SSE 流。
            </p>
          </div>
          <Space size={8}>
            <Button icon={<Terminal size={15} />} onClick={() => setQuickstartOpen(true)}>
              调用示例
            </Button>
            <Button type="primary" icon={<Plus size={15} />} onClick={handleOpenCreate}>
              新建 API Key
            </Button>
          </Space>
        </div>

        <div className="yp-panel">
          <Table<ApiKeyItem>
            rowKey="key_uid"
            loading={loading}
            dataSource={keys}
            pagination={
              total > pageSize
                ? {
                    current: page,
                    pageSize,
                    total,
                    showSizeChanger: true,
                    showTotal: (t) => `共 ${t} 条`,
                    onChange: (p, ps) => {
                      setPage(ps !== pageSize ? 1 : p);
                      setPageSize(ps);
                    },
                  }
                : false
            }
            locale={{ emptyText: "暂无 API Key，点击右上角「新建 API Key」创建" }}
            columns={[
              {
                title: "名称",
                dataIndex: "name",
                render: (name: string) => (
                  <Space size={6}>
                    <KeyRound size={14} style={{ color: "var(--yp-color-text-muted)" }} />
                    <span style={{ fontWeight: 500 }}>{name}</span>
                  </Space>
                ),
              },
              {
                title: "脱敏前缀",
                dataIndex: "key_prefix",
                render: (v: string) => <span className="yp-mono">{v}</span>,
              },
              {
                title: "作用域",
                dataIndex: "scopes",
                render: (scopes: string[]) => (
                  <Space size={4} wrap>
                    {(scopes?.length ? scopes : ["*"]).map((s) => (
                      <Tag key={s}>{s}</Tag>
                    ))}
                  </Space>
                ),
              },
              {
                title: "状态",
                key: "status",
                render: (_v, row) => {
                  if (!row.is_enabled) {
                    return <StatusBadge value="disabled" />;
                  }
                  if (isKeyExpired(row.expires_at)) {
                    return <Tag color="error">已过期</Tag>;
                  }
                  return <StatusBadge value="active" />;
                },
              },
              {
                title: "过期时间",
                dataIndex: "expires_at",
                render: (v: string | null) => <span className="yp-mono">{v || "永不过期"}</span>,
              },
              {
                title: "最近使用",
                dataIndex: "last_used_at",
                render: (v: string | null) => (
                  <span className="yp-mono" style={{ color: v ? undefined : "var(--yp-color-text-muted)" }}>
                    {v || "未使用"}
                  </span>
                ),
              },
              {
                title: "创建时间",
                dataIndex: "create_time",
                render: (v: string | null) => <span className="yp-mono">{v || "-"}</span>,
              },
              {
                title: "操作",
                key: "actions",
                width: 96,
                render: (_v, row) => (
                  <div className="yp-table-actions">
                    <Popconfirm
                      title={`确定吊销「${row.name}」吗？`}
                      description="吊销后使用该密钥的所有调用将立即返回 401，且无法恢复。"
                      okText="确认吊销"
                      okButtonProps={{ danger: true }}
                      cancelText="取消"
                      onConfirm={() => handleRevoke(row)}
                    >
                      <Button type="text" danger size="small" icon={<Trash2 size={13} />}>
                        吊销
                      </Button>
                    </Popconfirm>
                  </div>
                ),
              },
            ]}
          />
        </div>

      </div>

      <Drawer
        title="快速调用示例（Quickstart）"
        open={quickstartOpen}
        onClose={() => setQuickstartOpen(false)}
        width={640}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 16, minWidth: 0 }}>
          <Alert
            type="info"
            showIcon
            message="鉴权请求头说明"
            description={
              <span>
                所有业务接口均同时支持 <span className="yp-mono">Authorization: Bearer yp_sk_...</span> 与{" "}
                <span className="yp-mono">X-API-Key: yp_sk_...</span> 两种方式。
              </span>
            }
          />

          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 4 }}>
              <span style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>
                1. 单轮直连对话（最简：省略 threadId，服务端自动创建会话并在响应头 X-Session-Uid 返回）
              </span>
              <Button
                type="text"
                size="small"
                icon={copiedId === "qs-quick-chat" ? <Check size={13} /> : <Copy size={13} />}
                onClick={() => copyText(quickChatCurl, "qs-quick-chat")}
              >
                {copiedId === "qs-quick-chat" ? "已复制" : "复制"}
              </Button>
            </div>
            <pre className="yp-mono" style={CODE_BLOCK_STYLE}>
              {quickChatCurl}
            </pre>
          </div>

          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 4 }}>
              <span style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>
                2a. 多轮连续对话 — 先创建会话，从返回值 data.session_uid 获取会话 ID
              </span>
              <Button
                type="text"
                size="small"
                icon={copiedId === "qs-create-session" ? <Check size={13} /> : <Copy size={13} />}
                onClick={() => copyText(createSessionCurl, "qs-create-session")}
              >
                {copiedId === "qs-create-session" ? "已复制" : "复制"}
              </Button>
            </div>
            <pre className="yp-mono" style={CODE_BLOCK_STYLE}>
              {createSessionCurl}
            </pre>
          </div>

          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 4 }}>
              <span style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>
                2b. 多轮连续对话 — 将 session_uid 作为 threadId 传入以保持上下文记忆
              </span>
              <Button
                type="text"
                size="small"
                icon={copiedId === "qs-multi-turn" ? <Check size={13} /> : <Copy size={13} />}
                onClick={() => copyText(multiTurnCurl, "qs-multi-turn")}
              >
                {copiedId === "qs-multi-turn" ? "已复制" : "复制"}
              </Button>
            </div>
            <pre className="yp-mono" style={CODE_BLOCK_STYLE}>
              {multiTurnCurl}
            </pre>
          </div>

          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 4 }}>
              <span style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>
                3. 获取可用 Agent 列表（可选，如需在 forwardedProps.agent_uid 中指定特定 Agent）
              </span>
              <Button
                type="text"
                size="small"
                icon={copiedId === "qs-agents" ? <Check size={13} /> : <Copy size={13} />}
                onClick={() => copyText(bearerCurl, "qs-agents")}
              >
                {copiedId === "qs-agents" ? "已复制" : "复制"}
              </Button>
            </div>
            <pre className="yp-mono" style={CODE_BLOCK_STYLE}>
              {bearerCurl}
            </pre>
          </div>
        </div>
      </Drawer>

      <Modal
        title="新建 API Key"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        okText="创建"
        cancelText="取消"
        confirmLoading={creating}
        destroyOnHidden
      >
        <Form<CreateKeyFormValues> form={form} layout="vertical" onFinish={handleCreate} style={{ marginTop: 12 }}>
          <Form.Item
            label="密钥名称"
            name="name"
            rules={[
              { required: true, message: "请输入密钥名称" },
              { max: 128, message: "名称最长 128 个字符" },
            ]}
          >
            <Input placeholder="例如：CI 自动化调用 / 内部服务集成" maxLength={128} />
          </Form.Item>
          <Form.Item label="有效期" name="expiry_preset" rules={[{ required: true }]}>
            <Select options={EXPIRY_OPTIONS} />
          </Form.Item>
          {expiryPreset === "custom" ? (
            <Form.Item
              label="自定义有效天数（1 ~ 3650 天）"
              name="custom_days"
              rules={[{ required: true, message: "请输入有效天数" }]}
            >
              <InputNumber min={1} max={3650} style={{ width: "100%" }} placeholder="例如：180" />
            </Form.Item>
          ) : null}
        </Form>
      </Modal>

      <Modal
        title="API Key 已创建"
        open={Boolean(createdKey)}
        onCancel={() => setCreatedKey(null)}
        footer={[
          <Button key="close" type="primary" onClick={() => setCreatedKey(null)}>
            我已妥善保存
          </Button>,
        ]}
        width={680}
        styles={{ body: { maxHeight: "72vh", overflowY: "auto", overflowX: "hidden" } }}
      >
        {createdKey ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 14, marginTop: 8, minWidth: 0 }}>
            <Alert
              type="warning"
              showIcon
              message="明文密钥仅在此处显示一次"
              description="平台服务端仅保存该密钥的哈希值，关闭此弹窗后将无法再次查看完整明文。如遗失请吊销并重新创建。"
            />

            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 12, color: "var(--yp-color-text-secondary)", marginBottom: 6 }}>
                完整密钥（{createdKey.name}）
              </div>
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  padding: "10px 12px",
                  borderRadius: 8,
                  background: "var(--yp-color-surface-subtle)",
                  border: "1px solid var(--yp-color-border)",
                  minWidth: 0,
                }}
              >
                <span className="yp-mono" style={{ flex: 1, minWidth: 0, wordBreak: "break-all", fontSize: 13 }}>
                  {createdKey.api_key}
                </span>
                <Button
                  size="small"
                  icon={copiedId === "secret-key" ? <Check size={13} /> : <Copy size={13} />}
                  onClick={() => copyText(createdKey.api_key, "secret-key")}
                >
                  {copiedId === "secret-key" ? "已复制" : "复制"}
                </Button>
              </div>
            </div>

            <div style={{ minWidth: 0 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 4 }}>
                <span style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>Bearer 鉴权示例</span>
                <Button
                  type="text"
                  size="small"
                  icon={copiedId === "secret-bearer" ? <Check size={13} /> : <Copy size={13} />}
                  onClick={() => copyText(bearerCurl, "secret-bearer")}
                >
                  {copiedId === "secret-bearer" ? "已复制" : "复制"}
                </Button>
              </div>
              <pre className="yp-mono" style={CODE_BLOCK_STYLE}>
                {bearerCurl}
              </pre>
            </div>

            <div style={{ minWidth: 0 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 4 }}>
                <span style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>X-API-Key 鉴权示例</span>
                <Button
                  type="text"
                  size="small"
                  icon={copiedId === "secret-xkey" ? <Check size={13} /> : <Copy size={13} />}
                  onClick={() => copyText(xApiKeyCurl, "secret-xkey")}
                >
                  {copiedId === "secret-xkey" ? "已复制" : "复制"}
                </Button>
              </div>
              <pre className="yp-mono" style={CODE_BLOCK_STYLE}>
                {xApiKeyCurl}
              </pre>
            </div>
          </div>
        ) : null}
      </Modal>
    </div>
  );
}
