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
  Switch,
  Tabs,
  Tag,
} from "antd";
import { ArrowLeft, Save } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { ApiError, isEmbeddingModel, request, type AgentItem, type ModelConfigItem, type PaginatedResult } from "../api";

interface SimpleResource {
  uid: string;
  name: string;
  code: string;
  description?: string | null;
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
  const [selectedKbs, setSelectedKbs] = useState<string[]>([]);

  const [saving, setSaving] = useState(false);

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
      setAgent(detail);
      setAvailableSubagents(agList.filter((a) => !a.is_default && a.is_enabled && a.agent_uid !== agentUid));
      setModels(mdlList);
      setTools(tolList.map((t) => ({ uid: t.tool_uid, name: t.name, code: t.code, description: t.description })));
      setMcps(mcpList.map((m) => ({ uid: m.mcp_uid, name: m.name, code: m.code, description: m.description })));
      setSkills(sklList.map((s) => ({ uid: s.skill_uid, name: s.name, code: s.code, description: s.description })));
      setKbs(kbList.map((k) => ({ uid: k.kb_uid, name: k.name, code: k.code, description: k.description })));

      setSelectedTools((detail.bindings?.tools || []).filter((b) => b.is_enabled).map((b) => b.tool_uid));
      setSelectedMcps((detail.bindings?.mcp_servers || []).filter((b) => b.is_enabled).map((b) => b.mcp_uid));
      setSelectedSkills((detail.bindings?.skills || []).filter((b) => b.is_enabled).map((b) => b.skill_uid));
      setSelectedKbs((detail.bindings?.knowledge_bases || []).filter((b) => b.is_enabled).map((b) => b.kb_uid));

      form.setFieldsValue({
        ...detail,
        runtime_settings: detail.runtime_settings_json,
      });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载 Agent 配置失败");
    }
  }, [agentUid, form, message]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleSave = async () => {
    if (!agent) {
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
          visibility: allValues.visibility ?? agent.visibility,
          model_uid: allValues.model_uid,
          fallback_model_uid:
            allValues.fallback_model_uid !== undefined
              ? allValues.fallback_model_uid || null
              : (agent.fallback_model_uid ?? null),
          model_params_override_json: agent.model_params_override_json ?? {},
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
                load_mode: prev?.load_mode || "on_demand",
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
              {agent ? <Tag className="yp-mono">v{agent.config_version}</Tag> : null}
            </Space>
            <h1 className="yp-page-title">{agent?.name || "加载中..."}</h1>
            <p className="yp-page-subtitle yp-mono">{agent?.code}</p>
          </div>
          <Space>
            <Button type="primary" icon={<Save size={14} />} loading={saving} onClick={handleSave}>
              保存
            </Button>
          </Space>
        </div>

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
          <Form form={form} layout="vertical">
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
                        <Form.Item label="启用状态（停用后不会被默认主 Agent 动态匹配调用）" name="is_enabled" valuePropName="checked">
                          <Switch />
                        </Form.Item>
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
                        <div style={{ fontWeight: 500, marginBottom: 8 }}>平台工具</div>
                        <Checkbox.Group
                          value={selectedTools}
                          onChange={(vals) => setSelectedTools(vals as string[])}
                          style={{ display: "flex", flexDirection: "column", gap: 8 }}
                        >
                          {tools.map((t) => (
                            <Checkbox key={t.uid} value={t.uid}>
                              {t.name} <span className="yp-mono">({t.code})</span>
                            </Checkbox>
                          ))}
                        </Checkbox.Group>
                      </div>
                      <div>
                        <div style={{ fontWeight: 500, marginBottom: 8 }}>MCP Servers</div>
                        {mcps.length === 0 ? (
                          <div style={{ color: "var(--yp-color-text-muted)", fontSize: 13 }}>
                            暂无已注册 MCP Server，可在「工具与资源」页面添加。
                          </div>
                        ) : (
                          <Checkbox.Group
                            value={selectedMcps}
                            onChange={(vals) => setSelectedMcps(vals as string[])}
                            style={{ display: "flex", flexDirection: "column", gap: 8 }}
                          >
                            {mcps.map((m) => (
                              <Checkbox key={m.uid} value={m.uid}>
                                {m.name} <span className="yp-mono">({m.code})</span>
                              </Checkbox>
                            ))}
                          </Checkbox.Group>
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
                        <div style={{ fontWeight: 500, marginBottom: 8 }}>技能（Skills）</div>
                        <Checkbox.Group
                          value={selectedSkills}
                          onChange={(vals) => setSelectedSkills(vals as string[])}
                          style={{ display: "flex", flexDirection: "column", gap: 8 }}
                        >
                          {skills.map((s) => (
                            <Checkbox key={s.uid} value={s.uid}>
                              {s.name} <span className="yp-mono">({s.code})</span>
                            </Checkbox>
                          ))}
                        </Checkbox.Group>
                      </div>
                      <div>
                        <div style={{ fontWeight: 500, marginBottom: 8 }}>知识库（Knowledge Bases）</div>
                        <Checkbox.Group
                          value={selectedKbs}
                          onChange={(vals) => setSelectedKbs(vals as string[])}
                          style={{ display: "flex", flexDirection: "column", gap: 8 }}
                        >
                          {kbs.map((k) => (
                            <Checkbox key={k.uid} value={k.uid}>
                              {k.name} <span className="yp-mono">({k.code})</span>
                            </Checkbox>
                          ))}
                        </Checkbox.Group>
                      </div>
                    </Space>
                  ),
                },
                {
                  key: "runtime",
                  label: "运行设置",
                  forceRender: true,
                  children: (
                    <Space direction="vertical" size={4} style={{ width: "100%", maxWidth: 420 }}>
                      <Form.Item label="默认思考模式" name={["runtime_settings", "thinking_mode"]}>
                        <Select
                          options={[
                            { value: "enabled", label: "强制开启" },
                            { value: "auto", label: "按模型能力自动开启" },
                            { value: "disabled", label: "关闭" },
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
                      <Form.Item label="最大推理步数" name={["runtime_settings", "max_steps"]}>
                        <InputNumber min={1} max={200} style={{ width: "100%" }} />
                      </Form.Item>
                      <Form.Item label="最大子 Agent 递归深度" name={["runtime_settings", "max_subagent_depth"]}>
                        <InputNumber min={0} max={6} style={{ width: "100%" }} />
                      </Form.Item>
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
