import {
  App as AntdApp,
  Button,
  Checkbox,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Radio,
  Segmented,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
} from "antd";
import { ArrowRight, ChevronDown, ChevronRight, Pencil, Plus, RefreshCw, Search, Sparkles, Star, Trash2, Wand2, Wifi } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  applyModelToAgents,
  batchImportProviderModels,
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

interface ProviderPreset {
  key: string;
  label: string;
  name: string;
  provider_type: "openai" | "anthropic" | "google_gemini" | "deepseek" | "openai_compatible";
  base_url: string;
}

const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    key: "gpustack",
    label: "GPUStack / vLLM / 兼容网关",
    name: "GPUStack",
    provider_type: "openai_compatible",
    base_url: "",
  },
  {
    key: "deepseek",
    label: "DeepSeek",
    name: "DeepSeek",
    provider_type: "deepseek",
    base_url: "https://api.deepseek.com/v1",
  },
  {
    key: "openai",
    label: "OpenAI",
    name: "OpenAI",
    provider_type: "openai",
    base_url: "https://api.openai.com/v1",
  },
  {
    key: "anthropic",
    label: "Anthropic",
    name: "Anthropic",
    provider_type: "anthropic",
    base_url: "https://api.anthropic.com",
  },
  {
    key: "gemini",
    label: "Google Gemini",
    name: "Google Gemini",
    provider_type: "google_gemini",
    base_url: "https://generativelanguage.googleapis.com",
  },
  {
    key: "ollama",
    label: "Ollama 本地",
    name: "Ollama 本地",
    provider_type: "openai_compatible",
    base_url: "http://127.0.0.1:11434/v1",
  },
];

const PRESET_NAMES = new Set(PROVIDER_PRESETS.map((p) => p.name));

interface BatchCandidateItem {
  model_code: string;
  display_name: string;
  owned_by: string | null;
  is_embedding: boolean;
  supports_reasoning: boolean;
  supports_tools: boolean;
  supports_vision: boolean;
  already_added: boolean;
  is_manual?: boolean;
}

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

function inferProviderMetaFromPaste(
  baseUrl?: string,
  apiKey?: string,
): { suggestedName?: string; suggestedType?: ProviderPreset["provider_type"] } {
  const key = (apiKey || "").trim().toLowerCase();
  const url = (baseUrl || "").trim().toLowerCase();
  if (key.startsWith("gpustack_")) {
    return { suggestedName: "GPUStack", suggestedType: "openai_compatible" };
  }
  if (url.includes("deepseek.com")) {
    return { suggestedName: "DeepSeek", suggestedType: "deepseek" };
  }
  if (url.includes("api.openai.com")) {
    return { suggestedName: "OpenAI", suggestedType: "openai" };
  }
  if (url.includes("anthropic.com")) {
    return { suggestedName: "Anthropic", suggestedType: "anthropic" };
  }
  if (url.includes("generativelanguage.googleapis.com")) {
    return { suggestedName: "Google Gemini", suggestedType: "google_gemini" };
  }
  if (url.includes(":11434")) {
    return { suggestedName: "Ollama 本地", suggestedType: "openai_compatible" };
  }
  if (baseUrl) {
    try {
      const parsed = new URL(baseUrl);
      if (parsed.hostname) {
        return { suggestedName: `兼容网关 (${parsed.hostname})`, suggestedType: "openai_compatible" };
      }
    } catch {
      // Ignore malformed URLs while typing
    }
  }
  return {};
}

function inferClientModelCapabilities(modelCode: string): {
  is_embedding: boolean;
  supports_reasoning: boolean;
  supports_tools: boolean;
  supports_vision: boolean;
} {
  const mid = modelCode.toLowerCase();
  const isEmb = ["embedding", "embed", "bge-", "bge_", "gte-", "e5-", "m3e"].some((t) => mid.includes(t));
  if (isEmb) {
    return { is_embedding: true, supports_reasoning: false, supports_tools: false, supports_vision: false };
  }
  const supportsReasoning = [
    "reasoner",
    "deepseek-r1",
    "-r1",
    "o1",
    "o3",
    "o4",
    "thinking",
    "qwq",
    "claude-3-7",
    "claude-3.7",
    "claude-sonnet-4",
    "claude-opus-4",
    "claude-4",
    "gemini-2.5",
    "gemini-3",
  ].some((t) => mid.includes(t));
  const supportsVision = [
    "vision",
    "-vl",
    "4o",
    "4.1",
    "4.5",
    "gpt-5",
    "claude-3",
    "claude-4",
    "claude-sonnet-4",
    "claude-opus-4",
    "gemini-1.5",
    "gemini-2",
    "gemini-3",
  ].some((t) => mid.includes(t));
  const nonTool = ["rerank", "tts", "whisper", "dall-e", "imagen", "moderation", "audio"].some((t) => mid.includes(t));
  return {
    is_embedding: false,
    supports_reasoning: supportsReasoning,
    supports_tools: !nonTool,
    supports_vision: supportsVision,
  };
}

