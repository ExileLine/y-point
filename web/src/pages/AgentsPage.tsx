import { App as AntdApp, Button, Empty, Form, Input, Modal, Pagination, Popconfirm, Segmented, Select, Space, Spin, Table, Tag, Tooltip } from "antd";
import { Bot, Copy, Eye, LayoutGrid, List, MessageSquare, Pencil, Plus, Rocket, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import {
  ApiError,
  cloneAgent,
  isEmbeddingModel,
  request,
  type AgentItem,
  type ModelConfigItem,
  type PaginatedResult,
  type SessionItem,
} from "../api";
import { StatusBadge } from "../components/StatusBadge";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

const VISIBILITY_META: Record<string, { label: string; color: string }> = {
  private: { label: "私有", color: "default" },
  workspace: { label: "工作区共享", color: "cyan" },
  public: { label: "全局公开", color: "green" },
};

export default function AgentsPage() {
  const navigate = useNavigate();
  const { message } = AntdApp.useApp();
  const [agents, setAgents] = useState<AgentItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(12);
  const [models, setModels] = useState<ModelConfigItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const debouncedSearch = useDebouncedValue(search, 300);
  const prevDebouncedRef = useRef(debouncedSearch.trim());

  useEffect(() => {
    const trimmed = debouncedSearch.trim();
    if (trimmed === prevDebouncedRef.current) {
      return;
    }
    prevDebouncedRef.current = trimmed;
    setAppliedQuery((cur) => {
      if (cur === trimmed) return cur;
      setPage(1);
      return trimmed;
    });
  }, [debouncedSearch]);
  const [viewMode, setViewMode] = useState<"card" | "table">("card");
  const [createOpen, setCreateOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [cloningUid, setCloningUid] = useState<string | null>(null);
  const [form] = Form.useForm();

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      params.set("page", String(page));
      params.set("page_size", String(pageSize));
      if (appliedQuery) {
        params.set("q", appliedQuery);
      }
      const [agentPage, modelPage] = await Promise.all([
        request<PaginatedResult<AgentItem>>(`/api/v1/agents?${params.toString()}`),
        request<PaginatedResult<ModelConfigItem>>("/api/v1/llm/models?page=1&page_size=100"),
      ]);
      if (agentPage.items.length === 0 && agentPage.total > 0 && page > 1) {
        setPage(Math.max(1, Math.ceil(agentPage.total / pageSize)));
        return;
      }
      setAgents(agentPage.items);
      setTotal(agentPage.total);
      setModels(modelPage.items);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载 Agent 列表失败");
    } finally {
      setLoading(false);
    }
  }, [appliedQuery, message, page, pageSize]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const openCreateModal = () => {
    const defaultModelUid =
      chatModels.find((m) => m.is_enabled && m.is_default)?.model_uid ||
      chatModels.find((m) => m.is_enabled)?.model_uid ||
      chatModels[0]?.model_uid ||
      undefined;
    form.resetFields();
    form.setFieldsValue({
      model_uid: defaultModelUid,
      visibility: "workspace",
      tags_json: [],
      system_prompt: "你是一个专业、严谨的 AI 助手。",
    });
    setCreateOpen(true);
  };

  const handleCreate = async () => {
    const values = await form.validateFields();
    setSaving(true);
    try {
      const payload = {
        ...values,
        fallback_model_uid:
          values.fallback_model_uid && values.fallback_model_uid !== values.model_uid
            ? values.fallback_model_uid
            : null,
      };
      const created = await request<AgentItem>("/api/v1/agents", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      message.success("已创建 Agent");
      setCreateOpen(false);
      form.resetFields();
      navigate(`/agents/${created.agent_uid}`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "创建 Agent 失败");
    } finally {
      setSaving(false);
    }
  };

  const handleStartChat = async (agentUid: string) => {
    try {
      const sess = await request<SessionItem>("/api/v1/sessions", {
        method: "POST",
        body: JSON.stringify({ default_agent_uid: agentUid, title: "新对话" }),
      });
      navigate(`/chat?session=${sess.session_uid}`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "创建对话失败");
    }
  };

  const handleDelete = async (agentUid: string) => {
    try {
      await request(`/api/v1/agents/${agentUid}`, { method: "DELETE" });
      message.success("已删除 Agent");
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除失败");
    }
  };

  const handleClone = async (row: AgentItem) => {
    if (cloningUid) return;
    setCloningUid(row.agent_uid);
    try {
      const cloned = await cloneAgent(row.agent_uid);
      message.success(`已克隆为你的私有 Agent「${cloned.name}」`);
      navigate(`/agents/${cloned.agent_uid}`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "克隆 Agent 失败");
    } finally {
      setCloningUid(null);
    }
  };

  const chatModels = useMemo(() => models.filter((m) => !isEmbeddingModel(m)), [models]);
  const selectedCreateModelUid = Form.useWatch("model_uid", form) as string | undefined;
  const fallbackCreateModels = useMemo(
    () => chatModels.filter((m) => m.model_uid !== selectedCreateModelUid),
    [chatModels, selectedCreateModelUid],
  );

  const modelNameMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const m of models) {
      map.set(m.model_uid, m.display_name || m.model_code);
    }
    return map;
  }, [models]);

  const filtered = agents;

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">Agent 管理</h1>
            <p className="yp-page-subtitle">
              全局唯一的默认主 Agent 由系统初始化自动生成，对话时按用户消息动态匹配并调度下方已启用的业务 Agent，无需手动绑定。
            </p>
          </div>
          <Button type="primary" icon={<Plus size={15} />} onClick={openCreateModal}>
            新建 Agent
          </Button>
        </div>

        <div className={viewMode === "table" ? "yp-section-card" : ""}>
          <div style={{ marginBottom: 16, display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <Input.Search
              allowClear
              placeholder="搜索 Agent 名称、编码或简介"
              style={{ maxWidth: 340 }}
              value={search}
              onChange={(e) => {
                const v = e.target.value;
                setSearch(v);
                if (!v.trim() && appliedQuery) {
                  setAppliedQuery("");
                  setPage(1);
                }
              }}
              onSearch={(v) => {
                setAppliedQuery(v.trim());
                setPage(1);
              }}
            />
            <Segmented
              value={viewMode}
              onChange={(val) => setViewMode(val as "card" | "table")}
              options={[
                {
                  value: "card",
                  label: (
                    <Space size={4}>
                      <LayoutGrid size={13} />
                      <span>卡片</span>
                    </Space>
                  ),
                },
                {
                  value: "table",
                  label: (
                    <Space size={4}>
                      <List size={13} />
                      <span>表格</span>
                    </Space>
                  ),
                },
              ]}
            />
          </div>

          {viewMode === "card" ? (
            loading ? (
              <div style={{ padding: "48px 0", textAlign: "center" }}>
                <Spin />
              </div>
            ) : filtered.length === 0 ? (
              <Empty description="暂无匹配的 Agent" style={{ padding: "40px 0" }} />
            ) : (
              <>
              <div className="yp-agent-grid">
                {filtered.map((row) => (
                  <div key={row.agent_uid} className="yp-agent-card">
                    <div className="yp-agent-card-head">
                      <div className="yp-agent-card-title-wrap">
                        <span className={`yp-agent-card-icon${row.is_default ? "" : " is-specialist"}`}>
                          <Bot size={16} />
                        </span>
                        <div style={{ minWidth: 0 }}>
                          <Space size={6} wrap>
                            <span className="yp-agent-card-name" title={row.name}>
                              {row.name}
                            </span>
                            {row.is_default ? <Tag color="blue" style={{ marginInlineEnd: 0 }}>默认主 Agent</Tag> : null}
                            {!row.is_default && VISIBILITY_META[row.visibility] ? (
                              <Tag color={VISIBILITY_META[row.visibility].color} style={{ marginInlineEnd: 0 }}>
                                {VISIBILITY_META[row.visibility].label}
                              </Tag>
                            ) : null}
                            {row.can_manage === false ? <Tag style={{ marginInlineEnd: 0 }}>只读</Tag> : null}
                          </Space>
                        </div>
                      </div>
                      <StatusBadge value={row.is_enabled ? "active" : "disabled"} />
                    </div>

                    <div className="yp-agent-card-meta yp-mono">
                      <span>{row.code}</span>
                      <span>·</span>
                      <span>v{row.config_version}</span>
                      <span>·</span>
                      <span>{modelNameMap.get(row.model_uid) || row.model_uid}</span>
                    </div>

                    <div className="yp-agent-card-desc" title={row.description || "未填写简介"}>
                      {row.description || "未填写简介"}
                    </div>

                    {row.tags_json?.length ? (
                      <Space size={4} wrap>
                        {row.tags_json.map((tag) => (
                          <Tag key={tag} style={{ marginInlineEnd: 0 }}>
                            {tag}
                          </Tag>
                        ))}
                      </Space>
                    ) : null}

                    <div className="yp-agent-card-footer">
                      <Button
                        size="small"
                        className="yp-card-primary-btn"
                        icon={<MessageSquare size={13} />}
                        onClick={() => handleStartChat(row.agent_uid)}
                      >
                        发起对话
                      </Button>
                      <div className="yp-card-icon-actions">
                        <Tooltip title="克隆为我的私有副本">
                          <Button
                            type="text"
                            size="small"
                            className="yp-card-icon-btn"
                            aria-label="克隆副本"
                            loading={cloningUid === row.agent_uid}
                            icon={<Copy size={14} />}
                            onClick={() => void handleClone(row)}
                          />
                        </Tooltip>
                        <Tooltip title="发布为业务轻应用">
                          <Button
                            type="text"
                            size="small"
                            className="yp-card-icon-btn"
                            aria-label="发布为业务轻应用"
                            icon={<Rocket size={14} />}
                            onClick={() => navigate(`/apps?publish_agent=${encodeURIComponent(row.agent_uid)}`)}
                          />
                        </Tooltip>
                        <Tooltip title={row.can_manage === false ? "查看配置（只读）" : "配置 Agent"}>
                          <Button
                            type="text"
                            size="small"
                            className="yp-card-icon-btn"
                            aria-label={row.can_manage === false ? "查看配置" : "配置 Agent"}
                            icon={row.can_manage === false ? <Eye size={14} /> : <Pencil size={14} />}
                            onClick={() => navigate(`/agents/${row.agent_uid}`)}
                          />
                        </Tooltip>
                        {!row.is_default && row.can_manage !== false ? (
                          <Tooltip title="删除 Agent">
                            <Popconfirm
                              title={`确定删除 Agent「${row.name}」吗？`}
                              onConfirm={() => handleDelete(row.agent_uid)}
                            >
                              <Button
                                type="text"
                                danger
                                size="small"
                                className="yp-card-icon-btn"
                                aria-label="删除 Agent"
                                icon={<Trash2 size={14} />}
                              />
                            </Popconfirm>
                          </Tooltip>
                        ) : null}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
              {total > pageSize ? (
                <div style={{ marginTop: 16, display: "flex", justifyContent: "flex-end" }}>
                  <Pagination
                    current={page}
                    pageSize={pageSize}
                    total={total}
                    showSizeChanger
                    pageSizeOptions={[12, 24, 48]}
                    showTotal={(t) => `共 ${t} 个`}
                    onChange={(p, ps) => {
                      setPage(ps !== pageSize ? 1 : p);
                      setPageSize(ps);
                    }}
                  />
                </div>
              ) : null}
            </>
            )
          ) : (
            <Table<AgentItem>
              rowKey="agent_uid"
              loading={loading}
              dataSource={filtered}
              pagination={{
                current: page,
                pageSize,
                total,
                showSizeChanger: true,
                pageSizeOptions: [12, 24, 48],
                showTotal: (t) => `共 ${t} 个`,
                onChange: (p, ps) => {
                  setPage(ps !== pageSize ? 1 : p);
                  setPageSize(ps);
                },
              }}
              columns={[
                {
                  title: "名称",
                  dataIndex: "name",
                  width: 240,
                  render: (_val, row) => (
                    <div>
                      <Space size={6} wrap>
                        <span style={{ fontWeight: 500 }}>{row.name}</span>
                        {row.is_default ? <Tag color="blue" style={{ marginInlineEnd: 0 }}>默认主 Agent</Tag> : null}
                        {!row.is_default && VISIBILITY_META[row.visibility] ? (
                          <Tag color={VISIBILITY_META[row.visibility].color} style={{ marginInlineEnd: 0 }}>
                            {VISIBILITY_META[row.visibility].label}
                          </Tag>
                        ) : null}
                        {row.can_manage === false ? <Tag style={{ marginInlineEnd: 0 }}>只读</Tag> : null}
                      </Space>
                      <div className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                        {row.code} · v{row.config_version}
                      </div>
                    </div>
                  ),
                },
                {
                  title: "职责简介与匹配标签",
                  dataIndex: "description",
                  render: (_val, row) => (
                    <div>
                      <div style={{ fontSize: 13 }}>{row.description || "未填写简介"}</div>
                      {row.tags_json?.length ? (
                        <Space size={4} wrap style={{ marginTop: 4 }}>
                          {row.tags_json.map((tag) => (
                            <Tag key={tag}>{tag}</Tag>
                          ))}
                        </Space>
                      ) : null}
                    </div>
                  ),
                },
                {
                  title: "启停",
                  dataIndex: "is_enabled",
                  width: 90,
                  render: (val: boolean) => <StatusBadge value={val ? "active" : "disabled"} />,
                },
                {
                  title: "操作",
                  key: "actions",
                  width: 268,
                  render: (_val, row) => (
                    <div className="yp-table-actions">
                      <Button
                        type="text"
                        size="small"
                        className="yp-action-primary"
                        icon={<MessageSquare size={13} />}
                        onClick={() => handleStartChat(row.agent_uid)}
                      >
                        对话
                      </Button>
                      <Button
                        type="text"
                        size="small"
                        className="yp-action-secondary"
                        icon={row.can_manage === false ? <Eye size={13} /> : <Pencil size={13} />}
                        onClick={() => navigate(`/agents/${row.agent_uid}`)}
                      >
                        {row.can_manage === false ? "查看" : "配置"}
                      </Button>
                      <Button
                        type="text"
                        size="small"
                        className="yp-action-secondary"
                        loading={cloningUid === row.agent_uid}
                        icon={<Copy size={13} />}
                        onClick={() => void handleClone(row)}
                      >
                        克隆
                      </Button>
                      {!row.is_default && row.can_manage !== false ? (
                        <>
                          <span className="yp-table-action-divider" aria-hidden="true" />
                          <Popconfirm
                            title={`确定删除 Agent「${row.name}」吗？`}
                            onConfirm={() => handleDelete(row.agent_uid)}
                          >
                            <Button type="text" danger size="small" icon={<Trash2 size={13} />}>
                              删除
                            </Button>
                          </Popconfirm>
                        </>
                      ) : null}
                    </div>
                  ),
                },
              ]}
            />
          )}
        </div>

        <Modal
          title="新建 Agent"
          open={createOpen}
          confirmLoading={saving}
          onOk={handleCreate}
          onCancel={() => setCreateOpen(false)}
        >
          <Form
            form={form}
            layout="vertical"
            initialValues={{
              visibility: "workspace",
              tags_json: [],
              system_prompt: "你是一个专业、严谨的 AI 助手。",
            }}
          >
            <Form.Item label="名称" name="name" rules={[{ required: true, message: "请输入名称" }]}>
              <Input placeholder="例如：代码审查专家" />
            </Form.Item>
            <Form.Item label="唯一编码" name="code" rules={[{ required: true, message: "请输入编码" }]}>
              <Input placeholder="例如：code_reviewer" />
            </Form.Item>
            <Form.Item
              label="可见范围"
              name="visibility"
              extra="设为私有仅本人可见与调用；设为工作区共享则全员可对话与 @ 协同，但仅创建者/管理员可修改。"
            >
              <Select
                options={[
                  { value: "private", label: "私有（仅自己可见与调用）" },
                  { value: "workspace", label: "工作区共享（全员可用，仅自己可改）" },
                  { value: "public", label: "全局公开（全员可用，仅自己可改）" },
                ]}
              />
            </Form.Item>
            <Form.Item label="默认模型" name="model_uid" rules={[{ required: true, message: "请选择模型" }]}>
              <Select
                options={chatModels.map((m) => ({
                  value: m.model_uid,
                  label: `${m.display_name} (${m.model_code})`,
                }))}
                onChange={(nextUid) => {
                  if (form.getFieldValue("fallback_model_uid") === nextUid) {
                    form.setFieldValue("fallback_model_uid", null);
                  }
                }}
              />
            </Form.Item>
            <Form.Item
              label="备用模型（自动降级，可选）"
              name="fallback_model_uid"
              extra="主模型超时、限流或上游异常时自动无缝切换，不填则不启用。"
            >
              <Select
                allowClear
                placeholder="可选：选择一个备用模型作为高可用兜底"
                options={fallbackCreateModels.map((m) => ({
                  value: m.model_uid,
                  label: `${m.display_name} (${m.model_code})`,
                }))}
              />
            </Form.Item>
            <Form.Item
              label="职责简介"
              name="description"
              extra="默认主 Agent 在对话中会依据名称、职责简介与能力标签自动匹配并调用该 Agent。"
            >
              <Input.TextArea rows={2} placeholder="清晰描述该 Agent 擅长处理的任务类型与场景" />
            </Form.Item>
            <Form.Item label="能力标签" name="tags_json">
              <Select mode="tags" tokenSeparators={[",", "，", " "]} placeholder="输入标签后回车，如：调研、架构、SQL" />
            </Form.Item>
            <Form.Item label="系统指令" name="system_prompt">
              <Input.TextArea rows={3} />
            </Form.Item>
          </Form>
        </Modal>
      </div>
    </div>
  );
}
