import {
  Alert,
  App as AntdApp,
  Button,
  Checkbox,
  Form,
  Input,
  InputNumber,
  Select,
  Space,
  Spin,
  Switch,
  Tabs,
  Tag,
} from "antd";
import { ArrowLeft, Copy, Save, Search } from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type Dispatch, type SetStateAction } from "react";
import { useNavigate, useParams } from "react-router-dom";

import {
  ApiError,
  cloneAgent,
  isEmbeddingModel,
  request,
  type AgentItem,
  type ModelConfigItem,
  type PaginatedResult,
} from "../api";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

interface SimpleResource {
  uid: string;
  name: string;
  code: string;
  description?: string | null;
}

const VISIBILITY_META: Record<string, { label: string; color: string }> = {
  private: { label: "私有", color: "default" },
  workspace: { label: "工作区共享", color: "cyan" },
  public: { label: "全局公开", color: "green" },
};

function mergeResources(prev: SimpleResource[], incoming: SimpleResource[]): SimpleResource[] {
  const byUid = new Map<string, SimpleResource>();
  for (const item of prev) {
    byUid.set(item.uid, item);
  }
  for (const item of incoming) {
    const existing = byUid.get(item.uid);
    if (!existing || existing.name === existing.uid) {
      byUid.set(item.uid, item);
    }
  }
  return Array.from(byUid.values());
}

function ensureBoundResourcesPresent(list: SimpleResource[], boundUids: string[]): SimpleResource[] {
  if (!boundUids.length) return list;
  const existing = new Set(list.map((x) => x.uid));
  const extras: SimpleResource[] = [];
  for (const uid of boundUids) {
    if (!existing.has(uid)) {
      extras.push({ uid, name: uid, code: uid, description: "已绑定（超出首屏分页，搜索名称可补全详情）" });
    }
  }
  return extras.length ? [...extras, ...list] : list;
}

