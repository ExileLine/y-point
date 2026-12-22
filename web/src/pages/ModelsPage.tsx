import { App as AntdApp, Button, Form, Input, InputNumber, Modal, Popconfirm, Radio, Segmented, Select, Space, Switch, Table, Tabs, Tag, Tooltip } from "antd";
import { Pencil, Plus, RefreshCw, Search, Trash2, Wand2, Wifi } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  applyModelToAgents,
  getCachedUser,
  isEmbeddingModel,
  request,
  type AgentItem,
  type DiscoveredModelItem,
  type ModelConfigItem,
  type ModelProviderItem,
  type PaginatedResult,
  type ProviderModelDiscoveryResult,
} from "../api";
import { StatusBadge } from "../components/StatusBadge";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

function parseProviderPasteOrKey(raw: string): { apiKey: string; baseUrl?: string; strippedPrefix: boolean } {
  const trimmed = String(raw || "").trim();
  const lines = trimmed
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  let extractedUrl: string | undefined;
  let tokenCandidate = trimmed;
  if (lines.length > 1) {
    const urlLine = lines.find((line) => /^https?:\/\/\S+$/i.test(line));
    const keyLine = lines.find((line) => !/^https?:\/\/\S+$/i.test(line));
    if (urlLine) extractedUrl = urlLine;
    if (keyLine) tokenCandidate = keyLine;
  }
  const stripped = tokenCandidate.replace(/^\s*(?:authorization\s*:\s*(?:bearer\s+)?|bearer\s+)/i, "").trim();
  return {
    apiKey: stripped,
    baseUrl: extractedUrl,
    strippedPrefix: stripped !== trimmed || Boolean(extractedUrl),
  };
}