export default function ModelsPage() {
  const { message } = AntdApp.useApp();
  const [activeTab, setActiveTab] = useState<"providers" | "models">("providers");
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
  const [showProviderAdvanced, setShowProviderAdvanced] = useState(false);
  const [activePresetKey, setActivePresetKey] = useState<string>("gpustack");

  // Batch Discover & Import Modal states
  const [batchModalOpen, setBatchModalOpen] = useState(false);
  const [batchProviderUid, setBatchProviderUid] = useState<string | undefined>(undefined);
  const [batchExtraProvider, setBatchExtraProvider] = useState<ModelProviderItem | null>(null);
  const [batchDiscovering, setBatchDiscovering] = useState(false);
  const [batchCandidates, setBatchCandidates] = useState<BatchCandidateItem[]>([]);
  const [batchSelectedCodes, setBatchSelectedCodes] = useState<string[]>([]);
  const [batchPrimaryChatCode, setBatchPrimaryChatCode] = useState<string | undefined>(undefined);
  const [batchSearch, setBatchSearch] = useState("");
  const [batchFilter, setBatchFilter] = useState<"all" | "chat" | "embedding">("all");
  const [batchDiscoveryNote, setBatchDiscoveryNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [batchManualExpanded, setBatchManualExpanded] = useState(false);
  const [batchManualInput, setBatchManualInput] = useState("");
  const [batchSetDefault, setBatchSetDefault] = useState(true);
  const [batchApplyScope, setBatchApplyScope] = useState<"demo_only" | "all" | "none">("demo_only");
  const [batchImporting, setBatchImporting] = useState(false);

  // Single Model Modal states (for editing & manual fine-tuned single creation)
  const [modelModal, setModelModal] = useState(false);
  const [editingModel, setEditingModel] = useState<ModelConfigItem | null>(null);
  const [savingModel, setSavingModel] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  const [discoveredModels, setDiscoveredModels] = useState<DiscoveredModelItem[]>([]);
  const [discoveryNote, setDiscoveryNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [selectedDiscoveredCode, setSelectedDiscoveredCode] = useState<string | undefined>(undefined);

  // Apply-to-Agents Modal states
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

  const manageableProviders = useMemo(() => {
    const base = (allProviders.length ? allProviders : providers).filter((p) => p.can_manage !== false);
    if (batchExtraProvider && !base.some((p) => p.provider_uid === batchExtraProvider.provider_uid)) {
      return [batchExtraProvider, ...base];
    }
    return base;
  }, [allProviders, batchExtraProvider, providers]);

  const providerMap = useMemo(() => {
    const map = new Map<string, ModelProviderItem>();
    for (const p of allProviders.length ? allProviders : providers) {
      map.set(p.provider_uid, p);
    }
    if (batchExtraProvider && !map.has(batchExtraProvider.provider_uid)) {
      map.set(batchExtraProvider.provider_uid, batchExtraProvider);
    }
    return map;
  }, [allProviders, batchExtraProvider, providers]);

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

  // --- Batch Discover & Import Helpers ---

  const runBatchDiscover = useCallback(async (providerUid: string) => {
    if (!providerUid) {
      setBatchCandidates([]);
      setBatchSelectedCodes([]);
      setBatchPrimaryChatCode(undefined);
      setBatchDiscoveryNote(null);
      return;
    }
    setBatchDiscovering(true);
    setBatchDiscoveryNote(null);
    setBatchSelectedCodes([]);
    setBatchPrimaryChatCode(undefined);
    try {
      const res = await request<ProviderModelDiscoveryResult>(`/api/v1/llm/providers/${providerUid}/discover-models`);
      const items: BatchCandidateItem[] = (res.models || []).map((m) => ({
        model_code: m.model_code,
        display_name: m.display_name || m.model_code,
        owned_by: m.owned_by ?? null,
        is_embedding: Boolean(m.is_embedding),
        supports_reasoning: Boolean(m.supports_reasoning),
        supports_tools: Boolean(m.supports_tools),
        supports_vision: Boolean(m.supports_vision),
        already_added: Boolean(m.already_added),
      }));
      setBatchCandidates(items);
      const unadded = items.filter((m) => !m.already_added);
      const unaddedCount = unadded.length;
      const summaryText = res.ok
        ? `${res.message}${items.length > 0 ? `（其中 ${unaddedCount} 个未添加）` : ""}`
        : res.message;
      setBatchDiscoveryNote({ ok: res.ok, text: summaryText });
      // 上游模型不多（1~6 个未添加）时自动预勾，减少一次全选点击；大型聚合网关避免误全选
      if (res.ok && unaddedCount > 0 && unaddedCount <= 6) {
        const autoCodes = unadded.map((m) => m.model_code);
        setBatchSelectedCodes(autoCodes);
        const firstChat = unadded.find((m) => !m.is_embedding);
        setBatchPrimaryChatCode(firstChat?.model_code);
      }
      setBatchManualExpanded(!res.ok || unaddedCount === 0);
    } catch (err) {
      setBatchCandidates([]);
      setBatchDiscoveryNote({
        ok: false,
        text: err instanceof ApiError ? err.message : "发现模型失败，可在下方手动粘贴模型编码批量导入",
      });
      setBatchManualExpanded(true);
    } finally {
      setBatchDiscovering(false);
    }
  }, []);

  const openBatchImportModal = useCallback(
    (presetProviderUid?: string, createdProvider?: ModelProviderItem) => {
      const targetUid =
        presetProviderUid ||
        createdProvider?.provider_uid ||
        manageableProviders.find((p) => p.code !== "local_demo")?.provider_uid ||
        manageableProviders[0]?.provider_uid;
      if (!targetUid) {
        message.warning("请先新增模型供应商后再导入模型");
        return;
      }
      if (createdProvider) {
        setBatchExtraProvider(createdProvider);
      }
      setBatchProviderUid(targetUid);
      setBatchSearch("");
      setBatchFilter("all");
      setBatchManualInput("");
      setBatchManualExpanded(false);
      setBatchSetDefault(true);
      setBatchApplyScope("demo_only");
      setBatchModalOpen(true);
      void runBatchDiscover(targetUid);
    },
    [manageableProviders, message, runBatchDiscover],
  );

  const selectedCandidateMap = useMemo(() => {
    const set = new Set(batchSelectedCodes);
    return batchCandidates.filter((c) => set.has(c.model_code) && !c.already_added);
  }, [batchCandidates, batchSelectedCodes]);

  const effectivePrimaryChat = useMemo(() => {
    const chatSelected = selectedCandidateMap.filter((c) => !c.is_embedding);
    if (chatSelected.length === 0) return null;
    if (batchPrimaryChatCode) {
      const explicit = chatSelected.find((c) => c.model_code === batchPrimaryChatCode);
      if (explicit) return explicit;
    }
    return chatSelected[0];
  }, [batchPrimaryChatCode, selectedCandidateMap]);

  const filteredBatchCandidates = useMemo(() => {
    const q = batchSearch.trim().toLowerCase();
    return batchCandidates.filter((item) => {
      if (batchFilter === "chat" && item.is_embedding) return false;
      if (batchFilter === "embedding" && !item.is_embedding) return false;
      if (!q) return true;
      return (
        item.model_code.toLowerCase().includes(q) ||
        item.display_name.toLowerCase().includes(q) ||
        (item.owned_by || "").toLowerCase().includes(q)
      );
    });
  }, [batchCandidates, batchFilter, batchSearch]);

  const batchCounts = useMemo(() => {
    let chat = 0;
    let emb = 0;
    for (const c of batchCandidates) {
      if (c.is_embedding) emb += 1;
      else chat += 1;
    }
    return { all: batchCandidates.length, chat, emb };
  }, [batchCandidates]);

  const updateBatchCandidate = (modelCode: string, patch: Partial<BatchCandidateItem>) => {
    setBatchCandidates((prev) =>
      prev.map((item) => {
        if (item.model_code !== modelCode) return item;
        const next = { ...item, ...patch };
        if (patch.is_embedding === true) {
          next.supports_reasoning = false;
          next.supports_tools = false;
          next.supports_vision = false;
        } else if (patch.is_embedding === false) {
          const inferred = inferClientModelCapabilities(item.model_code);
          next.supports_reasoning = inferred.supports_reasoning;
          next.supports_tools = inferred.supports_tools;
          next.supports_vision = inferred.supports_vision;
        }
        return next;
      }),
    );
  };

  const handleAddManualBatchCodes = () => {
    const rawTokens = batchManualInput
      .split(/[\r\n,，;；]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (rawTokens.length === 0) {
      message.warning("请输入至少一个模型编码");
      return;
    }
    const existingSet = new Set(batchCandidates.map((c) => c.model_code));
    const addedItems: BatchCandidateItem[] = [];
    const addedCodes: string[] = [];
    const seen = new Set<string>();
    for (const code of rawTokens) {
      if (seen.has(code)) continue;
      seen.add(code);
      if (existingSet.has(code)) {
        const found = batchCandidates.find((c) => c.model_code === code);
        if (found && !found.already_added) {
          addedCodes.push(code);
        }
        continue;
      }
      const caps = inferClientModelCapabilities(code);
      addedItems.push({
        model_code: code,
        display_name: code,
        owned_by: "manual",
        ...caps,
        already_added: false,
        is_manual: true,
      });
      addedCodes.push(code);
    }
    if (addedItems.length > 0) {
      setBatchCandidates((prev) => [...addedItems, ...prev]);
    }
    if (addedCodes.length > 0) {
      setBatchSelectedCodes((prev) => Array.from(new Set([...prev, ...addedCodes])));
      setBatchManualInput("");
      message.success(`已加入 ${addedCodes.length} 个待导入模型并自动勾选`);
    } else {
      message.info("输入的模型编码均已在列表中或已添加");
    }
  };

  const handleConfirmBatchImport = async () => {
    if (!batchProviderUid) {
      message.warning("请先选择所属供应商");
      return;
    }
    if (selectedCandidateMap.length === 0) {
      message.warning("请至少勾选一个待导入模型");
      return;
    }
    setBatchImporting(true);
    try {
      const res = await batchImportProviderModels(batchProviderUid, {
        models: selectedCandidateMap.map((c) => ({
          model_code: c.model_code,
          display_name: c.display_name || c.model_code,
          is_embedding: c.is_embedding,
          supports_reasoning: c.is_embedding ? false : c.supports_reasoning,
          supports_tools: c.is_embedding ? false : c.supports_tools,
          supports_vision: c.is_embedding ? false : c.supports_vision,
          max_output_tokens: 8192,
        })),
        set_default_chat_model: Boolean(batchSetDefault && effectivePrimaryChat),
        default_model_code: effectivePrimaryChat?.model_code,
        apply_to_agents_scope: effectivePrimaryChat ? batchApplyScope : "none",
      });
      const parts: string[] = [];
      if (res.created_count > 0) {
        parts.push(`成功导入 ${res.created_count} 个模型`);
      }
      if (res.skipped_count > 0) {
        parts.push(`跳过已存在 ${res.skipped_count} 个`);
      }
      if (res.default_model_name) {
        parts.push(`已设「${res.default_model_name}」为默认模型`);
      }
      if (res.applied_agents_count > 0) {
        parts.push(`并同步更新了 ${res.applied_agents_count} 个 Agent`);
      }
      message.success(parts.length ? parts.join("，") : "导入完成");
      setBatchModalOpen(false);
      setBatchExtraProvider(null);
      setActiveTab("models");
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "批量导入模型失败");
    } finally {
      setBatchImporting(false);
    }
  };

  // --- Single Model Modal Helpers ---

  const handleDiscoverModels = useCallback(async (providerUid: string) => {
    if (!providerUid) {
      setDiscoveredModels([]);
      setDiscoveryNote(null);
      return;
    }
    setDiscovering(true);
    setDiscoveryNote(null);
    try {
      const res = await request<ProviderModelDiscoveryResult>(`/api/v1/llm/providers/${providerUid}/discover-models`);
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
  }, []);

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

  // --- Provider Modal Helpers ---

  const applyProviderPreset = (preset: ProviderPreset) => {
    setActivePresetKey(preset.key);
    const curName = String(providerForm.getFieldValue("name") || "").trim();
    const patch: Record<string, unknown> = {
      provider_type: preset.provider_type,
      base_url: preset.base_url,
    };
    if (!curName || PRESET_NAMES.has(curName)) {
      patch.name = preset.name;
    }
    providerForm.setFieldsValue(patch);
  };

  const openCreateProviderModal = () => {
    setEditingProvider(null);
    setShowProviderAdvanced(false);
    setActivePresetKey("gpustack");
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
    setShowProviderAdvanced(true);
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

  const handleSmartPasteIntoProvider = (
    rawText: string,
    sourceField: "api_key" | "base_url",
    preventDefault: () => void,
  ) => {
    const parsed = parseProviderPasteOrKey(rawText);
    const curName = String(providerForm.getFieldValue("name") || "").trim();
    const curBase = String(providerForm.getFieldValue("base_url") || "").trim();
    const inferred = inferProviderMetaFromPaste(parsed.baseUrl || (sourceField === "base_url" ? rawText : curBase), parsed.apiKey);

    if (sourceField === "api_key" && parsed.strippedPrefix) {
      preventDefault();
      const patch: Record<string, unknown> = { api_key: parsed.apiKey };
      if (parsed.baseUrl && !curBase) {
        patch.base_url = parsed.baseUrl;
      }
      if (!curName && inferred.suggestedName) {
        patch.name = inferred.suggestedName;
      }
      if (inferred.suggestedType) {
        patch.provider_type = inferred.suggestedType;
      }
      providerForm.setFieldsValue(patch);
      message.info(
        parsed.baseUrl
          ? "已自动拆分 Base URL、纯 Token 与供应商名称（已移除 Bearer 前缀）"
          : "已自动去除 Authorization / Bearer 前缀，仅保留纯密钥",
      );
      return;
    }

    if (sourceField === "base_url" && parsed.baseUrl && parsed.apiKey && rawText.includes("\n")) {
      preventDefault();
      const patch: Record<string, unknown> = {
        base_url: parsed.baseUrl,
        api_key: parsed.apiKey,
      };
      if (!curName && inferred.suggestedName) {
        patch.name = inferred.suggestedName;
      }
      if (inferred.suggestedType) {
        patch.provider_type = inferred.suggestedType;
      }
      providerForm.setFieldsValue(patch);
      message.info("已自动拆分 Base URL 与纯 Token（已移除 Bearer 前缀）");
    }
  };

  const handleSaveProvider = async (andDiscover: boolean) => {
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

      let createdProvider: ModelProviderItem | null = null;
      if (editingProvider) {
        await request(`/api/v1/llm/providers/${editingProvider.provider_uid}`, {
          method: "PUT",
          body: JSON.stringify(basePayload),
        });
        message.success("已更新模型供应商");
      } else {
        const customCode = String(values.code || "").trim();
        createdProvider = await request<ModelProviderItem>("/api/v1/llm/providers", {
          method: "POST",
          body: JSON.stringify({
            ...basePayload,
            ...(customCode ? { code: customCode } : {}),
          }),
        });
        message.success(
          andDiscover
            ? `已添加供应商「${createdProvider.name}」，正在自动发现可用模型...`
            : `已添加模型供应商「${createdProvider.name}」`,
        );
      }

      setProviderModal(false);
      setEditingProvider(null);
      providerForm.resetFields();
      await loadData();

      if (andDiscover && createdProvider) {
        openBatchImportModal(createdProvider.provider_uid, createdProvider);
      }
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

  const unaddedFilteredCodes = useMemo(
    () => filteredBatchCandidates.filter((c) => !c.already_added).map((c) => c.model_code),
    [filteredBatchCandidates],
  );

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">模型管理</h1>
            <p className="yp-page-subtitle">
              新增供应商后直接自动发现并批量勾选导入模型，一步设为默认并启用到 Agent。
            </p>
          </div>
          <Space wrap>
            <Button type="primary" icon={<Plus size={14} />} onClick={openCreateProviderModal}>
              新增供应商
            </Button>
            <Tooltip title={manageableProviders.length === 0 ? "请先新增自己的模型供应商" : "从供应商拉取模型列表，多选一键批量导入"}>
              <Button
                icon={<Sparkles size={14} />}
                disabled={manageableProviders.length === 0}
                onClick={() => openBatchImportModal()}
              >
                发现并批量导入
              </Button>
            </Tooltip>
            <Tooltip title={manageableProviders.length === 0 ? "请先新增自己的模型供应商" : "手动精细配置单个模型参数"}>
              <Button
                icon={<Plus size={14} />}
                disabled={manageableProviders.length === 0}
                onClick={() => openAddModelModal()}
              >
                手动新增模型
              </Button>
            </Tooltip>
          </Space>
        </div>

        <div className="yp-panel">
          <Tabs
            activeKey={activeTab}
            onChange={(key) => setActiveTab(key as "providers" | "models")}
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
                          width: 332,
                          render: (_v, r) =>
                            r.can_manage === false ? (
                              <Tag style={{ marginInlineEnd: 0 }}>团队共享 · 只读</Tag>
                            ) : (
                              <div className="yp-table-actions">
                                <Button
                                  type="text"
                                  size="small"
                                  className="yp-action-primary"
                                  icon={<Sparkles size={13} />}
                                  onClick={() => openBatchImportModal(r.provider_uid)}
                                >
                                  发现并导入
                                </Button>
                                <Button
                                  type="text"
                                  size="small"
                                  className="yp-action-secondary"
                                  icon={<Wifi size={13} />}
                                  onClick={() => handleTestProvider(r.provider_uid)}
                                >
                                  测速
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

        {/* 新增 / 编辑模型供应商弹窗 */}
        <Modal
          title={editingProvider ? "编辑模型供应商" : "新增模型供应商"}
          open={providerModal}
          width={580}
          confirmLoading={savingProvider}
          onCancel={() => {
            if (!savingProvider) {
              setProviderModal(false);
              setEditingProvider(null);
            }
          }}
          footer={
            editingProvider ? (
              <Space>
                <Button
                  disabled={savingProvider}
                  onClick={() => {
                    setProviderModal(false);
                    setEditingProvider(null);
                  }}
                >
                  取消
                </Button>
                <Button type="primary" loading={savingProvider} onClick={() => void handleSaveProvider(false)}>
                  保存修改
                </Button>
              </Space>
            ) : (
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  唯一编码自动生成，保存后将直接拉取该渠道可用模型
                </span>
                <Space>
                  <Button
                    disabled={savingProvider}
                    onClick={() => {
                      setProviderModal(false);
                      setEditingProvider(null);
                    }}
                  >
                    取消
                  </Button>
                  <Button loading={savingProvider} onClick={() => void handleSaveProvider(false)}>
                    仅保存
                  </Button>
                  <Button
                    type="primary"
                    loading={savingProvider}
                    icon={<ArrowRight size={14} />}
                    iconPosition="end"
                    onClick={() => void handleSaveProvider(true)}
                  >
                    保存并发现模型
                  </Button>
                </Space>
              </div>
            )
          }
        >
          {!editingProvider ? (
            <div style={{ marginBottom: 14 }}>
              <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)", marginBottom: 6 }}>常用渠道快速预设：</div>
              <Space size={[6, 6]} wrap>
                {PROVIDER_PRESETS.map((preset) => (
                  <Tag
                    key={preset.key}
                    color={activePresetKey === preset.key ? "blue" : undefined}
                    style={{ cursor: "pointer", marginInlineEnd: 0, padding: "2px 8px" }}
                    onClick={() => applyProviderPreset(preset)}
                  >
                    {preset.label}
                  </Tag>
                ))}
              </Space>
            </div>
          ) : null}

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
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
              <Form.Item label="供应商名称" name="name" rules={[{ required: true, message: "请输入供应商名称" }]}>
                <Input placeholder="例如：GPUStack / DeepSeek / OpenAI" />
              </Form.Item>
              <Form.Item label="协议类型" name="provider_type" rules={[{ required: true, message: "请选择协议类型" }]}>
                <Select
                  options={[
                    { value: "openai_compatible", label: "OpenAI 兼容接口" },
                    { value: "deepseek", label: "DeepSeek" },
                    { value: "openai", label: "OpenAI" },
                    { value: "anthropic", label: "Anthropic" },
                    { value: "google_gemini", label: "Google Gemini" },
                  ]}
                />
              </Form.Item>
            </div>

            <Form.Item
              label="Base URL（可选）"
              name="base_url"
              extra="OpenAI 兼容接口（GPUStack / vLLM / OneAPI / Ollama 等）通常需以 /v1 结尾；也可将 URL 与 Authorization: Bearer 行一起直接粘贴到下方。"
            >
              <Input
                placeholder="https://api.deepseek.com/v1 或 http://192.168.x.x/v1"
                onPaste={(ev) => {
                  const text = ev.clipboardData?.getData("text");
                  if (text) {
                    handleSmartPasteIntoProvider(text, "base_url", () => ev.preventDefault());
                  }
                }}
              />
            </Form.Item>

            <Form.Item
              label="API Key / Bearer Token（服务端加密落库，不回显）"
              name="api_key"
              extra={
                editingProvider?.has_api_key
                  ? `当前已配置：${editingProvider.api_key_masked || "已加密保存"}；留空保留原密钥，输入新值覆盖。`
                  : "直接填纯密钥（如 gpustack_xxx / sk-xxx）；若直接粘贴「URL + Authorization: Bearer xxx」也会自动拆分并去前缀；无鉴权本地服务可留空。"
              }
            >
              <Input.Password
                placeholder={
                  editingProvider?.has_api_key
                    ? "留空保持原 API Key 不变"
                    : "直接粘贴纯密钥/Token，或连同 Base URL 与 Bearer 一并粘贴"
                }
                onPaste={(ev) => {
                  const text = ev.clipboardData?.getData("text");
                  if (text) {
                    handleSmartPasteIntoProvider(text, "api_key", () => ev.preventDefault());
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

            <Space size={20} style={{ width: "100%", marginBottom: 4 }} wrap>
              <Form.Item label="启用" name="is_enabled" valuePropName="checked" style={{ marginBottom: 8 }}>
                <Switch />
              </Form.Item>
              <Form.Item label="默认供应商" name="is_default" valuePropName="checked" style={{ marginBottom: 8 }}>
                <Switch />
              </Form.Item>
              {isAdmin ? (
                <Form.Item
                  label="团队共享"
                  name="is_shared"
                  valuePropName="checked"
                  style={{ marginBottom: 8 }}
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

            {!editingProvider ? (
              <div style={{ marginBottom: showProviderAdvanced ? 10 : 0 }}>
                <Button
                  type="link"
                  size="small"
                  style={{ paddingInline: 0, color: "var(--yp-color-text-muted)" }}
                  icon={showProviderAdvanced ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                  onClick={() => setShowProviderAdvanced((v) => !v)}
                >
                  高级选项（自定义唯一编码 / 超时重试 / 备注）
                </Button>
              </div>
            ) : null}

            {editingProvider || showProviderAdvanced ? (
              <div
                style={{
                  padding: editingProvider ? 0 : "10px 12px 2px",
                  borderRadius: 8,
                  background: editingProvider ? "transparent" : "var(--yp-color-surface-subtle, rgba(0,0,0,0.02))",
                  border: editingProvider ? "none" : "1px solid var(--yp-color-border)",
                }}
              >
                <Form.Item
                  label="唯一编码（可选）"
                  name="code"
                  extra={!editingProvider ? "留空将根据供应商名称或地址自动生成不冲突的英文编码。" : undefined}
                >
                  <Input placeholder="留空自动生成，例如：gpustack / deepseek" disabled={Boolean(editingProvider)} />
                </Form.Item>
                <Space size={16} style={{ width: "100%" }} wrap>
                  <Form.Item label="请求超时（秒）" name="timeout_seconds">
                    <InputNumber min={5} max={600} style={{ width: 140 }} />
                  </Form.Item>
                  <Form.Item label="重试次数" name="max_retries">
                    <InputNumber min={0} max={5} style={{ width: 120 }} />
                  </Form.Item>
                </Space>
                <Form.Item label="备注（可选）" name="remark">
                  <Input placeholder="例如：公司内网 GPUStack / 主力生产渠道" maxLength={512} />
                </Form.Item>
              </div>
            ) : null}
          </Form>
        </Modal>

        {/* 一站式：发现并批量导入模型弹窗 */}
        <Modal
          title="发现并批量导入模型"
          open={batchModalOpen}
          width={820}
          onCancel={() => {
            if (!batchImporting) {
              setBatchModalOpen(false);
              setBatchExtraProvider(null);
            }
          }}
          footer={
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                已选 <strong style={{ color: "var(--yp-color-text)" }}>{selectedCandidateMap.length}</strong> 个待导入模型
                {effectivePrimaryChat ? ` · 主力对话模型：${effectivePrimaryChat.display_name}` : ""}
              </span>
              <Space>
                <Button
                  disabled={batchImporting}
                  onClick={() => {
                    setBatchModalOpen(false);
                    setBatchExtraProvider(null);
                  }}
                >
                  取消
                </Button>
                <Button
                  type="primary"
                  icon={<Sparkles size={14} />}
                  loading={batchImporting}
                  disabled={selectedCandidateMap.length === 0}
                  onClick={() => void handleConfirmBatchImport()}
                >
                  一键导入已选（{selectedCandidateMap.length} 个）
                </Button>
              </Space>
            </div>
          }
        >
          <Space direction="vertical" size={12} style={{ width: "100%" }}>
            {/* 顶部供应商切换 + 重新发现 */}
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <Select
                style={{ minWidth: 260, flex: 1 }}
                value={batchProviderUid}
                placeholder="选择模型供应商"
                options={manageableProviders.map((p) => ({
                  value: p.provider_uid,
                  label: `${p.name}（${p.base_url || p.provider_type}）`,
                }))}
                onChange={(uid: string) => {
                  setBatchProviderUid(uid);
                  void runBatchDiscover(uid);
                }}
              />
              <Button
                icon={<RefreshCw size={13} />}
                loading={batchDiscovering}
                onClick={() => {
                  if (batchProviderUid) {
                    void runBatchDiscover(batchProviderUid);
                  }
                }}
              >
                重新发现
              </Button>
            </div>

            {batchDiscoveryNote ? (
              <div
                style={{
                  fontSize: 12,
                  padding: "6px 10px",
                  borderRadius: 6,
                  background: batchDiscoveryNote.ok ? "rgba(16, 185, 129, 0.08)" : "rgba(217, 119, 6, 0.09)",
                  color: batchDiscoveryNote.ok ? "var(--yp-color-text)" : "#b45309",
                }}
              >
                {batchDiscoveryNote.text}
              </div>
            ) : null}

            {/* 筛选、分类与快捷全选 */}
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <Space size={8} wrap>
                <Input
                  allowClear
                  prefix={<Search size={13} style={{ color: "var(--yp-color-text-muted)" }} />}
                  placeholder="筛选模型编码或名称"
                  style={{ width: 220 }}
                  value={batchSearch}
                  onChange={(e) => setBatchSearch(e.target.value)}
                />
                <Segmented
                  size="small"
                  value={batchFilter}
                  onChange={(v) => setBatchFilter(v as "all" | "chat" | "embedding")}
                  options={[
                    { value: "all", label: `全部 (${batchCounts.all})` },
                    { value: "chat", label: `对话/推理 (${batchCounts.chat})` },
                    { value: "embedding", label: `向量 (${batchCounts.emb})` },
                  ]}
                />
              </Space>
              <Space size={6}>
                <Button
                  size="small"
                  disabled={unaddedFilteredCodes.length === 0}
                  onClick={() =>
                    setBatchSelectedCodes((prev) => Array.from(new Set([...prev, ...unaddedFilteredCodes])))
                  }
                >
                  全选当前未添加 ({unaddedFilteredCodes.length})
                </Button>
                <Button
                  size="small"
                  disabled={batchSelectedCodes.length === 0}
                  onClick={() => {
                    setBatchSelectedCodes([]);
                    setBatchPrimaryChatCode(undefined);
                  }}
                >
                  清空已选
                </Button>
              </Space>
            </div>

            {/* 可多选 + 行内能力微调表格 */}
            <Table<BatchCandidateItem>
              size="small"
              rowKey="model_code"
              loading={batchDiscovering}
              dataSource={filteredBatchCandidates}
              pagination={false}
              scroll={{ y: 270 }}
              locale={{
                emptyText: batchDiscovering
                  ? "正在从供应商拉取可用模型..."
                  : "暂无发现模型，可在下方手动粘贴模型编码批量导入",
              }}
              rowSelection={{
                selectedRowKeys: batchSelectedCodes,
                onChange: (keys) => setBatchSelectedCodes(keys.map(String)),
                getCheckboxProps: (record) => ({
                  disabled: record.already_added,
                }),
              }}
              columns={[
                {
                  title: "模型编码 / 名称",
                  dataIndex: "model_code",
                  render: (_v, r) => (
                    <div style={{ minWidth: 180 }}>
                      <Space size={6} wrap>
                        <span className="yp-mono" style={{ fontSize: 12, fontWeight: 500 }}>
                          {r.model_code}
                        </span>
                        {r.already_added ? <Tag style={{ marginInlineEnd: 0 }}>已添加</Tag> : null}
                        {r.is_manual ? <Tag color="gold" style={{ marginInlineEnd: 0 }}>手动输入</Tag> : null}
                      </Space>
                      {r.display_name && r.display_name !== r.model_code ? (
                        <div style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>{r.display_name}</div>
                      ) : null}
                    </div>
                  ),
                },
                {
                  title: "用途与能力（点击标签可微调）",
                  key: "caps",
                  width: 310,
                  render: (_v, r) => (
                    <Space size={4} wrap>
                      <Tag
                        color={r.is_embedding ? "purple" : "default"}
                        style={{ cursor: r.already_added ? "not-allowed" : "pointer", marginInlineEnd: 0 }}
                        onClick={() => {
                          if (!r.already_added) {
                            updateBatchCandidate(r.model_code, { is_embedding: !r.is_embedding });
                          }
                        }}
                      >
                        {r.is_embedding ? "Embedding 向量" : "对话模型"}
                      </Tag>
                      {!r.is_embedding ? (
                        <>
                          <Tag
                            color={r.supports_reasoning ? "blue" : undefined}
                            style={{
                              cursor: r.already_added ? "not-allowed" : "pointer",
                              opacity: r.supports_reasoning ? 1 : 0.45,
                              marginInlineEnd: 0,
                            }}
                            onClick={() => {
                              if (!r.already_added) {
                                updateBatchCandidate(r.model_code, { supports_reasoning: !r.supports_reasoning });
                              }
                            }}
                          >
                            思考流
                          </Tag>
                          <Tag
                            color={r.supports_tools ? "cyan" : undefined}
                            style={{
                              cursor: r.already_added ? "not-allowed" : "pointer",
                              opacity: r.supports_tools ? 1 : 0.45,
                              marginInlineEnd: 0,
                            }}
                            onClick={() => {
                              if (!r.already_added) {
                                updateBatchCandidate(r.model_code, { supports_tools: !r.supports_tools });
                              }
                            }}
                          >
                            Tools
                          </Tag>
                          <Tag
                            color={r.supports_vision ? "geekblue" : undefined}
                            style={{
                              cursor: r.already_added ? "not-allowed" : "pointer",
                              opacity: r.supports_vision ? 1 : 0.45,
                              marginInlineEnd: 0,
                            }}
                            onClick={() => {
                              if (!r.already_added) {
                                updateBatchCandidate(r.model_code, { supports_vision: !r.supports_vision });
                              }
                            }}
                          >
                            Vision
                          </Tag>
                        </>
                      ) : null}
                    </Space>
                  ),
                },
                {
                  title: "主力默认",
                  key: "primary",
                  width: 92,
                  align: "center",
                  render: (_v, r) => {
                    const isSelected = batchSelectedCodes.includes(r.model_code) && !r.already_added;
                    if (!isSelected || r.is_embedding) {
                      return <span style={{ color: "var(--yp-color-text-muted)", fontSize: 12 }}>—</span>;
                    }
                    const isPrimary = effectivePrimaryChat?.model_code === r.model_code;
                    return (
                      <Button
                        type={isPrimary ? "link" : "text"}
                        size="small"
                        icon={<Star size={13} fill={isPrimary ? "currentColor" : "none"} />}
                        style={{ paddingInline: 4, fontSize: 12 }}
                        onClick={() => setBatchPrimaryChatCode(r.model_code)}
                      >
                        {isPrimary ? "主力" : "设为主力"}
                      </Button>
                    );
                  },
                },
              ]}
            />

            {/* 手动批量补充兜底区 */}
            <div>
              <Button
                type="link"
                size="small"
                style={{ paddingInline: 0, color: "var(--yp-color-text-muted)" }}
                icon={batchManualExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                onClick={() => setBatchManualExpanded((v) => !v)}
              >
                上游未列出？手动输入模型编码（支持换行或逗号一次填多个）
              </Button>
              {batchManualExpanded ? (
                <div style={{ display: "flex", gap: 8, marginTop: 6, alignItems: "flex-start" }}>
                  <Input.TextArea
                    rows={2}
                    style={{ flex: 1 }}
                    value={batchManualInput}
                    placeholder="例如：qwen3-32b, deepseek-r1, bge-m3（逗号或换行分隔）"
                    onChange={(e) => setBatchManualInput(e.target.value)}
                  />
                  <Button onClick={handleAddManualBatchCodes}>加入待选</Button>
                </div>
              ) : null}
            </div>

            {/* 底部导入后即刻生效配置区 */}
            <div
              style={{
                padding: "10px 12px",
                borderRadius: 8,
                border: "1px solid var(--yp-color-border)",
                background: "var(--yp-color-surface-subtle, rgba(0,0,0,0.02))",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: 12,
                flexWrap: "wrap",
              }}
            >
              <Checkbox
                checked={batchSetDefault}
                disabled={!effectivePrimaryChat}
                onChange={(e) => setBatchSetDefault(e.target.checked)}
              >
                <span>
                  将主力对话模型
                  {effectivePrimaryChat ? (
                    <Tag color="blue" style={{ marginInline: 6 }}>
                      {effectivePrimaryChat.display_name}
                    </Tag>
                  ) : (
                    " "
                  )}
                  设为默认模型
                </span>
              </Checkbox>
              <Space size={6} wrap>
                <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>导入后应用到 Agent：</span>
                <Select
                  size="small"
                  style={{ width: 220 }}
                  disabled={!effectivePrimaryChat}
                  value={batchApplyScope}
                  onChange={(val) => setBatchApplyScope(val as "demo_only" | "all" | "none")}
                  options={[
                    { value: "demo_only", label: "仅替换演示模型 Agent（推荐）" },
                    { value: "all", label: "覆盖全部可管理 Agent" },
                    { value: "none", label: "暂不自动修改 Agent" },
                  ]}
                />
              </Space>
            </div>
          </Space>
        </Modal>

        {/* 手动新增 / 编辑单个模型弹窗 */}
        <Modal
          title={editingModel ? "编辑模型" : "手动新增单个模型"}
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
                label="从供应商发现的模型（可选，选中后自动填充；多模型建议使用「发现并批量导入」）"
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

        {/* 批量应用单个模型到 Agent 弹窗 */}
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