export default function AgentEditorPage() {
  const { agentUid = "" } = useParams();
  const navigate = useNavigate();
  const { message } = AntdApp.useApp();
  const [form] = Form.useForm();

  const [agent, setAgent] = useState<AgentItem | null>(null);
  const [availableSubagents, setAvailableSubagents] = useState<AgentItem[]>([]);
  const [models, setModels] = useState<ModelConfigItem[]>([]);
  const [tools, setTools] = useState<SimpleResource[]>([]);
  const [mcps, setMcps] = useState<SimpleResource[]>([]);
  const [skills, setSkills] = useState<SimpleResource[]>([]);
  const [kbs, setKbs] = useState<SimpleResource[]>([]);

  const [selectedTools, setSelectedTools] = useState<string[]>([]);
  const [selectedMcps, setSelectedMcps] = useState<string[]>([]);
  const [selectedSkills, setSelectedSkills] = useState<string[]>([]);
  const [skillLoadModes, setSkillLoadModes] = useState<Record<string, "on_demand" | "always_inject">>({});
  const [selectedKbs, setSelectedKbs] = useState<string[]>([]);

  const [toolSearch, setToolSearch] = useState("");
  const [mcpSearch, setMcpSearch] = useState("");
  const [skillSearch, setSkillSearch] = useState("");
  const [kbSearch, setKbSearch] = useState("");
  const debouncedToolSearch = useDebouncedValue(toolSearch, 250);
  const debouncedMcpSearch = useDebouncedValue(mcpSearch, 250);
  const debouncedSkillSearch = useDebouncedValue(skillSearch, 250);
  const debouncedKbSearch = useDebouncedValue(kbSearch, 250);
  const [searchingTools, setSearchingTools] = useState(false);
  const [searchingMcps, setSearchingMcps] = useState(false);
  const [searchingSkills, setSearchingSkills] = useState(false);
  const [searchingKbs, setSearchingKbs] = useState(false);

  const [saving, setSaving] = useState(false);
  const [cloning, setCloning] = useState(false);
  const readOnly = Boolean(agent && agent.can_manage === false);

  const loadAll = useCallback(async () => {
    try {
      const [detail, agList, mdlList, tolList, mcpList, sklList, kbList] = await Promise.all([
        request<AgentItem>(`/api/v1/agents/${agentUid}`),
        request<PaginatedResult<AgentItem>>("/api/v1/agents?page=1&page_size=100").then((r) => r.items),
        request<PaginatedResult<ModelConfigItem>>("/api/v1/llm/models?page=1&page_size=100").then((r) => r.items),
        request<PaginatedResult<{ tool_uid: string; name: string; code: string; description: string }>>(
          "/api/v1/tools?page=1&page_size=100",
        ).then((r) => r.items),
        request<PaginatedResult<{ mcp_uid: string; name: string; code: string; description: string | null }>>(
          "/api/v1/mcp-servers?page=1&page_size=100",
        ).then((r) => r.items),
        request<PaginatedResult<{ skill_uid: string; name: string; code: string; description: string }>>(
          "/api/v1/skills?page=1&page_size=100",
        ).then((r) => r.items),
        request<PaginatedResult<{ kb_uid: string; name: string; code: string; description: string }>>(
          "/api/v1/knowledge-bases?page=1&page_size=100",
        ).then((r) => r.items),
      ]);
      const boundToolUids = (detail.bindings?.tools || []).filter((b) => b.is_enabled).map((b) => b.tool_uid);
      const boundMcpUids = (detail.bindings?.mcp_servers || []).filter((b) => b.is_enabled).map((b) => b.mcp_uid);
      const enabledSkillBindings = (detail.bindings?.skills || []).filter((b) => b.is_enabled);
      const boundSkillUids = enabledSkillBindings.map((b) => b.skill_uid);
      const boundKbUids = (detail.bindings?.knowledge_bases || []).filter((b) => b.is_enabled).map((b) => b.kb_uid);

      setAgent(detail);
      setAvailableSubagents(agList.filter((a) => !a.is_default && a.is_enabled && a.agent_uid !== agentUid));
      setModels(mdlList);
      setTools(
        ensureBoundResourcesPresent(
          tolList.map((t) => ({ uid: t.tool_uid, name: t.name, code: t.code, description: t.description })),
          boundToolUids,
        ),
      );
      setMcps(
        ensureBoundResourcesPresent(
          mcpList.map((m) => ({ uid: m.mcp_uid, name: m.name, code: m.code, description: m.description })),
          boundMcpUids,
        ),
      );
      setSkills(
        ensureBoundResourcesPresent(
          sklList.map((s) => ({ uid: s.skill_uid, name: s.name, code: s.code, description: s.description })),
          boundSkillUids,
        ),
      );
      setKbs(
        ensureBoundResourcesPresent(
          kbList.map((k) => ({ uid: k.kb_uid, name: k.name, code: k.code, description: k.description })),
          boundKbUids,
        ),
      );

      setSelectedTools(boundToolUids);
      setSelectedMcps(boundMcpUids);
      setSelectedSkills(boundSkillUids);
      const modeMap: Record<string, "on_demand" | "always_inject"> = {};
      for (const b of enabledSkillBindings) {
        modeMap[b.skill_uid] = b.load_mode === "always_inject" ? "always_inject" : "on_demand";
      }
      setSkillLoadModes(modeMap);
      setSelectedKbs(boundKbUids);

      const rawOverrides = (detail.model_params_override_json || {}) as Record<string, unknown>;
      form.setFieldsValue({
        ...detail,
        runtime_settings: {
          ...detail.runtime_settings_json,
          enable_web_search: detail.runtime_settings_json?.enable_web_search !== false,
          enable_code_interpreter: detail.runtime_settings_json?.enable_code_interpreter !== false,
        },
        model_params_override: {
          temperature: typeof rawOverrides.temperature === "number" ? rawOverrides.temperature : null,
          top_p: typeof rawOverrides.top_p === "number" ? rawOverrides.top_p : null,
          max_tokens: typeof rawOverrides.max_tokens === "number" ? rawOverrides.max_tokens : null,
        },
      });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载 Agent 配置失败");
    }
  }, [agentUid, form, message]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  useEffect(() => {
    const q = debouncedToolSearch.trim();
    if (!q) return;
    let cancelled = false;
    setSearchingTools(true);
    void request<PaginatedResult<{ tool_uid: string; name: string; code: string; description: string }>>(
      `/api/v1/tools?page=1&page_size=100&q=${encodeURIComponent(q)}`,
    )
      .then((res) => {
        if (cancelled) return;
        setTools((prev) =>
          mergeResources(
            prev,
            res.items.map((t) => ({ uid: t.tool_uid, name: t.name, code: t.code, description: t.description })),
          ),
        );
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) setSearchingTools(false);
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedToolSearch]);

  useEffect(() => {
    const q = debouncedMcpSearch.trim();
    if (!q) return;
    let cancelled = false;
    setSearchingMcps(true);
    void request<PaginatedResult<{ mcp_uid: string; name: string; code: string; description: string | null }>>(
      `/api/v1/mcp-servers?page=1&page_size=100&q=${encodeURIComponent(q)}`,
    )
      .then((res) => {
        if (cancelled) return;
        setMcps((prev) =>
          mergeResources(
            prev,
            res.items.map((m) => ({ uid: m.mcp_uid, name: m.name, code: m.code, description: m.description })),
          ),
        );
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) setSearchingMcps(false);
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedMcpSearch]);

  useEffect(() => {
    const q = debouncedSkillSearch.trim();
    if (!q) return;
    let cancelled = false;
    setSearchingSkills(true);
    void request<PaginatedResult<{ skill_uid: string; name: string; code: string; description: string }>>(
      `/api/v1/skills?page=1&page_size=100&q=${encodeURIComponent(q)}`,
    )
      .then((res) => {
        if (cancelled) return;
        setSkills((prev) =>
          mergeResources(
            prev,
            res.items.map((s) => ({ uid: s.skill_uid, name: s.name, code: s.code, description: s.description })),
          ),
        );
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) setSearchingSkills(false);
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedSkillSearch]);

  useEffect(() => {
    const q = debouncedKbSearch.trim();
    if (!q) return;
    let cancelled = false;
    setSearchingKbs(true);
    void request<PaginatedResult<{ kb_uid: string; name: string; code: string; description: string }>>(
      `/api/v1/knowledge-bases?page=1&page_size=100&q=${encodeURIComponent(q)}`,
    )
      .then((res) => {
        if (cancelled) return;
        setKbs((prev) =>
          mergeResources(
            prev,
            res.items.map((k) => ({ uid: k.kb_uid, name: k.name, code: k.code, description: k.description })),
          ),
        );
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) setSearchingKbs(false);
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedKbSearch]);

  const handleClone = async () => {
    if (!agent || cloning) return;
    setCloning(true);
    try {
      const cloned = await cloneAgent(agent.agent_uid);
      message.success(`已克隆为你的私有 Agent「${cloned.name}」`);
      navigate(`/agents/${cloned.agent_uid}`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "克隆 Agent 失败");
    } finally {
      setCloning(false);
    }
  };

  const handleSave = async () => {
    if (!agent || readOnly) {
      return;
    }
    const validated = await form.validateFields();
    const allValues = {
      ...form.getFieldsValue(true),
      ...validated,
    };
    const mergedRuntimeSettings = {
      ...(agent.runtime_settings_json || {}),
      ...(allValues.runtime_settings || {}),
    };
    const nextModelParams: Record<string, unknown> = { ...(agent.model_params_override_json || {}) };
    const formParams = (allValues.model_params_override || {}) as {
      temperature?: number | null;
      top_p?: number | null;
      max_tokens?: number | null;
    };
    for (const key of ["temperature", "top_p", "max_tokens"] as const) {
      const val = formParams[key];
      if (typeof val === "number" && Number.isFinite(val)) {
        nextModelParams[key] = val;
      } else {
        delete nextModelParams[key];
      }
    }
    const prevToolsByUid = new Map((agent.bindings?.tools || []).map((b) => [b.tool_uid, b]));
    const prevMcpsByUid = new Map((agent.bindings?.mcp_servers || []).map((b) => [b.mcp_uid, b]));
    const prevSkillsByUid = new Map((agent.bindings?.skills || []).map((b) => [b.skill_uid, b]));
    const prevKbsByUid = new Map((agent.bindings?.knowledge_bases || []).map((b) => [b.kb_uid, b]));

    setSaving(true);
    try {
      const updated = await request<AgentItem>(`/api/v1/agents/${agentUid}`, {
        method: "PUT",
        body: JSON.stringify({
          config_version: agent.config_version,
          name: allValues.name,
          avatar_url: allValues.avatar_url !== undefined ? allValues.avatar_url : (agent.avatar_url ?? null),
          description: allValues.description,
          tags_json: allValues.tags_json || [],
          is_enabled: agent.is_default ? true : allValues.is_enabled,
          visibility: agent.is_default ? agent.visibility : (allValues.visibility ?? agent.visibility),
          model_uid: allValues.model_uid,
          fallback_model_uid:
            allValues.fallback_model_uid !== undefined
              ? allValues.fallback_model_uid || null
              : (agent.fallback_model_uid ?? null),
          model_params_override_json: nextModelParams,
          system_prompt: allValues.system_prompt,
          prompt_variables_schema_json: agent.prompt_variables_schema_json ?? {},
          prompt_merge_strategy: allValues.prompt_merge_strategy ?? agent.prompt_merge_strategy,
          runtime_settings: mergedRuntimeSettings,
        }),
      });
      await Promise.all([
        request(`/api/v1/agents/${agentUid}/tools`, {
          method: "PUT",
          body: JSON.stringify(
            selectedTools.map((uid, idx) => {
              const prev = prevToolsByUid.get(uid);
              return {
                tool_uid: uid,
                is_enabled: true,
                requires_approval_override: prev?.requires_approval_override ?? null,
                parameter_overrides_json: prev?.parameter_overrides_json ?? {},
                sort_order: idx,
              };
            }),
          ),
        }),
        request(`/api/v1/agents/${agentUid}/mcp-servers`, {
          method: "PUT",
          body: JSON.stringify(
            selectedMcps.map((uid, idx) => {
              const prev = prevMcpsByUid.get(uid);
              return {
                mcp_uid: uid,
                is_enabled: true,
                allowed_tool_names_json: prev?.allowed_tool_names_json ?? null,
                blocked_tool_names_json: prev?.blocked_tool_names_json ?? [],
                approval_tool_names_json: prev?.approval_tool_names_json ?? [],
                sort_order: idx,
              };
            }),
          ),
        }),
        request(`/api/v1/agents/${agentUid}/skills`, {
          method: "PUT",
          body: JSON.stringify(
            selectedSkills.map((uid, idx) => {
              const prev = prevSkillsByUid.get(uid);
              return {
                skill_uid: uid,
                load_mode: skillLoadModes[uid] || prev?.load_mode || "on_demand",
                is_enabled: true,
                sort_order: idx,
              };
            }),
          ),
        }),
        request(`/api/v1/agents/${agentUid}/knowledge-bases`, {
          method: "PUT",
          body: JSON.stringify(
            selectedKbs.map((uid, idx) => {
              const prev = prevKbsByUid.get(uid);
              return {
                kb_uid: uid,
                retrieval_mode_override: prev?.retrieval_mode_override ?? null,
                top_k: prev?.top_k ?? 5,
                score_threshold: prev?.score_threshold ?? 50,
                is_enabled: true,
                sort_order: idx,
              };
            }),
          ),
        }),
      ]);
      setAgent(updated);
      message.success("已保存 Agent 配置");
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const toggleItem = (uid: string, checked: boolean, setter: Dispatch<SetStateAction<string[]>>) => {
    setter((prev) => (checked ? (prev.includes(uid) ? prev : [...prev, uid]) : prev.filter((id) => id !== uid)));
  };

  const filteredTools = useMemo(() => {
    const q = toolSearch.trim().toLowerCase();
    if (!q) return tools;
    return tools.filter((t) => `${t.name} ${t.code} ${t.description || ""}`.toLowerCase().includes(q));
  }, [toolSearch, tools]);

  const filteredMcps = useMemo(() => {
    const q = mcpSearch.trim().toLowerCase();
    if (!q) return mcps;
    return mcps.filter((m) => `${m.name} ${m.code} ${m.description || ""}`.toLowerCase().includes(q));
  }, [mcpSearch, mcps]);

  const filteredSkills = useMemo(() => {
    const q = skillSearch.trim().toLowerCase();
    if (!q) return skills;
    return skills.filter((s) => `${s.name} ${s.code} ${s.description || ""}`.toLowerCase().includes(q));
  }, [skillSearch, skills]);

  const filteredKbs = useMemo(() => {
    const q = kbSearch.trim().toLowerCase();
    if (!q) return kbs;
    return kbs.filter((k) => `${k.name} ${k.code} ${k.description || ""}`.toLowerCase().includes(q));
  }, [kbSearch, kbs]);

  const selectedPrimaryModelUid = Form.useWatch("model_uid", form) as string | undefined;

  const modelOptions = models
    .filter((m) => !isEmbeddingModel(m))
    .map((m) => ({
      value: m.model_uid,
      label: m.is_enabled ? `${m.display_name} (${m.model_code})` : `${m.display_name}（已停用）`,
    }));
  if (agent?.model_uid && !modelOptions.some((o) => o.value === agent.model_uid)) {
    modelOptions.unshift({ value: agent.model_uid, label: `${agent.model_uid}（历史模型已移除）` });
  }

  const fallbackModelOptions = modelOptions.filter((o) => o.value !== selectedPrimaryModelUid);
  if (
    agent?.fallback_model_uid &&
    agent.fallback_model_uid !== selectedPrimaryModelUid &&
    !fallbackModelOptions.some((o) => o.value === agent.fallback_model_uid)
  ) {
    fallbackModelOptions.unshift({
      value: agent.fallback_model_uid,
      label: `${agent.fallback_model_uid}（历史模型已移除）`,
    });
  }

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container" style={{ maxWidth: 960 }}>
        <div className="yp-page-header">
          <div>
            <Space size={8} style={{ marginBottom: 6 }}>
              <Button type="text" size="small" icon={<ArrowLeft size={14} />} onClick={() => navigate("/agents")}>
                返回列表
              </Button>
              {agent?.is_default ? <Tag color="blue">默认主 Agent（全局唯一）</Tag> : null}
              {agent && !agent.is_default && VISIBILITY_META[agent.visibility] ? (
                <Tag color={VISIBILITY_META[agent.visibility].color}>{VISIBILITY_META[agent.visibility].label}</Tag>
              ) : null}
              {readOnly ? <Tag>只读视图</Tag> : null}
              {agent ? <Tag className="yp-mono">v{agent.config_version}</Tag> : null}
            </Space>
            <h1 className="yp-page-title">{agent?.name || "加载中..."}</h1>
            <p className="yp-page-subtitle yp-mono">{agent?.code}</p>
          </div>
          <Space>
            {agent ? (
              <Button
                type={readOnly ? "primary" : "default"}
                icon={<Copy size={14} />}
                loading={cloning}
                onClick={() => void handleClone()}
              >
                {readOnly ? "一键克隆为我的 Agent" : "克隆副本"}
              </Button>
            ) : null}
            {!readOnly ? (
              <Button type="primary" icon={<Save size={14} />} loading={saving} onClick={handleSave}>
                保存
              </Button>
            ) : null}
          </Space>
        </div>

        {readOnly ? (
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 16 }}
            message="当前为共享只读 Agent，你可查看完整配置与资源绑定"
            description="如需修改系统指令、模型参数或绑定自定义工具/知识库，请点击右上角「一键克隆为我的 Agent」生成专属私有副本后自由定制。"
          />
        ) : null}

        {agent?.is_default ? (
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 16 }}
            message="动态子 Agent 匹配模式已自动生效（无需手动绑定）"
            description={
              <div>
                默认主 Agent 会在每次对话中依据用户发送的 message，结合全平台已启用业务 Agent 的名称、职责简介、标签与绑定能力进行两阶段动态匹配与按需委派。当前可自动调度的已启用子 Agent 共{" "}
                <strong>{availableSubagents.length}</strong> 个：
                {availableSubagents.length > 0 ? (
                  <Space size={4} wrap style={{ marginLeft: 6 }}>
                    {availableSubagents.map((s) => (
                      <Tag key={s.agent_uid}>{s.name}</Tag>
                    ))}
                  </Space>
                ) : (
                  <span> 暂无（可在 Agent 管理页新建业务 Agent）</span>
                )}
              </div>
            }
          />
        ) : null}

        <div className="yp-panel">
          <Form form={form} layout="vertical" disabled={readOnly}>
            <Tabs
              items={[
                {
                  key: "basic",
                  label: "基本信息与指令",
                  forceRender: true,
                  children: (
                    <>
                      <Form.Item label="名称" name="name" rules={[{ required: true }]}>
                        <Input />
                      </Form.Item>
                      <Form.Item
                        label="职责简介"
                        name="description"
                        extra={
                          agent?.is_default
                            ? "描述默认主 Agent 的协同定位。"
                            : "默认主 Agent 将依据此简介与能力标签在对话中自动匹配调用。"
                        }
                      >
                        <Input.TextArea rows={2} />
                      </Form.Item>
                      <Form.Item label="能力标签" name="tags_json">
                        <Select mode="tags" tokenSeparators={[",", "，", " "]} placeholder="输入匹配关键词标签后回车" />
                      </Form.Item>
                      {!agent?.is_default ? (
                        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 16 }}>
                          <Form.Item
                            label="可见范围"
                            name="visibility"
                            extra="设为私有仅本人可见与调用；共享后全员可用但仅创建者/管理员可编辑。"
                          >
                            <Select
                              options={[
                                { value: "private", label: "私有（仅自己可见）" },
                                { value: "workspace", label: "工作区共享" },
                                { value: "public", label: "全局公开" },
                              ]}
                            />
                          </Form.Item>
                          <Form.Item
                            label="启用状态（停用后不会被默认主 Agent 动态匹配调用）"
                            name="is_enabled"
                            valuePropName="checked"
                          >
                            <Switch />
                          </Form.Item>
                        </div>
                      ) : null}
                      <Form.Item label="主模型" name="model_uid" rules={[{ required: true }]}>
                        <Select
                          options={modelOptions}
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
                        extra="主模型出现超时、429 限流、5xx 服务异常或凭据不可用时，系统将自动无缝切换至该备用模型完成本轮回复。"
                      >
                        <Select
                          allowClear
                          placeholder="不启用自动降级（可选配备用模型作为高可用兜底）"
                          options={fallbackModelOptions}
                        />
                      </Form.Item>
                      <Form.Item
                        label="指令合并策略"
                        name="prompt_merge_strategy"
                        extra="决定自定义系统指令与 Y-Point 内置协作/工具/产物护栏指令的拼接顺序。"
                      >
                        <Select
                          options={[
                            { value: "append_harness", label: "保留平台协作底座并追加用户指令（推荐）" },
                            { value: "prepend_harness", label: "前置用户系统指令，后置平台协作底座" },
                          ]}
                        />
                      </Form.Item>
                      <Form.Item label="系统指令（System Prompt）" name="system_prompt">
                        <Input.TextArea rows={6} />
                      </Form.Item>
                    </>
                  ),
                },
                {
                  key: "tools",
                  label: `Tools 与 MCP (${selectedTools.length + selectedMcps.length})`,
                  forceRender: true,
                  children: (
                    <Space direction="vertical" size={20} style={{ width: "100%" }}>
                      <div>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 8, flexWrap: "wrap" }}>
                          <div style={{ fontWeight: 500 }}>平台工具（已选 {selectedTools.length}）</div>
                          <Input
                            size="small"
                            allowClear
                            disabled={false}
                            style={{ width: 260 }}
                            prefix={<Search size={12} style={{ color: "var(--yp-color-text-muted)" }} />}
                            suffix={searchingTools ? <Spin size="small" /> : null}
                            placeholder="搜索工具名称 / 编码"
                            value={toolSearch}
                            onChange={(e) => setToolSearch(e.target.value)}
                          />
                        </div>
                        {filteredTools.length === 0 ? (
                          <div style={{ color: "var(--yp-color-text-muted)", fontSize: 13 }}>
                            {toolSearch.trim() ? "未找到匹配的工具" : "暂无可用工具"}
                          </div>
                        ) : (
                          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                            {filteredTools.map((t) => (
                              <Checkbox
                                key={t.uid}
                                checked={selectedTools.includes(t.uid)}
                                disabled={readOnly}
                                onChange={(e) => toggleItem(t.uid, e.target.checked, setSelectedTools)}
                              >
                                {t.name} <span className="yp-mono">({t.code})</span>
                              </Checkbox>
                            ))}
                          </div>
                        )}
                      </div>
                      <div>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 8, flexWrap: "wrap" }}>
                          <div style={{ fontWeight: 500 }}>MCP Servers（已选 {selectedMcps.length}）</div>
                          <Input
                            size="small"
                            allowClear
                            disabled={false}
                            style={{ width: 260 }}
                            prefix={<Search size={12} style={{ color: "var(--yp-color-text-muted)" }} />}
                            suffix={searchingMcps ? <Spin size="small" /> : null}
                            placeholder="搜索 MCP 名称 / 编码"
                            value={mcpSearch}
                            onChange={(e) => setMcpSearch(e.target.value)}
                          />
                        </div>
                        {filteredMcps.length === 0 ? (
                          <div style={{ color: "var(--yp-color-text-muted)", fontSize: 13 }}>
                            {mcpSearch.trim() ? "未找到匹配的 MCP Server" : "暂无已注册 MCP Server，可在「工具与资源」页面添加。"}
                          </div>
                        ) : (
                          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                            {filteredMcps.map((m) => (
                              <Checkbox
                                key={m.uid}
                                checked={selectedMcps.includes(m.uid)}
                                disabled={readOnly}
                                onChange={(e) => toggleItem(m.uid, e.target.checked, setSelectedMcps)}
                              >
                                {m.name} <span className="yp-mono">({m.code})</span>
                              </Checkbox>
                            ))}
                          </div>
                        )}
                      </div>
                    </Space>
                  ),
                },
                {
                  key: "resources",
                  label: `Skills 与知识库 (${selectedSkills.length + selectedKbs.length})`,
                  forceRender: true,
                  children: (
                    <Space direction="vertical" size={20} style={{ width: "100%" }}>
                      <div>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 8, flexWrap: "wrap" }}>
                          <div style={{ fontWeight: 500 }}>技能（Skills，已选 {selectedSkills.length}）</div>
                          <Input
                            size="small"
                            allowClear
                            disabled={false}
                            style={{ width: 260 }}
                            prefix={<Search size={12} style={{ color: "var(--yp-color-text-muted)" }} />}
                            suffix={searchingSkills ? <Spin size="small" /> : null}
                            placeholder="搜索技能名称 / 编码"
                            value={skillSearch}
                            onChange={(e) => setSkillSearch(e.target.value)}
                          />
                        </div>
                        {filteredSkills.length === 0 ? (
                          <div style={{ color: "var(--yp-color-text-muted)", fontSize: 13 }}>
                            {skillSearch.trim() ? "未找到匹配的技能" : "暂无可用技能"}
                          </div>
                        ) : (
                          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                            {filteredSkills.map((s) => {
                              const checked = selectedSkills.includes(s.uid);
                              return (
                                <div
                                  key={s.uid}
                                  style={{
                                    display: "flex",
                                    alignItems: "center",
                                    justifyContent: "space-between",
                                    gap: 12,
                                    flexWrap: "wrap",
                                  }}
                                >
                                  <Checkbox
                                    checked={checked}
                                    disabled={readOnly}
                                    onChange={(e) => {
                                      const nextChecked = e.target.checked;
                                      toggleItem(s.uid, nextChecked, setSelectedSkills);
                                      if (nextChecked && !skillLoadModes[s.uid]) {
                                        setSkillLoadModes((prev) => ({ ...prev, [s.uid]: "on_demand" }));
                                      }
                                    }}
                                  >
                                    {s.name} <span className="yp-mono">({s.code})</span>
                                  </Checkbox>
                                  {checked ? (
                                    <Select
                                      size="small"
                                      disabled={readOnly}
                                      style={{ width: 176 }}
                                      value={skillLoadModes[s.uid] || "on_demand"}
                                      onChange={(val) =>
                                        setSkillLoadModes((prev) => ({
                                          ...prev,
                                          [s.uid]: val as "on_demand" | "always_inject",
                                        }))
                                      }
                                      options={[
                                        { value: "on_demand", label: "按需加载（省 Token）" },
                                        { value: "always_inject", label: "常驻注入（每轮必带）" },
                                      ]}
                                    />
                                  ) : null}
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                      <div>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 8, flexWrap: "wrap" }}>
                          <div style={{ fontWeight: 500 }}>知识库（Knowledge Bases，已选 {selectedKbs.length}）</div>
                          <Input
                            size="small"
                            allowClear
                            disabled={false}
                            style={{ width: 260 }}
                            prefix={<Search size={12} style={{ color: "var(--yp-color-text-muted)" }} />}
                            suffix={searchingKbs ? <Spin size="small" /> : null}
                            placeholder="搜索知识库名称 / 编码"
                            value={kbSearch}
                            onChange={(e) => setKbSearch(e.target.value)}
                          />
                        </div>
                        {filteredKbs.length === 0 ? (
                          <div style={{ color: "var(--yp-color-text-muted)", fontSize: 13 }}>
                            {kbSearch.trim() ? "未找到匹配的知识库" : "暂无可用知识库"}
                          </div>
                        ) : (
                          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                            {filteredKbs.map((k) => (
                              <Checkbox
                                key={k.uid}
                                checked={selectedKbs.includes(k.uid)}
                                disabled={readOnly}
                                onChange={(e) => toggleItem(k.uid, e.target.checked, setSelectedKbs)}
                              >
                                {k.name} <span className="yp-mono">({k.code})</span>
                              </Checkbox>
                            ))}
                          </div>
                        )}
                      </div>
                    </Space>
                  ),
                },
                {
                  key: "runtime",
                  label: "运行设置",
                  forceRender: true,
                  children: (
                    <Space direction="vertical" size={20} style={{ width: "100%" }}>
                      <div>
                        <div style={{ fontWeight: 600, fontSize: 13.5, marginBottom: 12 }}>思考模式与模型推理参数覆盖</div>
                        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: "4px 16px" }}>
                          <Form.Item label="默认思考模式" name={["runtime_settings", "thinking_mode"]}>
                            <Select
                              options={[
                                { value: "enabled", label: "强制开启" },
                                { value: "auto", label: "按模型能力自动开启" },
                                { value: "disabled", label: "关闭" },
                              ]}
                            />
                          </Form.Item>
                          <Form.Item label="思考深度档位（Reasoning Effort）" name={["runtime_settings", "reasoning_effort"]}>
                            <Select
                              options={[
                                { value: "low", label: "轻量快速（low）" },
                                { value: "medium", label: "均衡标准（medium）" },
                                { value: "high", label: "深度推理（high）" },
                              ]}
                            />
                          </Form.Item>
                          <Form.Item label="审批策略" name={["runtime_settings", "approval_policy"]}>
                            <Select
                              options={[
                                { value: "on_risky_tools", label: "高风险工具需人工审批（推荐）" },
                                { value: "always", label: "全部外部工具需审批" },
                                { value: "never", label: "自动放行" },
                              ]}
                            />
                          </Form.Item>
                          <Form.Item
                            label="温度（temperature，留空跟随模型）"
                            name={["model_params_override", "temperature"]}
                          >
                            <InputNumber min={0} max={2} step={0.1} placeholder="跟随模型默认" style={{ width: "100%" }} />
                          </Form.Item>
                          <Form.Item
                            label="核采样（top_p，留空跟随模型）"
                            name={["model_params_override", "top_p"]}
                          >
                            <InputNumber min={0} max={1} step={0.05} placeholder="跟随模型默认" style={{ width: "100%" }} />
                          </Form.Item>
                          <Form.Item
                            label="最大输出 Token（留空跟随模型）"
                            name={["model_params_override", "max_tokens"]}
                          >
                            <InputNumber min={64} max={131072} step={256} placeholder="跟随模型默认" style={{ width: "100%" }} />
                          </Form.Item>
                        </div>
                      </div>

                      <div>
                        <div style={{ fontWeight: 600, fontSize: 13.5, marginBottom: 12 }}>执行步数、并发与超时护栏</div>
                        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: "4px 16px" }}>
                          <Form.Item label="最大推理步数（1-200）" name={["runtime_settings", "max_steps"]}>
                            <InputNumber min={1} max={200} style={{ width: "100%" }} />
                          </Form.Item>
                          <Form.Item label="最大子 Agent 递归深度（0-6）" name={["runtime_settings", "max_subagent_depth"]}>
                            <InputNumber min={0} max={6} style={{ width: "100%" }} />
                          </Form.Item>
                          <Form.Item label="最大并发子 Agent 数（1-20）" name={["runtime_settings", "max_concurrent_subagents"]}>
                            <InputNumber min={1} max={20} style={{ width: "100%" }} />
                          </Form.Item>
                          <Form.Item label="单次运行总超时（秒，10-3600）" name={["runtime_settings", "run_timeout_seconds"]}>
                            <InputNumber min={10} max={3600} style={{ width: "100%" }} />
                          </Form.Item>
                          <Form.Item label="单次工具调用超时（秒，1-600）" name={["runtime_settings", "tool_timeout_seconds"]}>
                            <InputNumber min={1} max={600} style={{ width: "100%" }} />
                          </Form.Item>
                        </div>
                      </div>

                      <div>
                        <div style={{ fontWeight: 600, fontSize: 13.5, marginBottom: 12 }}>上下文压缩、产物转存与内置能力</div>
                        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: "4px 16px" }}>
                          <Form.Item
                            label="自动摘要压缩触发比例（0.30-0.95）"
                            name={["runtime_settings", "context_compaction_trigger_ratio"]}
                          >
                            <InputNumber min={0.3} max={0.95} step={0.05} style={{ width: "100%" }} />
                          </Form.Item>
                          <Form.Item
                            label="压缩保留最近完整轮数（1-50）"
                            name={["runtime_settings", "keep_recent_turns"]}
                          >
                            <InputNumber min={1} max={50} style={{ width: "100%" }} />
                          </Form.Item>
                          <Form.Item
                            label="工具长输出转存产物阈值（字节）"
                            name={["runtime_settings", "artifact_offload_threshold_bytes"]}
                          >
                            <InputNumber min={1024} max={262144} step={1024} style={{ width: "100%" }} />
                          </Form.Item>
                        </div>
                        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: "4px 16px" }}>
                          <Form.Item label="启用任务拆解清单" name={["runtime_settings", "enable_planning"]} valuePropName="checked">
                            <Switch />
                          </Form.Item>
                          <Form.Item
                            label="允许动态匹配并委派子 Agent"
                            name={["runtime_settings", "enable_subagent_delegation"]}
                            valuePropName="checked"
                          >
                            <Switch />
                          </Form.Item>
                          <Form.Item
                            label="启用内置联网搜索与网页正文抓取"
                            name={["runtime_settings", "enable_web_search"]}
                            valuePropName="checked"
                          >
                            <Switch />
                          </Form.Item>
                          <Form.Item
                            label="启用内置 Python 代码解释器（数据分析与图表）"
                            name={["runtime_settings", "enable_code_interpreter"]}
                            valuePropName="checked"
                          >
                            <Switch />
                          </Form.Item>
                        </div>
                      </div>
                    </Space>
                  ),
                },
              ]}
            />
          </Form>
        </div>
      </div>
    </div>
  );
}