export default function ModelsPage() {
  const { message } = AntdApp.useApp();
  const [providers, setProviders] = useState<ModelProviderItem[]>([]);
  const [providersTotal, setProvidersTotal] = useState(0);
  const [providersPage, setProvidersPage] = useState(1);
  const [providersPageSize, setProvidersPageSize] = useState(20);
  const [providerSearch, setProviderSearch] = useState("");
  const [appliedProviderQuery, setAppliedProviderQuery] = useState("");
  const debouncedProviderSearch = useDebouncedValue(providerSearch, 300);
  const prevProviderSearchRef = useRef(debouncedProviderSearch.trim());
  const [allProviders, setAllProviders] = useState<ModelProviderItem[]>([]);
  const [models, setModels] = useState<ModelConfigItem[]>([]);
  const [modelsTotal, setModelsTotal] = useState(0);
  const [modelsPage, setModelsPage] = useState(1);
  const [modelsPageSize, setModelsPageSize] = useState(20);
  const [modelSearch, setModelSearch] = useState("");
  const [appliedModelQuery, setAppliedModelQuery] = useState("");
  const debouncedModelSearch = useDebouncedValue(modelSearch, 300);
  const prevModelSearchRef = useRef(debouncedModelSearch.trim());
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const trimmed = debouncedProviderSearch.trim();
    if (trimmed === prevProviderSearchRef.current) return;
    prevProviderSearchRef.current = trimmed;
    setAppliedProviderQuery((cur) => {
      if (cur === trimmed) return cur;
      setProvidersPage(1);
      return trimmed;
    });
  }, [debouncedProviderSearch]);

  useEffect(() => {
    const trimmed = debouncedModelSearch.trim();
    if (trimmed === prevModelSearchRef.current) return;
    prevModelSearchRef.current = trimmed;
    setAppliedModelQuery((cur) => {
      if (cur === trimmed) return cur;
      setModelsPage(1);
      return trimmed;
    });
  }, [debouncedModelSearch]);
  const [providerModal, setProviderModal] = useState(false);
  const [editingProvider, setEditingProvider] = useState<ModelProviderItem | null>(null);
  const [savingProvider, setSavingProvider] = useState(false);
  const [modelModal, setModelModal] = useState(false);
  const [editingModel, setEditingModel] = useState<ModelConfigItem | null>(null);
  const [savingModel, setSavingModel] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  const [discoveredModels, setDiscoveredModels] = useState<DiscoveredModelItem[]>([]);
  const [discoveryNote, setDiscoveryNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [selectedDiscoveredCode, setSelectedDiscoveredCode] = useState<string | undefined>(undefined);
  const [applyModalModel, setApplyModalModel] = useState<ModelConfigItem | null>(null);
  const [applyScope, setApplyScope] = useState<"all" | "demo_only" | "selected">("all");
  const [applyAgents, setApplyAgents] = useState<AgentItem[]>([]);
  const [loadingApplyAgents, setLoadingApplyAgents] = useState(false);
  const [selectedApplyAgentUids, setSelectedApplyAgentUids] = useState<string[]>([]);
  const [applyingModel, setApplyingModel] = useState(false);
  const [providerForm] = Form.useForm();
  const [modelForm] = Form.useForm();
  const watchedModelPurpose = Form.useWatch("model_purpose", modelForm) as "chat" | "embedding" | undefined;
  const isAdmin = Boolean(getCachedUser()?.is_admin);

  const manageableProviders = useMemo(
    () => (allProviders.length ? allProviders : providers).filter((p) => p.can_manage !== false),
    [allProviders, providers],
  );

  const providerMap = useMemo(() => {
    const map = new Map<string, ModelProviderItem>();
    for (const p of allProviders.length ? allProviders : providers) {
      map.set(p.provider_uid, p);
    }
    return map;
  }, [allProviders, providers]);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const pParams = new URLSearchParams({
        page: String(providersPage),
        page_size: String(providersPageSize),
      });
      if (appliedProviderQuery) {
        pParams.set("q", appliedProviderQuery);
      }
      const mParams = new URLSearchParams({
        page: String(modelsPage),
        page_size: String(modelsPageSize),
      });
      if (appliedModelQuery) {
        mParams.set("q", appliedModelQuery);
      }
      const [pPage, mPage, allPPage] = await Promise.all([
        request<PaginatedResult<ModelProviderItem>>(`/api/v1/llm/providers?${pParams.toString()}`),
        request<PaginatedResult<ModelConfigItem>>(`/api/v1/llm/models?${mParams.toString()}`),
        request<PaginatedResult<ModelProviderItem>>("/api/v1/llm/providers?page=1&page_size=100"),
      ]);
      let clamped = false;
      if (pPage.items.length === 0 && pPage.total > 0 && providersPage > 1) {
        setProvidersPage(Math.max(1, Math.ceil(pPage.total / providersPageSize)));
        clamped = true;
      }
      if (mPage.items.length === 0 && mPage.total > 0 && modelsPage > 1) {
        setModelsPage(Math.max(1, Math.ceil(mPage.total / modelsPageSize)));
        clamped = true;
      }
      if (clamped) {
        return;
      }
      setProviders(pPage.items);
      setProvidersTotal(pPage.total);
      setAllProviders(allPPage.items);
      setModels(mPage.items);
      setModelsTotal(mPage.total);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载模型配置失败");
    } finally {
      setLoading(false);
    }
  }, [appliedModelQuery, appliedProviderQuery, message, modelsPage, modelsPageSize, providersPage, providersPageSize]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleDiscoverModels = useCallback(
    async (providerUid: string) => {
      if (!providerUid) {
        setDiscoveredModels([]);
        setDiscoveryNote(null);
        return;
      }
      setDiscovering(true);
      setDiscoveryNote(null);
      try {
        const res = await request<ProviderModelDiscoveryResult>(
          `/api/v1/llm/providers/${providerUid}/discover-models`,
        );
        setDiscoveredModels(res.models || []);
        setDiscoveryNote({ ok: res.ok, text: res.message });
      } catch (err) {
        setDiscoveredModels([]);
        setDiscoveryNote({
          ok: false,
          text: err instanceof ApiError ? err.message : "发现模型失败，可手动输入模型编码",
        });
      } finally {
        setDiscovering(false);
      }
    },
    [],
  );

  const openAddModelModal = (presetProviderUid?: string) => {
    const targetProviderUid = presetProviderUid || manageableProviders[0]?.provider_uid;
    if (!targetProviderUid) {
      message.warning("请先新增自己的模型供应商后再添加模型");
      return;
    }
    setEditingModel(null);
    modelForm.resetFields();
    modelForm.setFieldsValue({
      provider_uid: targetProviderUid,
      model_purpose: "chat",
      supports_reasoning: true,
      supports_tools: true,
      supports_vision: false,
      max_output_tokens: 8192,
      sort_order: 0,
      is_enabled: true,
      is_default: false,
    });
    setSelectedDiscoveredCode(undefined);
    setDiscoveredModels([]);
    setDiscoveryNote(null);
    setModelModal(true);
    if (targetProviderUid) {
      void handleDiscoverModels(targetProviderUid);
    }
  };

  const openEditModelModal = (model: ModelConfigItem) => {
    setEditingModel(model);
    modelForm.resetFields();
    modelForm.setFieldsValue({
      provider_uid: model.provider_uid,
      model_code: model.model_code,
      display_name: model.display_name,
      model_purpose: isEmbeddingModel(model) ? "embedding" : "chat",
      supports_reasoning: model.supports_reasoning,
      supports_tools: model.supports_tools,
      supports_vision: model.supports_vision,
      max_output_tokens: model.max_output_tokens ?? 8192,
      sort_order: model.sort_order ?? 0,
      is_enabled: model.is_enabled,
      is_default: model.is_default,
    });
    setSelectedDiscoveredCode(undefined);
    setDiscoveredModels([]);
    setDiscoveryNote(null);
    setModelModal(true);
  };

  const handleSelectDiscoveredModel = (modelCode: string | undefined) => {
    setSelectedDiscoveredCode(modelCode);
    if (!modelCode) return;
    const found = discoveredModels.find((m) => m.model_code === modelCode);
    if (!found) return;
    const isEmb = Boolean(found.is_embedding);
    modelForm.setFieldsValue({
      model_code: found.model_code,
      display_name: found.display_name || found.model_code,
      model_purpose: isEmb ? "embedding" : "chat",
      supports_reasoning: isEmb ? false : found.supports_reasoning,
      supports_tools: isEmb ? false : found.supports_tools,
      supports_vision: isEmb ? false : found.supports_vision,
    });
  };

  const openCreateProviderModal = () => {
    setEditingProvider(null);
    providerForm.resetFields();
    providerForm.setFieldsValue({
      provider_type: "openai_compatible",
      timeout_seconds: 120,
      max_retries: 2,
      is_enabled: true,
      is_default: false,
      is_shared: false,
    });
    setProviderModal(true);
  };

  const openEditProviderModal = (provider: ModelProviderItem) => {
    setEditingProvider(provider);
    providerForm.resetFields();
    providerForm.setFieldsValue({
      name: provider.name,
      code: provider.code,
      provider_type: provider.provider_type,
      base_url: provider.base_url || "",
      api_key: "",
      timeout_seconds: provider.timeout_seconds ?? 120,
      max_retries: provider.max_retries ?? 2,
      is_enabled: provider.is_enabled,
      is_default: provider.is_default,
      is_shared: Boolean(provider.is_shared),
      remark: provider.remark || "",
    });
    setProviderModal(true);
  };

  const handleSaveProvider = async () => {
    const values = await providerForm.validateFields();
    setSavingProvider(true);
    try {
      const basePayload: Record<string, unknown> = {
        name: String(values.name || "").trim(),
        provider_type: values.provider_type,
        base_url: String(values.base_url || "").trim() || null,
        timeout_seconds: values.timeout_seconds ?? 120,
        max_retries: values.max_retries ?? 2,
        is_enabled: Boolean(values.is_enabled),
        is_default: Boolean(values.is_default),
        remark: String(values.remark || "").trim() || null,
      };
      if (isAdmin && editingProvider?.code !== "local_demo") {
        basePayload.is_shared = Boolean(values.is_shared);
      }
      const rawKey = parseProviderPasteOrKey(String(values.api_key || "")).apiKey;
      if (rawKey) {
        basePayload.api_key = rawKey;
      }

      if (editingProvider) {
        await request(`/api/v1/llm/providers/${editingProvider.provider_uid}`, {
          method: "PUT",
          body: JSON.stringify(basePayload),
        });
        message.success("已更新模型供应商");
      } else {
        await request("/api/v1/llm/providers", {
          method: "POST",
          body: JSON.stringify({
            ...basePayload,
            code: String(values.code || "").trim(),
          }),
        });
        message.success("已添加模型供应商");
      }
      setProviderModal(false);
      setEditingProvider(null);
      providerForm.resetFields();
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : editingProvider ? "更新供应商失败" : "添加供应商失败");
    } finally {
      setSavingProvider(false);
    }
  };

  const handleDeleteProvider = async (providerUid: string) => {
    try {
      await request(`/api/v1/llm/providers/${providerUid}`, { method: "DELETE" });
      message.success("已删除模型供应商");
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除供应商失败");
    }
  };

  const handleTestProvider = async (uid: string) => {
    try {
      const res = await request<{ ok: boolean; message: string }>(`/api/v1/llm/providers/${uid}/test`, {
        method: "POST",
      });
      if (res.ok) {
        message.success(res.message);
      } else {
        message.warning(res.message);
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "测试连通性失败");
    }
  };

  const handleSaveModel = async () => {
    const values = await modelForm.validateFields();
    setSavingModel(true);
    try {
      const isEmb = values.model_purpose === "embedding";
      const capabilities: string[] = isEmb
        ? ["embedding"]
        : [
            "chat",
            ...(values.supports_tools ? ["tool_calling"] : []),
            ...(values.supports_reasoning ? ["reasoning"] : []),
            ...(values.supports_vision ? ["vision"] : []),
          ];
      const commonPayload = {
        display_name: String(values.display_name || "").trim(),
        capabilities_json: capabilities,
        supports_reasoning: isEmb ? false : Boolean(values.supports_reasoning),
        supports_tools: isEmb ? false : Boolean(values.supports_tools),
        supports_vision: isEmb ? false : Boolean(values.supports_vision),
        max_output_tokens: values.max_output_tokens ?? 8192,
        sort_order: values.sort_order ?? 0,
        is_enabled: Boolean(values.is_enabled),
        is_default: isEmb ? false : Boolean(values.is_default),
      };
      if (editingModel) {
        await request(`/api/v1/llm/models/${editingModel.model_uid}`, {
          method: "PUT",
          body: JSON.stringify(commonPayload),
        });
        message.success("已更新模型配置");
      } else {
        await request("/api/v1/llm/models", {
          method: "POST",
          body: JSON.stringify({
            ...commonPayload,
            provider_uid: values.provider_uid,
            model_code: String(values.model_code || "").trim(),
          }),
        });
        message.success("已添加模型配置");
      }
      setModelModal(false);
      setEditingModel(null);
      modelForm.resetFields();
      setSelectedDiscoveredCode(undefined);
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : editingModel ? "更新模型失败" : "添加模型失败");
    } finally {
      setSavingModel(false);
    }
  };

  const handleDeleteModel = async (modelUid: string) => {
    try {
      await request(`/api/v1/llm/models/${modelUid}`, { method: "DELETE" });
      message.success("已删除模型配置");
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除模型失败");
    }
  };

  const openApplyModal = async (model: ModelConfigItem) => {
    setApplyModalModel(model);
    setApplyScope("all");
    setSelectedApplyAgentUids([]);
    setLoadingApplyAgents(true);
    try {
      const res = await request<PaginatedResult<AgentItem>>("/api/v1/agents?page=1&page_size=100");
      const items = res.items || [];
      setApplyAgents(isAdmin ? items : items.filter((a) => !a.is_default));
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载 Agent 列表失败");
      setApplyAgents([]);
    } finally {
      setLoadingApplyAgents(false);
    }
  };

  const handleConfirmApplyModel = async () => {
    if (!applyModalModel) return;
    if (applyScope === "selected" && selectedApplyAgentUids.length === 0) {
      message.warning("请至少选择一个目标 Agent");
      return;
    }
    setApplyingModel(true);
    try {
      const res = await applyModelToAgents(applyModalModel.model_uid, {
        scope: applyScope,
        agent_uids: applyScope === "selected" ? selectedApplyAgentUids : [],
      });
      if (res.updated_count > 0) {
        message.success(
          `已将「${res.model_name}」应用到 ${res.updated_count} 个 Agent${res.skipped_count > 0 ? `（另有 ${res.skipped_count} 个已在使用该模型）` : ""}`,
        );
      } else if (res.skipped_count > 0) {
        message.info(`符合条件的 ${res.skipped_count} 个 Agent 已在使用「${res.model_name}」`);
      } else {
        message.info("没有符合条件的可更新 Agent");
      }
      setApplyModalModel(null);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "批量应用模型失败");
    } finally {
      setApplyingModel(false);
    }
  };

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">模型管理</h1>
            <p className="yp-page-subtitle">先配置大模型供应商密钥（服务端加密保存），再自动发现并添加可用模型。</p>
          </div>
          <Space>
            <Button icon={<Plus size={14} />} onClick={openCreateProviderModal}>
              新增供应商
            </Button>
            <Tooltip title={manageableProviders.length === 0 ? "请先新增自己的模型供应商" : undefined}>
              <Button
                type="primary"
                icon={<Plus size={14} />}
                disabled={manageableProviders.length === 0}
                onClick={() => openAddModelModal()}
              >
                新增模型
              </Button>
            </Tooltip>
          </Space>
        </div>

        <div className="yp-panel">
          <Tabs
            defaultActiveKey="providers"
            items={[
              {
                key: "providers",
                label: `模型供应商 (${providersTotal})`,
                children: (
                  <>
                    <div style={{ marginBottom: 12 }}>
                      <Input.Search
                        allowClear
                        placeholder="搜索供应商名称、编码或 Base URL"
                        style={{ maxWidth: 320 }}
                        value={providerSearch}
                        onChange={(e) => {
                          const v = e.target.value;
                          setProviderSearch(v);
                          if (!v.trim() && appliedProviderQuery) {
                            setAppliedProviderQuery("");
                            setProvidersPage(1);
                          }
                        }}
                        onSearch={(v) => {
                          setAppliedProviderQuery(v.trim());
                          setProvidersPage(1);
                        }}
                      />
                    </div>
                    <Table<ModelProviderItem>
                    rowKey="provider_uid"
                    loading={loading}
                    dataSource={providers}
                    pagination={
                      providersTotal > providersPageSize
                        ? {
                            current: providersPage,
                            pageSize: providersPageSize,
                            total: providersTotal,
                            showSizeChanger: true,
                            showTotal: (t) => `共 ${t} 个`,
                            onChange: (p, ps) => {
                              setProvidersPage(ps !== providersPageSize ? 1 : p);
                              setProvidersPageSize(ps);
                            },
                          }
                        : false
                    }
                    columns={[
                      {
                        title: "供应商",
                        dataIndex: "name",
                        render: (_v, r) => (
                          <div>
                            <Space size={6} wrap>
                              <span style={{ fontWeight: 500 }}>{r.name}</span>
                              {r.is_default ? <Tag color="blue" style={{ marginInlineEnd: 0 }}>默认</Tag> : null}
                              {r.is_shared ? <Tag color="cyan" style={{ marginInlineEnd: 0 }}>团队共享</Tag> : null}
                            </Space>
                            <div className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                              {r.code} · {r.provider_type}
                            </div>
                          </div>
                        ),
                      },
                      {
                        title: "Base URL",
                        dataIndex: "base_url",
                        render: (v: string | null) => <span className="yp-mono">{v || "默认官方端点"}</span>,
                      },
                      {
                        title: "API Key",
                        key: "key",
                        render: (_v, r) => (
                          <span className="yp-mono">
                            {r.has_api_key
                              ? r.api_key_masked || (r.can_manage === false ? "管理员共享凭据" : "已配置")
                              : "未配置"}
                          </span>
                        ),
                      },
                      {
                        title: "状态",
                        dataIndex: "is_enabled",
                        width: 90,
                        render: (v: boolean) => <StatusBadge value={v ? "active" : "disabled"} />,
                      },
                      {
                        title: "操作",
                        key: "actions",
                        width: 312,
                        render: (_v, r) =>
                          r.can_manage === false ? (
                            <Tag style={{ marginInlineEnd: 0 }}>团队共享 · 只读</Tag>
                          ) : (
                            <div className="yp-table-actions">
                              <Button
                                type="text"
                                size="small"
                                className="yp-action-primary"
                                icon={<Wifi size={13} />}
                                onClick={() => handleTestProvider(r.provider_uid)}
                              >
                                测试连通性
                              </Button>
                              <Button
                                type="text"
                                size="small"
                                className="yp-action-secondary"
                                icon={<Search size={13} />}
                                onClick={() => openAddModelModal(r.provider_uid)}
                              >
                                发现模型
                              </Button>
                              <Button
                                type="text"
                                size="small"
                                className="yp-action-secondary"
                                icon={<Pencil size={13} />}
                                onClick={() => openEditProviderModal(r)}
                              >
                                编辑
                              </Button>
                              {r.code !== "local_demo" ? (
                                <>
                                  <span className="yp-table-action-divider" aria-hidden="true" />
                                  <Popconfirm
                                    title={`确定删除供应商「${r.name}」吗？`}
                                    description="若该供应商下仍有模型配置，请先在「模型目录」删除下属模型。"
                                    onConfirm={() => void handleDeleteProvider(r.provider_uid)}
                                  >
                                    <Button type="text" size="small" danger icon={<Trash2 size={13} />}>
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
                  </>
                ),
              },
              {
                key: "models",
                label: `模型目录 (${modelsTotal})`,
                children: (
                  <>
                    <div style={{ marginBottom: 12 }}>
                      <Input.Search
                        allowClear
                        placeholder="搜索模型名称或模型编码"
                        style={{ maxWidth: 320 }}
                        value={modelSearch}
                        onChange={(e) => {
                          const v = e.target.value;
                          setModelSearch(v);
                          if (!v.trim() && appliedModelQuery) {
                            setAppliedModelQuery("");
                            setModelsPage(1);
                          }
                        }}
                        onSearch={(v) => {
                          setAppliedModelQuery(v.trim());
                          setModelsPage(1);
                        }}
                      />
                    </div>
                    <Table<ModelConfigItem>
                    rowKey="model_uid"
                    loading={loading}
                    dataSource={models}
                    pagination={
                      modelsTotal > modelsPageSize
                        ? {
                            current: modelsPage,
                            pageSize: modelsPageSize,
                            total: modelsTotal,
                            showSizeChanger: true,
                            showTotal: (t) => `共 ${t} 个`,
                            onChange: (p, ps) => {
                              setModelsPage(ps !== modelsPageSize ? 1 : p);
                              setModelsPageSize(ps);
                            },
                          }
                        : false
                    }
                    columns={[
                      {
                        title: "模型名称",
                        dataIndex: "display_name",
                        render: (_v, r) => (
                          <div>
                            <Space size={6} wrap>
                              <span style={{ fontWeight: 500 }}>{r.display_name}</span>
                              {r.is_default ? <Tag color="blue" style={{ marginInlineEnd: 0 }}>默认</Tag> : null}
                              {r.is_shared ? <Tag color="cyan" style={{ marginInlineEnd: 0 }}>团队共享</Tag> : null}
                            </Space>
                            <div className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                              {r.model_code}
                            </div>
                          </div>
                        ),
                      },
                      {
                        title: "所属供应商",
                        dataIndex: "provider_uid",
                        render: (uid: string) => {
                          const p = providerMap.get(uid);
                          return <span>{p ? p.name : uid}</span>;
                        },
                      },
                      {
                        title: "能力",
                        key: "caps",
                        render: (_v, r) => (
                          <Space size={4} wrap>
                            {isEmbeddingModel(r) ? <Tag color="purple">Embedding</Tag> : null}
                            {r.supports_reasoning ? <Tag color="blue">思考流</Tag> : null}
                            {r.supports_tools ? <Tag>Tool Calling</Tag> : null}
                            {r.supports_vision ? <Tag>Vision</Tag> : null}
                          </Space>
                        ),
                      },
                      {
                        title: "状态",
                        dataIndex: "is_enabled",
                        width: 90,
                        render: (v: boolean) => <StatusBadge value={v ? "active" : "disabled"} />,
                      },
                      {
                        title: "操作",
                        key: "actions",
                        width: 228,
                        render: (_v, r) => {
                          const canBatchApply = r.is_enabled && !isEmbeddingModel(r);
                          if (r.can_manage === false) {
                            return canBatchApply ? (
                              <Space size={6} wrap>
                                <Tag style={{ marginInlineEnd: 0 }}>团队共享 · 只读</Tag>
                                <Button
                                  type="text"
                                  size="small"
                                  className="yp-action-primary"
                                  icon={<Wand2 size={13} />}
                                  onClick={() => void openApplyModal(r)}
                                >
                                  批量应用
                                </Button>
                              </Space>
                            ) : (
                              <Tag style={{ marginInlineEnd: 0 }}>团队共享 · 只读</Tag>
                            );
                          }
                          return (
                            <div className="yp-table-actions">
                              {canBatchApply ? (
                                <>
                                  <Button
                                    type="text"
                                    size="small"
                                    className="yp-action-primary"
                                    icon={<Wand2 size={13} />}
                                    onClick={() => void openApplyModal(r)}
                                  >
                                    批量应用
                                  </Button>
                                  <span className="yp-table-action-divider" aria-hidden="true" />
                                </>
                              ) : null}
                              <Button
                                type="text"
                                size="small"
                                className="yp-action-primary"
                                icon={<Pencil size={13} />}
                                onClick={() => openEditModelModal(r)}
                              >
                                编辑
                              </Button>
                              <span className="yp-table-action-divider" aria-hidden="true" />
                              <Popconfirm
                                title={`确定删除模型「${r.display_name}」吗？`}
                                onConfirm={() => handleDeleteModel(r.model_uid)}
                              >
                                <Button type="text" size="small" danger icon={<Trash2 size={13} />}>
                                  删除
                                </Button>
                              </Popconfirm>
                            </div>
                          );
                        },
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
          title={editingProvider ? "编辑模型供应商" : "新增模型供应商"}
          open={providerModal}
          confirmLoading={savingProvider}
          onOk={handleSaveProvider}
          onCancel={() => {
            setProviderModal(false);
            setEditingProvider(null);
          }}
        >
          <Form
            form={providerForm}
            layout="vertical"
            initialValues={{
              provider_type: "openai_compatible",
              timeout_seconds: 120,
              max_retries: 2,
              is_enabled: true,
              is_default: false,
            }}
          >
            <Form.Item label="名称" name="name" rules={[{ required: true, message: "请输入供应商名称" }]}>
              <Input placeholder="例如：OpenAI / DeepSeek" />
            </Form.Item>
            <Form.Item label="唯一编码" name="code" rules={[{ required: !editingProvider, message: "请输入唯一编码" }]}>
              <Input placeholder="例如：deepseek_main" disabled={Boolean(editingProvider)} />
            </Form.Item>
            <Form.Item label="协议类型" name="provider_type" rules={[{ required: true, message: "请选择协议类型" }]}>
              <Select
                options={[
                  { value: "openai", label: "OpenAI" },
                  { value: "anthropic", label: "Anthropic" },
                  { value: "google_gemini", label: "Google Gemini" },
                  { value: "deepseek", label: "DeepSeek" },
                  { value: "openai_compatible", label: "OpenAI 兼容接口" },
                ]}
              />
            </Form.Item>
            <Form.Item
              label="Base URL（可选）"
              name="base_url"
              extra="OpenAI 兼容接口（GPUStack / vLLM / OneAPI / Ollama 等）通常需以 /v1 结尾。"
            >
              <Input placeholder="https://api.deepseek.com/v1 或 http://192.168.x.x/v1" />
            </Form.Item>
            <Form.Item
              label="API Key / Bearer Token（服务端加密落库，不回显）"
              name="api_key"
              extra={
                editingProvider?.has_api_key
                  ? `当前已配置：${editingProvider.api_key_masked || "已加密保存"}；留空保留原密钥，输入新值覆盖。仅填纯 Token，无需填 Authorization: Bearer。`
                  : "请求上游时会自动附带 Authorization: Bearer <Token>，直接填写纯密钥（如 gpustack_xxx / sk-xxx）即可；若直接粘贴整行 Authorization: Bearer xxx 也会自动去除前缀；无鉴权本地服务可留空。"
              }
            >
              <Input.Password
                placeholder={
                  editingProvider?.has_api_key
                    ? "留空保持原 API Key 不变"
                    : "直接填纯密钥/Token（如 sk-... 或 gpustack_...），无需填 Bearer"
                }
                onPaste={(ev) => {
                  const text = ev.clipboardData?.getData("text");
                  if (!text) return;
                  const parsed = parseProviderPasteOrKey(text);
                  if (parsed.strippedPrefix) {
                    ev.preventDefault();
                    const patch: Record<string, string> = { api_key: parsed.apiKey };
                    const curBase = String(providerForm.getFieldValue("base_url") || "").trim();
                    if (parsed.baseUrl && !curBase) {
                      patch.base_url = parsed.baseUrl;
                      message.info("已自动拆分 Base URL 与纯 Token（已移除 Bearer 前缀）");
                    } else {
                      message.info("已自动去除 Authorization / Bearer 前缀，仅保留纯密钥");
                    }
                    providerForm.setFieldsValue(patch);
                  }
                }}
                onBlur={(ev) => {
                  const parsed = parseProviderPasteOrKey(ev.target.value);
                  if (parsed.apiKey !== ev.target.value) {
                    providerForm.setFieldsValue({ api_key: parsed.apiKey });
                  }
                }}
              />
            </Form.Item>
            <Space size={16} style={{ width: "100%" }} wrap>
              <Form.Item label="请求超时（秒）" name="timeout_seconds">
                <InputNumber min={5} max={600} style={{ width: 140 }} />
              </Form.Item>
              <Form.Item label="重试次数" name="max_retries">
                <InputNumber min={0} max={5} style={{ width: 120 }} />
              </Form.Item>
              <Form.Item label="启用" name="is_enabled" valuePropName="checked">
                <Switch />
              </Form.Item>
              <Form.Item label="默认供应商" name="is_default" valuePropName="checked">
                <Switch />
              </Form.Item>
              {isAdmin ? (
                <Form.Item
                  label="团队共享"
                  name="is_shared"
                  valuePropName="checked"
                  tooltip={
                    editingProvider?.code === "local_demo"
                      ? "系统预置演示供应商始终对全员只读共享"
                      : "开启后全体团队成员可在对话和 Agent 中只读使用该供应商下的模型（API Key 对成员不可见）"
                  }
                >
                  <Switch disabled={editingProvider?.code === "local_demo"} />
                </Form.Item>
              ) : null}
            </Space>
            <Form.Item label="备注（可选）" name="remark">
              <Input placeholder="例如：公司内网 vLLM / 主力生产渠道" maxLength={512} />
            </Form.Item>
          </Form>
        </Modal>

        <Modal
          title={editingModel ? "编辑模型" : "新增模型"}
          open={modelModal}
          confirmLoading={savingModel}
          onOk={handleSaveModel}
          onCancel={() => {
            setModelModal(false);
            setEditingModel(null);
          }}
        >
          <Form
            form={modelForm}
            layout="vertical"
            initialValues={{
              provider_uid: providers[0]?.provider_uid,
              supports_reasoning: true,
              supports_tools: true,
              supports_vision: false,
              max_output_tokens: 8192,
              sort_order: 0,
              is_enabled: true,
              is_default: false,
            }}
          >
            <Form.Item label="所属供应商" required>
              <div style={{ display: "flex", gap: 8 }}>
                <Form.Item name="provider_uid" noStyle rules={[{ required: true, message: "请选择所属供应商" }]}>
                  <Select
                    style={{ flex: 1 }}
                    disabled={Boolean(editingModel)}
                    options={(editingModel ? allProviders : manageableProviders).map((p) => ({
                      value: p.provider_uid,
                      label: p.name,
                    }))}
                    onChange={(val: string) => {
                      setSelectedDiscoveredCode(undefined);
                      void handleDiscoverModels(val);
                    }}
                  />
                </Form.Item>
                {!editingModel ? (
                  <Button
                    icon={<RefreshCw size={13} />}
                    loading={discovering}
                    onClick={() => {
                      const currentUid = modelForm.getFieldValue("provider_uid") as string | undefined;
                      if (currentUid) {
                        void handleDiscoverModels(currentUid);
                      }
                    }}
                  >
                    发现模型
                  </Button>
                ) : null}
              </div>
            </Form.Item>

            {!editingModel ? (
              <Form.Item
                label="从供应商发现的模型（可选，选中后自动填充）"
                extra={
                  discoveryNote ? (
                    <span style={{ color: discoveryNote.ok ? "var(--yp-color-text-muted)" : "var(--yp-color-warning, #d97706)" }}>
                      {discoveryNote.text}
                    </span>
                  ) : (
                    <span>点击「发现模型」可拉取上游可用模型，也可直接在下方手动输入。</span>
                  )
                }
              >
                <Select
                  showSearch
                  allowClear
                  loading={discovering}
                  value={selectedDiscoveredCode}
                  placeholder={discovering ? "正在从供应商拉取可用模型..." : "搜索并选择已发现的模型"}
                  notFoundContent={discovering ? "加载中..." : "暂无发现的模型，可在下方手动填写"}
                  optionFilterProp="searchText"
                  onChange={handleSelectDiscoveredModel}
                  options={discoveredModels.map((m) => ({
                    value: m.model_code,
                    disabled: m.already_added,
                    searchText: `${m.model_code} ${m.display_name}`.toLowerCase(),
                    label: (
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                        <span className="yp-mono" style={{ fontSize: 12 }}>
                          {m.model_code}
                          {m.display_name && m.display_name !== m.model_code ? ` · ${m.display_name}` : ""}
                        </span>
                        <Space size={4}>
                          {m.is_embedding ? (
                            <Tag color="purple" style={{ marginInlineEnd: 0 }}>
                              Embedding
                            </Tag>
                          ) : null}
                          {m.already_added ? <Tag style={{ marginInlineEnd: 0 }}>已添加</Tag> : null}
                        </Space>
                      </div>
                    ),
                  }))}
                />
              </Form.Item>
            ) : null}

            <Form.Item label="模型编码（Model Code）" name="model_code" rules={[{ required: !editingModel, message: "请输入或选择模型编码" }]}>
              <Input placeholder="例如：deepseek-reasoner / gpt-4o / claude-sonnet-4" disabled={Boolean(editingModel)} />
            </Form.Item>
            <Form.Item label="展示名称" name="display_name" rules={[{ required: true, message: "请输入展示名称" }]}>
              <Input placeholder="例如：DeepSeek R1 / EmbeddingGemma" />
            </Form.Item>
            <Form.Item label="模型用途" name="model_purpose">
              <Segmented
                options={[
                  { value: "chat", label: "对话 / 推理模型" },
                  { value: "embedding", label: "向量模型（Embedding）" },
                ]}
              />
            </Form.Item>
            {watchedModelPurpose !== "embedding" ? (
              <Space size={24} wrap>
                <Form.Item label="支持思考流" name="supports_reasoning" valuePropName="checked">
                  <Switch />
                </Form.Item>
                <Form.Item label="支持工具调用" name="supports_tools" valuePropName="checked">
                  <Switch />
                </Form.Item>
                <Form.Item label="支持视觉理解" name="supports_vision" valuePropName="checked">
                  <Switch />
                </Form.Item>
              </Space>
            ) : null}
            <Space size={16} style={{ width: "100%" }} wrap>
              <Form.Item label="最大输出 Token" name="max_output_tokens">
                <InputNumber min={256} max={200000} step={1024} style={{ width: 150 }} />
              </Form.Item>
              <Form.Item label="排序权重" name="sort_order">
                <InputNumber min={0} max={9999} style={{ width: 110 }} />
              </Form.Item>
              <Form.Item label="启用" name="is_enabled" valuePropName="checked">
                <Switch />
              </Form.Item>
              <Form.Item label="默认模型" name="is_default" valuePropName="checked">
                <Switch />
              </Form.Item>
            </Space>
          </Form>
        </Modal>

        <Modal
          title={applyModalModel ? `批量将「${applyModalModel.display_name}」应用到 Agent` : "批量应用模型"}
          open={Boolean(applyModalModel)}
          confirmLoading={applyingModel}
          okText="确认应用"
          onOk={() => void handleConfirmApplyModel()}
          onCancel={() => {
            if (!applyingModel) setApplyModalModel(null);
          }}
        >
          <Space direction="vertical" size={14} style={{ width: "100%" }}>
            <div style={{ color: "var(--yp-color-text-muted)", fontSize: 13 }}>
              {isAdmin
                ? "将该对话模型一键设为所选范围 Agent（含主协调与各类协同子 Agent）的默认主模型。"
                : "将该对话模型一键设为您名下自建私有 Agent 的默认主模型（系统默认主 Agent 仅管理员可调整）。"}
            </div>
            <Radio.Group
              value={applyScope}
              onChange={(e) => setApplyScope(e.target.value as "all" | "demo_only" | "selected")}
              style={{ display: "flex", flexDirection: "column", gap: 10 }}
            >
              <Radio value="all">
                <span>全部可管理 Agent</span>
                <span style={{ color: "var(--yp-color-text-muted)", fontSize: 12, marginLeft: 6 }}>
                  （覆盖全部可管理的主 Agent 与子 Agent）
                </span>
              </Radio>
              <Radio value="demo_only">
                <span>仅替换仍使用演示模型的 Agent</span>
                <span style={{ color: "var(--yp-color-text-muted)", fontSize: 12, marginLeft: 6 }}>
                  （保留已单独指定其他真实模型的 Agent）
                </span>
              </Radio>
              <Radio value="selected">
                <span>手动勾选指定 Agent</span>
              </Radio>
            </Radio.Group>
            {applyScope === "selected" ? (
              <Select
                mode="multiple"
                allowClear
                showSearch
                loading={loadingApplyAgents}
                style={{ width: "100%" }}
                placeholder="请选择要更新默认模型的 Agent"
                optionFilterProp="searchText"
                value={selectedApplyAgentUids}
                onChange={(vals) => setSelectedApplyAgentUids(vals)}
                options={applyAgents.map((a) => ({
                  value: a.agent_uid,
                  searchText: `${a.name} ${a.code} ${a.agent_uid}`.toLowerCase(),
                  label: (
                    <Space size={6}>
                      <span>{a.name}</span>
                      {a.is_default ? (
                        <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                          主 Agent
                        </Tag>
                      ) : null}
                      {a.model_uid === "mdl_demo_multi_agent" ? (
                        <Tag style={{ marginInlineEnd: 0 }}>当前：演示模型</Tag>
                      ) : null}
                    </Space>
                  ),
                }))}
              />
            ) : null}
          </Space>
        </Modal>
      </div>
    </div>
  );
}
