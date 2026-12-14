import { App as AntdApp, Button, Empty, Form, Input, Modal, Popconfirm, Select, Space, Switch, Tag } from "antd";
import { ArrowLeft, Pencil, Play, Plus, Search, Slash, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import {
  ApiError,
  createPromptTemplate,
  deletePromptTemplate,
  fetchPromptTemplates,
  getCachedUser,
  updatePromptTemplate,
  type MentionableAgentItem,
  type PromptTemplateItem,
  type PromptTemplatePayload,
} from "../api";

const CATEGORY_PRESETS = ["研发", "产品与架构", "协作效率", "数据与存储", "文档写作", "通用"];

const THINKING_OPTIONS = [
  { value: "enabled", label: "思考：开启（深度）" },
  { value: "auto", label: "思考：自动" },
  { value: "disabled", label: "思考：关闭" },
];

interface PromptTemplateManagerModalProps {
  open: boolean;
  startInCreate?: boolean;
  mentionableAgents: MentionableAgentItem[];
  onClose: () => void;
  onApplyTemplate: (template: PromptTemplateItem) => void;
  onChanged: () => void;
}

export function PromptTemplateManagerModal({
  open,
  startInCreate = false,
  mentionableAgents,
  onClose,
  onApplyTemplate,
  onChanged,
}: PromptTemplateManagerModalProps) {
  const { message } = AntdApp.useApp();
  const isAdmin = Boolean(getCachedUser()?.is_admin);
  const [form] = Form.useForm<PromptTemplatePayload>();

  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [items, setItems] = useState<PromptTemplateItem[]>([]);
  const [search, setSearch] = useState("");
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [mode, setMode] = useState<"list" | "edit">("list");
  const [editingItem, setEditingItem] = useState<PromptTemplateItem | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const list = await fetchPromptTemplates({ include_disabled: true });
      setItems(list);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载快捷模板失败");
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    if (!open) return;
    void loadAll();
    if (startInCreate) {
      setEditingItem(null);
      form.resetFields();
      form.setFieldsValue({
        category: "通用",
        is_enabled: true,
        is_shared: false,
        default_subagent_uids: [],
        default_thinking_mode: undefined,
      });
      setMode("edit");
    } else {
      setMode("list");
      setEditingItem(null);
    }
  }, [open, startInCreate, loadAll, form]);

  const categories = useMemo(() => {
    const set = new Set<string>(CATEGORY_PRESETS);
    items.forEach((it) => {
      if (it.category) set.add(it.category);
    });
    return Array.from(set);
  }, [items]);

  const filteredItems = useMemo(() => {
    const q = search.trim().toLowerCase();
    return items.filter((it) => {
      if (categoryFilter !== "all" && it.category !== categoryFilter) {
        return false;
      }
      if (!q) return true;
      return `${it.command} ${it.name} ${it.description} ${it.category} ${it.content}`.toLowerCase().includes(q);
    });
  }, [items, search, categoryFilter]);

  const openCreateForm = () => {
    setEditingItem(null);
    form.resetFields();
    form.setFieldsValue({
      category: "通用",
      is_enabled: true,
      is_shared: false,
      default_subagent_uids: [],
      default_thinking_mode: undefined,
    });
    setMode("edit");
  };

  const openEditForm = (item: PromptTemplateItem) => {
    setEditingItem(item);
    form.setFieldsValue({
      command: item.command,
      name: item.name,
      description: item.description,
      category: item.category || "通用",
      content: item.content,
      default_subagent_uids: item.default_subagent_uids || [],
      default_thinking_mode: item.default_thinking_mode || undefined,
      is_shared: item.is_shared,
      is_enabled: item.is_enabled,
    });
    setMode("edit");
  };

  const handleSave = async () => {
    try {
      const vals = await form.validateFields();
      const payload: PromptTemplatePayload = {
        command: String(vals.command || "").trim().replace(/^\/+/, "").toLowerCase(),
        name: String(vals.name || "").trim(),
        description: String(vals.description || "").trim(),
        category: String(vals.category || "通用").trim() || "通用",
        content: String(vals.content || ""),
        default_subagent_uids: vals.default_subagent_uids || [],
        default_thinking_mode: vals.default_thinking_mode || null,
        is_enabled: vals.is_enabled !== false,
        ...(isAdmin ? { is_shared: Boolean(vals.is_shared) } : {}),
      };
      setSaving(true);
      if (editingItem) {
        await updatePromptTemplate(editingItem.template_uid, payload);
        message.success("已更新快捷模板");
      } else {
        await createPromptTemplate(payload);
        message.success("已创建快捷模板");
      }
      await loadAll();
      onChanged();
      setMode("list");
      setEditingItem(null);
    } catch (err) {
      if (err instanceof ApiError) {
        message.error(err.message);
      }
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (uid: string) => {
    try {
      await deletePromptTemplate(uid);
      message.success("已删除快捷模板");
      await loadAll();
      onChanged();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除失败");
    }
  };

  return (
    <Modal
      open={open}
      onCancel={onClose}
      width={780}
      destroyOnHidden
      footer={
        mode === "edit" ? (
          <Space>
            <Button onClick={() => setMode("list")}>返回列表</Button>
            <Button type="primary" loading={saving} onClick={() => void handleSave()}>
              {editingItem ? "保存修改" : "创建模板"}
            </Button>
          </Space>
        ) : (
          <Button onClick={onClose}>关闭</Button>
        )
      }
      title={
        <Space size={8}>
          {mode === "edit" ? (
            <Button
              type="text"
              size="small"
              icon={<ArrowLeft size={14} />}
              onClick={() => setMode("list")}
              aria-label="返回"
            />
          ) : (
            <Slash size={15} />
          )}
          <span>
            {mode === "edit" ? (editingItem ? `编辑模板 /${editingItem.command}` : "新建快捷 Prompt 模板") : "快捷 Prompt 模板管理"}
          </span>
        </Space>
      }
    >
      {mode === "list" ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <Input
              allowClear
              prefix={<Search size={14} />}
              placeholder="搜索 /命令、标题、说明或正文…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ flex: "1 1 240px" }}
            />
            <Select
              value={categoryFilter}
              onChange={setCategoryFilter}
              style={{ width: 140 }}
              options={[
                { value: "all", label: "全部分类" },
                ...categories.map((c) => ({ value: c, label: c })),
              ]}
            />
            <Button type="primary" icon={<Plus size={14} />} onClick={openCreateForm}>
              新建模板
            </Button>
          </div>

          <div
            style={{
              maxHeight: 440,
              overflowY: "auto",
              display: "flex",
              flexDirection: "column",
              gap: 8,
              paddingRight: 2,
            }}
          >
            {loading ? (
              <div style={{ padding: 32, textAlign: "center", color: "var(--yp-color-text-muted)" }}>加载中…</div>
            ) : filteredItems.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无匹配的快捷模板" />
            ) : (
              filteredItems.map((item) => {
                const subNames = (item.default_subagent_uids || [])
                  .map((uid) => mentionableAgents.find((a) => a.agent_uid === uid)?.name || uid)
                  .slice(0, 3);
                return (
                  <div
                    key={item.template_uid}
                    className="yp-tpl-card"
                    style={{ opacity: item.is_enabled ? 1 : 0.6 }}
                  >
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <Space size={6} wrap>
                        <span className="yp-trigger-cmd yp-mono">/{item.command}</span>
                        <span style={{ fontWeight: 600, color: "var(--yp-color-text)" }}>{item.name}</span>
                        <Tag style={{ marginInlineEnd: 0 }}>{item.category || "通用"}</Tag>
                        <Tag color={item.is_shared ? "blue" : "default"} style={{ marginInlineEnd: 0 }}>
                          {item.is_shared ? "团队共享" : "个人私有"}
                        </Tag>
                        {!item.is_enabled ? (
                          <Tag color="warning" style={{ marginInlineEnd: 0 }}>
                            已停用
                          </Tag>
                        ) : null}
                        <span style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>
                          已用 {item.usage_count} 次
                        </span>
                      </Space>
                      {item.description ? (
                        <div style={{ fontSize: 12.5, color: "var(--yp-color-text-secondary)", marginTop: 4 }}>
                          {item.description}
                        </div>
                      ) : null}
                      {subNames.length > 0 || item.default_thinking_mode ? (
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 6 }}>
                          {subNames.map((n) => (
                            <Tag key={n} color="geekblue" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                              预设 @{n}
                            </Tag>
                          ))}
                          {item.default_thinking_mode ? (
                            <Tag color="purple" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                              {item.default_thinking_mode === "enabled"
                                ? "预设深度思考"
                                : item.default_thinking_mode === "auto"
                                  ? "预设自动思考"
                                  : "预设关闭思考"}
                            </Tag>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                    <Space size={4} style={{ flexShrink: 0 }}>
                      <Button
                        size="small"
                        type="primary"
                        ghost
                        icon={<Play size={12} />}
                        onClick={() => {
                          onApplyTemplate(item);
                          onClose();
                        }}
                      >
                        使用
                      </Button>
                      {item.can_manage ? (
                        <>
                          <Button
                            size="small"
                            icon={<Pencil size={12} />}
                            onClick={() => openEditForm(item)}
                            aria-label="编辑模板"
                          />
                          <Popconfirm
                            title={`确认删除 /${item.command} 模板吗？`}
                            okText="删除"
                            cancelText="取消"
                            okButtonProps={{ danger: true }}
                            onConfirm={() => void handleDelete(item.template_uid)}
                          >
                            <Button size="small" danger icon={<Trash2 size={12} />} aria-label="删除模板" />
                          </Popconfirm>
                        </>
                      ) : null}
                    </Space>
                  </div>
                );
              })
            )}
          </div>
        </div>
      ) : (
        <Form form={form} layout="vertical" style={{ marginTop: 8 }}>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Form.Item
              label="触发命令词"
              name="command"
              rules={[
                { required: true, message: "请输入命令词" },
                {
                  pattern: /^\/?[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}$/,
                  message: "仅支持字母/数字开头，含 a-z、0-9、_、-，1-32 位",
                },
              ]}
            >
              <Input prefix="/" placeholder="例如 review、weekly、sql" maxLength={33} />
            </Form.Item>
            <Form.Item
              label="模板标题"
              name="name"
              rules={[{ required: true, message: "请输入模板标题" }]}
            >
              <Input placeholder="例如 代码质量与安全审查" maxLength={128} />
            </Form.Item>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 2fr", gap: 12 }}>
            <Form.Item label="分类" name="category">
              <Select
                showSearch
                options={categories.map((c) => ({ value: c, label: c }))}
                placeholder="选择分类"
              />
            </Form.Item>
            <Form.Item label="简短说明" name="description">
              <Input placeholder="一句话说明适用场景（展示在 / 浮层中）" maxLength={200} />
            </Form.Item>
          </div>

          <Form.Item
            label="模板正文（支持 {{占位符}}，套用后会自动高亮选中首段占位方便粘贴覆盖）"
            name="content"
            rules={[{ required: true, message: "请输入模板正文" }]}
          >
            <Input.TextArea
              rows={6}
              placeholder={"请帮我审查以下代码的安全性与性能瓶颈：\n\n{{粘贴代码}}"}
              maxLength={20000}
              showCount
            />
          </Form.Item>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Form.Item label="可选联动：默认 @ 协同子 Agent" name="default_subagent_uids">
              <Select
                mode="multiple"
                allowClear
                maxCount={5}
                placeholder="套用模板时自动附带的 @Agent 芯片"
                options={mentionableAgents.map((a) => ({
                  value: a.agent_uid,
                  label: `${a.name} (@${a.code})`,
                }))}
              />
            </Form.Item>
            <Form.Item label="可选联动：默认思考模式" name="default_thinking_mode">
              <Select allowClear placeholder="不切换当前思考模式" options={THINKING_OPTIONS} />
            </Form.Item>
          </div>

          <Space size={24}>
            <Form.Item label="启用状态" name="is_enabled" valuePropName="checked" style={{ marginBottom: 0 }}>
              <Switch checkedChildren="启用" unCheckedChildren="停用" />
            </Form.Item>
            {isAdmin ? (
              <Form.Item label="团队共享（全员可见只读）" name="is_shared" valuePropName="checked" style={{ marginBottom: 0 }}>
                <Switch checkedChildren="共享" unCheckedChildren="私有" />
              </Form.Item>
            ) : null}
          </Space>
        </Form>
      )}
    </Modal>
  );
}
