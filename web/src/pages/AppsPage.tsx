import {
  App as AntdApp,
  Button,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Spin,
  Switch,
  Tag,
  Tooltip,
} from "antd";
import {
  ArrowDown,
  ArrowUp,
  BarChart3,
  Bot,
  Briefcase,
  Code2,
  Copy,
  FileCheck2,
  LayoutGrid,
  Paperclip,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Rocket,
  Sparkles,
  Trash2,
  UsersRound,
  Wand2,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import {
  ApiError,
  createPublishedApp,
  deletePublishedApp,
  fetchAgentTeams,
  fetchPublishedApps,
  fetchSkillSchemaHint,
  isEmbeddingModel,
  request,
  updatePublishedApp,
  type AgentItem,
  type AgentTeamItem,
  type AppFormFieldSchema,
  type AppFormFieldType,
  type KbSummaryItem,
  type ModelConfigItem,
  type PaginatedResult,
  type PublishedAppCategory,
  type PublishedAppItem,
  type PublishedAppTargetType,
  type PublishedAppVisibility,
  type SkillSummaryItem,
} from "../api";
import { copyToClipboard } from "../components/chat/ChatMarkdown";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

const CATEGORY_OPTIONS: Array<{ value: PublishedAppCategory; label: string; icon: LucideIcon; color: string }> = [
  { value: "data_analysis", label: "数据分析", icon: BarChart3, color: "geekblue" },
  { value: "doc_audit", label: "文档与合规审查", icon: FileCheck2, color: "purple" },
  { value: "engineering", label: "研发与运维", icon: Code2, color: "cyan" },
  { value: "operations", label: "业务运营", icon: Briefcase, color: "gold" },
  { value: "general", label: "通用工具", icon: Wrench, color: "default" },
];

const TARGET_TYPE_META: Record<PublishedAppTargetType, { label: string; color: string; icon: LucideIcon }> = {
  agent: { label: "单智能体", color: "blue", icon: Bot },
  team: { label: "智能体团队", color: "purple", icon: UsersRound },
  skill: { label: "专项技能", color: "cyan", icon: Sparkles },
};

const FIELD_TYPE_OPTIONS: Array<{ value: AppFormFieldType; label: string }> = [
  { value: "text", label: "单行文本" },
  { value: "textarea", label: "多行文本" },
  { value: "number", label: "数字输入" },
  { value: "select", label: "下拉单选" },
  { value: "multi_select", label: "标签多选" },
  { value: "switch", label: "开关 (是/否)" },
];

const VISIBILITY_META: Record<PublishedAppVisibility, { label: string; color: string }> = {
  private: { label: "仅自己可见", color: "default" },
  workspace: { label: "工作区全员可用", color: "green" },
  public: { label: "全局公开", color: "blue" },
};

const ICON_COMPONENTS: Record<string, LucideIcon> = {
  Rocket,
  BarChart3,
  FileCheck2,
  Code2,
  Briefcase,
  Sparkles,
  Bot,
  UsersRound,
  Wrench,
};

interface QuickAppTemplate {
  key: string;
  label: string;
  name: string;
  code: string;
  category: PublishedAppCategory;
  icon: string;
  description: string;
  target_type: PublishedAppTargetType;
  enable_code_interpreter: boolean;
  enable_web_search: boolean;
  allow_file_upload: boolean;
  require_file_upload: boolean;
  upload_hint: string;
  allowed_extensions: string[];
  submit_button_text: string;
  form_schema: AppFormFieldSchema[];
  prompt_template: string;
}

const STARTER_APP_TEMPLATES: QuickAppTemplate[] = [
  {
    key: "excel_bi",
    label: "Excel / CSV 经营报表透视",
    name: "经营数据智能透视与制表",
    code: "excel-bi-analyzer",
    category: "data_analysis",
    icon: "BarChart3",
    description: "上传销售、费用或业务台账 Excel/CSV，自动在 Python 沙箱清洗统计、生成汇总 .xlsx 并绘制趋势图。",
    target_type: "agent",
    enable_code_interpreter: true,
    enable_web_search: false,
    allow_file_upload: true,
    require_file_upload: true,
    upload_hint: "请拖入待分析的业务明细表（支持 .xlsx / .csv）",
    allowed_extensions: [".xlsx", ".csv"],
    submit_button_text: "开始清洗与制表",
    form_schema: [
      {
        key: "analysis_goal",
        label: "核心统计维度与关注指标",
        field_type: "textarea",
        required: true,
        placeholder: "例如：按大区与产品线汇总销售额、同比增速并标记异常波动项",
        help_text: "明确希望在结果汇总表中呈现的指标口径",
        default_value: "",
        options: [],
      },
      {
        key: "report_period",
        label: "统计周期",
        field_type: "select",
        required: true,
        placeholder: "请选择周期",
        help_text: "",
        default_value: "月度汇总",
        options: ["周度快报", "月度汇总", "季度经营分析", "年度复盘"],
      },
      {
        key: "include_chart",
        label: "自动生成可视化对比图表",
        field_type: "switch",
        required: false,
        placeholder: "",
        help_text: "",
        default_value: true,
        options: [],
      },
    ],
    prompt_template:
      "请使用内置 Python 代码解释器对上传的数据表执行【{{report_period}}】精确分析：\n" +
      "- 统计维度与目标：{{analysis_goal}}\n" +
      "- 是否输出对比图表：{{include_chart}}\n" +
      "要求：先核查字段缺失与异常值，生成多工作表汇总 Excel（.xlsx）及清晰可视化图表，并给出核心经营结论与风险建议。",
  },
  {
    key: "doc_audit",
    label: "行业规范 / 隐患台账核查",
    name: "文档规范性与隐患台账审查",
    code: "doc-compliance-auditor",
    category: "doc_audit",
    icon: "FileCheck2",
    description: "上传合同、方案、巡检记录或隐患台账，按预设审核严格度逐项排查风险并输出整改清单。",
    target_type: "agent",
    enable_code_interpreter: true,
    enable_web_search: false,
    allow_file_upload: true,
    require_file_upload: true,
    upload_hint: "请上传待审查文件（支持 .docx / .pdf / .xlsx / .md）",
    allowed_extensions: [".docx", ".pdf", ".xlsx", ".md"],
    submit_button_text: "启动合规排查",
    form_schema: [
      {
        key: "audit_scope",
        label: "核查重点领域",
        field_type: "multi_select",
        required: true,
        placeholder: "选择重点审查维度",
        help_text: "",
        default_value: ["数据与指标一致性", "高风险条款遗漏"],
        options: ["数据与指标一致性", "高风险条款遗漏", "安全与权限边界", "交付验收标准"],
      },
      {
        key: "strictness",
        label: "审核严格等级",
        field_type: "select",
        required: true,
        placeholder: "",
        help_text: "",
        default_value: "标准生产级",
        options: ["快速初筛", "标准生产级", "严格审计级"],
      },
    ],
    prompt_template:
      "请对上传的业务文档/台账执行【{{strictness}}】规范性与风险排查，重点核查：{{audit_scope}}。\n" +
      "请按「严重 / 高危 / 中危 / 建议优化」分级列出问题定位、原文依据与可执行整改建议，并生成一份汇总表格产物。",
  },
  {
    key: "team_review",
    label: "多专家方案评审与质检",
    name: "技术与业务方案多专家会审",
    code: "multi-expert-proposal-review",
    category: "engineering",
    icon: "UsersRound",
    description: "填写方案背景与评审侧重点，由多专家智能体团队从架构、安全、成本与落地性多视角并行输出会审结论。",
    target_type: "agent",
    enable_code_interpreter: false,
    enable_web_search: true,
    allow_file_upload: true,
    require_file_upload: false,
    upload_hint: "可选上传架构方案书、PRD 或评测数据（.md / .pdf / .docx）",
    allowed_extensions: [],
    submit_button_text: "提交专家会审",
    form_schema: [
      {
        key: "project_name",
        label: "方案 / 项目名称",
        field_type: "text",
        required: true,
        placeholder: "例如：核心交易系统多活容灾改造方案",
        help_text: "",
        default_value: "",
        options: [],
      },
      {
        key: "budget_limit",
        label: "预算上限（万元，可选）",
        field_type: "number",
        required: false,
        placeholder: "如 50",
        help_text: "",
        default_value: null,
        options: [],
        min_value: 0,
      },
      {
        key: "review_focus",
        label: "核心评审诉求与约束",
        field_type: "textarea",
        required: true,
        placeholder: "说明当前痛点、上线时间要求、合规或 SLA 红线...",
        help_text: "",
        default_value: "",
        options: [],
      },
    ],
    prompt_template:
      "请对项目《{{project_name}}》（预算上限：{{budget_limit}} 万元）进行多视角深度会审。\n" +
      "核心评审诉求：{{review_focus}}\n" +
      "请输出：1) 核心架构评估与风险矩阵；2) 成本与排期可行性分析；3) 必须补齐的前置检查清单与最终立项建议。",
  },
];

interface AppEditorFormValues {
  name: string;
  code?: string;
  description?: string;
  category: PublishedAppCategory;
  icon: string;
  visibility: PublishedAppVisibility;
  is_enabled: boolean;
  target_type: PublishedAppTargetType;
  agent_uid?: string;
  team_uid?: string;
  skill_uids?: string[];
  kb_uids?: string[];
  model_uid?: string;
  enable_web_search: boolean;
  enable_code_interpreter: boolean;
  allow_file_upload: boolean;
  require_file_upload: boolean;
  upload_hint?: string;
  allowed_extensions_text?: string;
  prompt_template?: string;
  submit_button_text: string;
  show_execution_steps: boolean;
}

export default function AppsPage() {
  const { message } = AntdApp.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const [apps, setApps] = useState<PublishedAppItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [scope, setScope] = useState<"all" | "mine">("all");
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [searchText, setSearchText] = useState("");
  const debouncedSearch = useDebouncedValue(searchText, 250);

  const [editorOpen, setEditorOpen] = useState(false);
  const [editingApp, setEditingApp] = useState<PublishedAppItem | null>(null);
  const [saving, setSaving] = useState(false);
  const [hintLoading, setHintLoading] = useState(false);
  const [formFields, setFormFields] = useState<AppFormFieldSchema[]>([]);
  const [form] = Form.useForm<AppEditorFormValues>();

  const [agents, setAgents] = useState<AgentItem[]>([]);
  const [teams, setTeams] = useState<AgentTeamItem[]>([]);
  const [skills, setSkills] = useState<SkillSummaryItem[]>([]);
  const [kbs, setKbs] = useState<KbSummaryItem[]>([]);
  const [models, setModels] = useState<ModelConfigItem[]>([]);

  const handledQueryRef = useRef<string>("");
  const watchedTargetType = Form.useWatch("target_type", form) || "agent";
  const watchedSkillUids = Form.useWatch("skill_uids", form) || [];
  const watchedAllowUpload = Form.useWatch("allow_file_upload", form);

  const enabledChatModels = useMemo(() => models.filter((m) => m.is_enabled && !isEmbeddingModel(m)), [models]);

  const loadApps = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchPublishedApps({
        category: categoryFilter === "all" ? undefined : categoryFilter,
        mine_only: scope === "mine",
        include_disabled: scope === "mine",
        q: debouncedSearch || undefined,
        page: 1,
        page_size: 100,
      });
      setApps(res.items);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载轻应用列表失败");
    } finally {
      setLoading(false);
    }
  }, [categoryFilter, debouncedSearch, message, scope]);

  const loadMetaOptions = useCallback(async () => {
    try {
      const [agList, tmList, skList, kbList, mdlList] = await Promise.all([
        request<PaginatedResult<AgentItem>>("/api/v1/agents?page=1&page_size=100").then((r) => r.items),
        fetchAgentTeams({ page: 1, page_size: 100 })
          .then((r) => r.items)
          .catch(() => [] as AgentTeamItem[]),
        request<PaginatedResult<SkillSummaryItem>>("/api/v1/skills?page=1&page_size=100").then((r) => r.items),
        request<PaginatedResult<KbSummaryItem>>("/api/v1/knowledge-bases?page=1&page_size=100").then((r) => r.items),
        request<PaginatedResult<ModelConfigItem>>("/api/v1/llm/models?page=1&page_size=100").then((r) => r.items),
      ]);
      setAgents(agList.filter((a) => a.is_enabled));
      setTeams(tmList.filter((t) => t.is_enabled));
      setSkills(skList.filter((s) => s.is_enabled));
      setKbs(kbList);
      setModels(mdlList);
    } catch {
      // 忽略次要元数据加载异常
    }
  }, []);

  useEffect(() => {
    void loadApps();
  }, [loadApps]);

  useEffect(() => {
    void loadMetaOptions();
  }, [loadMetaOptions]);

  const openCreateModal = useCallback(
    (prefill?: Partial<AppEditorFormValues>, fields?: AppFormFieldSchema[]) => {
      setEditingApp(null);
      form.resetFields();
      form.setFieldsValue({
        category: "general",
        icon: "Rocket",
        visibility: "workspace",
        is_enabled: true,
        target_type: "agent",
        enable_web_search: false,
        enable_code_interpreter: true,
        allow_file_upload: true,
        require_file_upload: false,
        submit_button_text: "开始执行",
        show_execution_steps: true,
        ...prefill,
      });
      setFormFields(fields || []);
      setEditorOpen(true);
    },
    [form],
  );

  const openEditModal = useCallback(
    (app: PublishedAppItem) => {
      setEditingApp(app);
      form.setFieldsValue({
        name: app.name,
        code: app.code,
        description: app.description,
        category: app.category,
        icon: app.icon || "Rocket",
        visibility: app.visibility,
        is_enabled: app.is_enabled,
        target_type: app.target_type,
        agent_uid: app.agent_uid || undefined,
        team_uid: app.team_uid || undefined,
        skill_uids: app.skill_uids || [],
        kb_uids: app.kb_uids || [],
        model_uid: app.model_uid || undefined,
        enable_web_search: app.enable_web_search,
        enable_code_interpreter: app.enable_code_interpreter,
        allow_file_upload: app.allow_file_upload,
        require_file_upload: app.require_file_upload,
        upload_hint: app.upload_hint || "",
        allowed_extensions_text: (app.allowed_extensions || []).join(", "),
        prompt_template: app.prompt_template || "",
        submit_button_text: app.submit_button_text || "开始执行",
        show_execution_steps: app.show_execution_steps,
      });
      setFormFields(app.form_schema || []);
      setEditorOpen(true);
    },
    [form],
  );

  const handleApplySkillHint = useCallback(
    async (skillUid: string, silentIfEmpty = false) => {
      if (!skillUid) return;
      setHintLoading(true);
      try {
        const hint = await fetchSkillSchemaHint(skillUid);
        form.setFieldsValue({
          name: form.getFieldValue("name") || hint.suggested_name,
          code: form.getFieldValue("code") || hint.suggested_code,
          description: form.getFieldValue("description") || hint.suggested_description,
          allow_file_upload: hint.suggested_allow_file_upload,
          require_file_upload: hint.suggested_require_file_upload,
          allowed_extensions_text: hint.suggested_allowed_extensions.join(", "),
          upload_hint: hint.suggested_upload_hint,
          prompt_template: hint.suggested_prompt_template,
        });
        if (hint.suggested_form_schema.length > 0) {
          setFormFields(hint.suggested_form_schema);
          message.success(`已从技能包自动识别 ${hint.suggested_form_schema.length} 个表单参数`);
        } else if (!silentIfEmpty) {
          message.info("已填充技能基础说明与指令模板（该技能包未声明额外脚本表单参数，可手动按需添加）");
        }
      } catch (err) {
        if (!silentIfEmpty) {
          message.error(err instanceof ApiError ? err.message : "读取技能表单推荐失败");
        }
      } finally {
        setHintLoading(false);
      }
    },
    [form, message],
  );

  // 处理跨模块一键发布入口：?new=1 / ?publish_skill=... / ?publish_team=... / ?publish_agent=... / ?edit=...
  useEffect(() => {
    const qsKey = searchParams.toString();
    if (!qsKey || qsKey === handledQueryRef.current) return;

    const editRef = searchParams.get("edit");
    const pubSkill = searchParams.get("publish_skill");
    const pubTeam = searchParams.get("publish_team");
    const pubAgent = searchParams.get("publish_agent");
    const isNew = searchParams.get("new") === "1";

    if (editRef) {
      const target = apps.find((a) => a.app_uid === editRef || a.code === editRef);
      if (target) {
        handledQueryRef.current = qsKey;
        openEditModal(target);
        setSearchParams({}, { replace: true });
      }
      return;
    }

    if (pubSkill) {
      handledQueryRef.current = qsKey;
      openCreateModal({ target_type: "skill", skill_uids: [pubSkill], icon: "Sparkles" });
      void handleApplySkillHint(pubSkill, true);
      setSearchParams({}, { replace: true });
      return;
    }

    if (pubTeam && teams.length > 0) {
      handledQueryRef.current = qsKey;
      const tm = teams.find((t) => t.team_uid === pubTeam);
      openCreateModal({
        target_type: "team",
        team_uid: pubTeam,
        name: tm ? `${tm.name} · 轻应用` : "",
        description: tm?.description || "",
        icon: "UsersRound",
        category: "operations",
      });
      setSearchParams({}, { replace: true });
      return;
    }

    if (pubAgent && agents.length > 0) {
      handledQueryRef.current = qsKey;
      const ag = agents.find((a) => a.agent_uid === pubAgent);
      openCreateModal({
        target_type: "agent",
        agent_uid: pubAgent,
        name: ag ? `${ag.name} · 轻应用` : "",
        description: ag?.description || "",
        icon: "Bot",
      });
      setSearchParams({}, { replace: true });
      return;
    }

    if (isNew) {
      handledQueryRef.current = qsKey;
      openCreateModal();
      setSearchParams({}, { replace: true });
    }
  }, [agents, apps, handleApplySkillHint, openCreateModal, openEditModal, searchParams, setSearchParams, teams]);

  const applyStarterTemplate = (tpl: QuickAppTemplate) => {
    form.setFieldsValue({
      name: tpl.name,
      code: tpl.code,
      category: tpl.category,
      icon: tpl.icon,
      description: tpl.description,
      target_type: tpl.target_type,
      enable_code_interpreter: tpl.enable_code_interpreter,
      enable_web_search: tpl.enable_web_search,
      allow_file_upload: tpl.allow_file_upload,
      require_file_upload: tpl.require_file_upload,
      upload_hint: tpl.upload_hint,
      allowed_extensions_text: tpl.allowed_extensions.join(", "),
      submit_button_text: tpl.submit_button_text,
      prompt_template: tpl.prompt_template,
    });
    setFormFields(tpl.form_schema.map((f) => ({ ...f, options: [...f.options] })));
    message.success(`已载入「${tpl.label}」模板，可直接微调后发布`);
  };

  const addEmptyFormField = () => {
    const idx = formFields.length + 1;
    setFormFields((prev) => [
      ...prev,
      {
        key: `param_${idx}`,
        label: `参数 ${idx}`,
        field_type: "text",
        required: false,
        placeholder: "",
        help_text: "",
        default_value: "",
        options: [],
      },
    ]);
  };

  const updateFormField = (index: number, patch: Partial<AppFormFieldSchema>) => {
    setFormFields((prev) => prev.map((item, i) => (i === index ? { ...item, ...patch } : item)));
  };

  const moveFormField = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= formFields.length) return;
    setFormFields((prev) => {
      const next = [...prev];
      const [moved] = next.splice(index, 1);
      next.splice(target, 0, moved);
      return next;
    });
  };

  const removeFormField = (index: number) => {
    setFormFields((prev) => prev.filter((_, i) => i !== index));
  };

  const insertPlaceholderToTemplate = (fieldKey: string) => {
    const cur = String(form.getFieldValue("prompt_template") || "");
    const token = `{{${fieldKey}}}`;
    form.setFieldValue("prompt_template", cur ? `${cur}${cur.endsWith(" ") || cur.endsWith("\n") ? "" : " "}${token}` : token);
  };

  const handleSaveApp = async () => {
    try {
      const vals = await form.validateFields();
      const exts = String(vals.allowed_extensions_text || "")
        .split(/[,，\s]+/)
        .map((x) => x.trim())
        .filter(Boolean);

      const cleanedFields: AppFormFieldSchema[] = formFields.map((f) => ({
        ...f,
        key: f.key.trim(),
        label: f.label.trim(),
        placeholder: (f.placeholder || "").trim(),
        help_text: (f.help_text || "").trim(),
        options: (f.options || []).map((o) => o.trim()).filter(Boolean),
      }));

      const payload = {
        name: vals.name.trim(),
        code: vals.code?.trim() || undefined,
        description: vals.description?.trim() || "",
        category: vals.category,
        icon: vals.icon || "Rocket",
        visibility: vals.visibility,
        is_enabled: Boolean(vals.is_enabled),
        target_type: vals.target_type,
        agent_uid: vals.target_type === "team" ? null : vals.agent_uid || null,
        team_uid: vals.target_type === "team" ? vals.team_uid || null : null,
        skill_uids: vals.skill_uids || [],
        kb_uids: vals.kb_uids || [],
        model_uid: vals.model_uid || null,
        enable_web_search: Boolean(vals.enable_web_search),
        enable_code_interpreter: Boolean(vals.enable_code_interpreter),
        form_schema: cleanedFields,
        allow_file_upload: Boolean(vals.allow_file_upload),
        require_file_upload: Boolean(vals.allow_file_upload && vals.require_file_upload),
        upload_hint: vals.upload_hint?.trim() || "",
        allowed_extensions: exts,
        prompt_template: vals.prompt_template?.trim() || "",
        submit_button_text: vals.submit_button_text?.trim() || "开始执行",
        show_execution_steps: Boolean(vals.show_execution_steps),
      };

      setSaving(true);
      if (editingApp) {
        await updatePublishedApp(editingApp.app_uid, payload);
        message.success("轻应用配置已保存");
      } else {
        const created = await createPublishedApp(payload);
        message.success(`轻应用「${created.name}」已发布上线`);
      }
      setEditorOpen(false);
      await loadApps();
    } catch (err) {
      if (err instanceof ApiError) {
        message.error(err.message);
      }
    } finally {
      setSaving(false);
    }
  };

  const handleToggleEnabled = async (app: PublishedAppItem) => {
    try {
      await updatePublishedApp(app.app_uid, { is_enabled: !app.is_enabled });
      message.success(app.is_enabled ? "已下线停用该轻应用" : "已重新上线启用");
      await loadApps();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "操作失败");
    }
  };

  const handleDeleteApp = async (app: PublishedAppItem) => {
    try {
      await deletePublishedApp(app.app_uid);
      message.success(`轻应用「${app.name}」已删除`);
      await loadApps();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除失败");
    }
  };

  const handleCopyLink = async (app: PublishedAppItem) => {
    const fullUrl = `${window.location.origin}/apps/${encodeURIComponent(app.code)}`;
    const ok = await copyToClipboard(fullUrl);
    if (ok) {
      message.success("已复制轻应用直达链接");
    } else {
      message.warning(`请手动复制链接：${fullUrl}`);
    }
  };

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header" style={{ alignItems: "center" }}>
          <div>
            <h1 className="yp-page-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <LayoutGrid size={20} />
              <span>轻应用门户</span>
            </h1>
            <p className="yp-page-subtitle">
              将复杂 Agent、专业 Skill 与智能体团队一键封装为「填表 + 上传文件 → 直出报告与表格」的零门槛业务工具，安全分发给一线业务同事使用。
            </p>
          </div>
          <Space size={10} wrap>
            <Button icon={<RefreshCw size={14} />} onClick={() => void loadApps()}>
              刷新
            </Button>
            <Button type="primary" icon={<Plus size={14} />} onClick={() => openCreateModal()}>
              发布轻应用
            </Button>
          </Space>
        </div>

        {/* 筛选工具栏 */}
        <div className="yp-apps-toolbar">
          <Space size={8} wrap>
            <Segmented
              value={scope}
              onChange={(val) => setScope(val as "all" | "mine")}
              options={[
                { value: "all", label: "全部可用" },
                { value: "mine", label: "我发布的" },
              ]}
            />
            <div className="yp-apps-cat-pills">
              <button
                type="button"
                className={`yp-apps-cat-pill${categoryFilter === "all" ? " is-active" : ""}`}
                onClick={() => setCategoryFilter("all")}
              >
                全部分类
              </button>
              {CATEGORY_OPTIONS.map((cat) => (
                <button
                  key={cat.value}
                  type="button"
                  className={`yp-apps-cat-pill${categoryFilter === cat.value ? " is-active" : ""}`}
                  onClick={() => setCategoryFilter(cat.value)}
                >
                  {cat.label}
                </button>
              ))}
            </div>
          </Space>
          <Input.Search
            allowClear
            placeholder="搜索轻应用名称、短码或简介"
            style={{ width: 260, maxWidth: "100%" }}
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
          />
        </div>

        {/* 应用卡片网格 */}
        {loading ? (
          <div style={{ padding: 64, textAlign: "center" }}>
            <Spin />
          </div>
        ) : apps.length === 0 ? (
          <div className="yp-panel" style={{ padding: "56px 24px", textAlign: "center" }}>
            <Empty
              description={
                scope === "mine"
                  ? "你还没有发布过业务轻应用，点击下方按钮 1 分钟封装一个零门槛工具"
                  : "当前分类下暂无可用的业务轻应用"
              }
            >
              <Button type="primary" icon={<Plus size={14} />} onClick={() => openCreateModal()}>
                立即发布第一个轻应用
              </Button>
            </Empty>
          </div>
        ) : (
          <div className="yp-apps-grid">
            {apps.map((app) => {
              const IconComp = ICON_COMPONENTS[app.icon] || Rocket;
              const catMeta = CATEGORY_OPTIONS.find((c) => c.value === app.category) || CATEGORY_OPTIONS[4];
              const targetMeta = TARGET_TYPE_META[app.target_type] || TARGET_TYPE_META.agent;
              const visMeta = VISIBILITY_META[app.visibility] || VISIBILITY_META.workspace;

              return (
                <div key={app.app_uid} className={`yp-app-card${!app.is_enabled ? " is-disabled" : ""}`}>
                  <div className="yp-app-card-top">
                    <div className="yp-app-card-icon">
                      <IconComp size={18} />
                    </div>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span className="yp-app-card-title">{app.name}</span>
                        {!app.is_enabled ? (
                          <Tag color="default" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                            已停用
                          </Tag>
                        ) : null}
                      </div>
                      <div className="yp-mono" style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)", marginTop: 2 }}>
                        /apps/{app.code}
                      </div>
                    </div>
                  </div>

                  <p className="yp-app-card-desc">
                    {app.description || "已封装底层智能体与专业工具，填表或上传文件即可直出报告与产物。"}
                  </p>

                  <div className="yp-app-card-tags">
                    <Tag color={targetMeta.color} style={{ marginInlineEnd: 0 }}>
                      {targetMeta.label}：{app.target_name}
                    </Tag>
                    <Tag color={catMeta.color} style={{ marginInlineEnd: 0 }}>
                      {catMeta.label}
                    </Tag>
                    <Tag color={visMeta.color} style={{ marginInlineEnd: 0 }}>
                      {visMeta.label}
                    </Tag>
                  </div>

                  <div className="yp-app-card-meta">
                    <span>{app.form_schema.length} 个表单项</span>
                    <span>·</span>
                    <span>
                      {app.allow_file_upload
                        ? app.require_file_upload
                          ? "必传业务文件"
                          : "支持上传文件"
                        : "纯表单模式"}
                    </span>
                    <span>·</span>
                    <span className="yp-mono">累计 {app.run_count} 次</span>
                  </div>

                  <div className="yp-app-card-footer">
                    <Button
                      type="primary"
                      size="small"
                      icon={<Play size={13} />}
                      onClick={() => navigate(`/apps/${encodeURIComponent(app.code)}`)}
                    >
                      立即使用
                    </Button>
                    <Space size={2}>
                      <Tooltip title="复制轻应用直达链接">
                        <Button
                          size="small"
                          type="text"
                          icon={<Copy size={14} />}
                          onClick={() => void handleCopyLink(app)}
                        />
                      </Tooltip>
                      {app.can_manage ? (
                        <>
                          <Tooltip title="编辑配置与表单">
                            <Button
                              size="small"
                              type="text"
                              icon={<Pencil size={14} />}
                              onClick={() => openEditModal(app)}
                            />
                          </Tooltip>
                          <Tooltip title={app.is_enabled ? "下线停用" : "重新上线"}>
                            <Switch
                              size="small"
                              checked={app.is_enabled}
                              onChange={() => void handleToggleEnabled(app)}
                              style={{ margin: "0 4px" }}
                            />
                          </Tooltip>
                          <Popconfirm
                            title={`确认删除轻应用「${app.name}」？`}
                            description="删除后将释放该访问短码，历史个人运行会话仍保留。"
                            onConfirm={() => void handleDeleteApp(app)}
                          >
                            <Button size="small" type="text" danger icon={<Trash2 size={14} />} />
                          </Popconfirm>
                        </>
                      ) : null}
                    </Space>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* 发布 / 编辑轻应用弹窗 */}
      <Modal
        title={editingApp ? `编辑轻应用：${editingApp.name}` : "发布业务轻应用"}
        open={editorOpen}
        width={820}
        confirmLoading={saving}
        onOk={() => void handleSaveApp()}
        onCancel={() => setEditorOpen(false)}
        okText={editingApp ? "保存修改" : "发布上线"}
      >
        {!editingApp ? (
          <div style={{ marginBottom: 14, padding: "10px 12px", borderRadius: 10, background: "var(--yp-color-surface-subtle, rgba(0,0,0,0.025))" }}>
            <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)", marginBottom: 6 }}>
              一键载入典型业务场景模板（可自由修改）：
            </div>
            <Space wrap size={6}>
              {STARTER_APP_TEMPLATES.map((tpl) => (
                <Button key={tpl.key} size="small" onClick={() => applyStarterTemplate(tpl)}>
                  {tpl.label}
                </Button>
              ))}
            </Space>
          </div>
        ) : null}

        <Form form={form} layout="vertical">
          <div style={{ display: "grid", gridTemplateColumns: "1.4fr 1fr", gap: 12 }}>
            <Form.Item name="name" label="轻应用名称" rules={[{ required: true, message: "请输入轻应用名称" }]}>
              <Input placeholder="例如：线路杆塔隐患智能排查 / 季度经营报表透视" />
            </Form.Item>
            <Form.Item
              name="code"
              label="访问短码（/apps/{code}，留空自动生成）"
              tooltip="仅允许小写字母、数字、连字符或下划线"
            >
              <Input placeholder="例如：pole-risk-checker" />
            </Form.Item>
          </div>

          <Form.Item name="description" label="一句话业务简介">
            <Input placeholder="向业务同事说明这个工具能解决什么问题、会产出什么结果" />
          </Form.Item>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 12 }}>
            <Form.Item name="category" label="业务分类" initialValue="general">
              <Select options={CATEGORY_OPTIONS.map((c) => ({ value: c.value, label: c.label }))} />
            </Form.Item>
            <Form.Item name="icon" label="应用图标" initialValue="Rocket">
              <Select
                options={Object.keys(ICON_COMPONENTS).map((k) => ({ value: k, label: k }))}
              />
            </Form.Item>
            <Form.Item name="visibility" label="可见范围" initialValue="workspace">
              <Select
                options={[
                  { value: "workspace", label: "工作区全员可用（推荐）" },
                  { value: "private", label: "仅自己可见（草稿/私有）" },
                  { value: "public", label: "全局公开" },
                ]}
              />
            </Form.Item>
          </div>

          {/* 底层能力封装 */}
          <div className="yp-apps-section-box">
            <div className="yp-apps-section-title">1. 封装底层执行引擎（业务人员无需关心配置细节）</div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1.5fr", gap: 12 }}>
              <Form.Item name="target_type" label="封装类型" initialValue="agent">
                <Select
                  options={[
                    { value: "agent", label: "单智能体（Agent）" },
                    { value: "skill", label: "专项技能包（Skill）" },
                    { value: "team", label: "智能体团队（Agent Team）" },
                  ]}
                />
              </Form.Item>

              {watchedTargetType === "team" ? (
                <Form.Item
                  name="team_uid"
                  label="绑定智能体团队"
                  rules={[{ required: true, message: "请选择智能体团队" }]}
                >
                  <Select
                    placeholder="选择多专家团队"
                    options={teams.map((t) => ({ value: t.team_uid, label: `${t.name} (${t.collaboration_mode})` }))}
                  />
                </Form.Item>
              ) : (
                <Form.Item name="agent_uid" label="绑定主笔 Agent（可选，留空默认使用协调助手）">
                  <Select
                    allowClear
                    placeholder="默认协调助手"
                    options={agents.map((a) => ({ value: a.agent_uid, label: a.name }))}
                  />
                </Form.Item>
              )}
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "1.4fr 1fr", gap: 12 }}>
              <Form.Item
                name="skill_uids"
                label="固定挂载技能（Skill）"
                rules={
                  watchedTargetType === "skill"
                    ? [{ required: true, message: "封装专项技能时请至少选择一个 Skill" }]
                    : undefined
                }
              >
                <Select
                  mode="multiple"
                  allowClear
                  placeholder="选择执行时自动加载的技能包"
                  options={skills.map((s) => ({ value: s.skill_uid, label: `${s.name} (${s.code})` }))}
                />
              </Form.Item>
              <Form.Item name="model_uid" label="可选指定执行模型">
                <Select
                  allowClear
                  placeholder="跟随 Agent 默认模型"
                  options={enabledChatModels.map((m) => ({ value: m.model_uid, label: m.display_name || m.model_code }))}
                />
              </Form.Item>
            </div>

            {Array.isArray(watchedSkillUids) && watchedSkillUids.length > 0 ? (
              <div style={{ marginBottom: 10 }}>
                <Button
                  size="small"
                  icon={<Wand2 size={13} />}
                  loading={hintLoading}
                  onClick={() => void handleApplySkillHint(watchedSkillUids[0], false)}
                >
                  从所选技能包（y-point.yaml）自动识别表单字段与模板
                </Button>
              </div>
            ) : null}

            <Form.Item name="kb_uids" label="固定挂载知识库（可选）">
              <Select
                mode="multiple"
                allowClear
                placeholder="选择该轻应用固定引用的企业知识库"
                options={kbs.map((k) => ({ value: k.kb_uid, label: k.name }))}
              />
            </Form.Item>

            <Space size={20} wrap>
              <Form.Item name="enable_code_interpreter" label="允许 Python 代码解释器" valuePropName="checked" style={{ marginBottom: 0 }}>
                <Switch />
              </Form.Item>
              <Form.Item name="enable_web_search" label="允许联网搜索" valuePropName="checked" style={{ marginBottom: 0 }}>
                <Switch />
              </Form.Item>
              <Form.Item name="show_execution_steps" label="向用户展示简洁步骤进度" valuePropName="checked" style={{ marginBottom: 0 }}>
                <Switch />
              </Form.Item>
              <Form.Item name="is_enabled" label="立即上线启用" valuePropName="checked" style={{ marginBottom: 0 }}>
                <Switch />
              </Form.Item>
            </Space>
          </div>

          {/* 文件上传设置 */}
          <div className="yp-apps-section-box">
            <div className="yp-apps-section-title" style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <Paperclip size={13} />
              <span>2. 业务文件上传规则</span>
            </div>
            <Space size={24} wrap style={{ marginBottom: 10 }}>
              <Form.Item name="allow_file_upload" label="允许上传业务文件" valuePropName="checked" style={{ marginBottom: 0 }}>
                <Switch />
              </Form.Item>
              {watchedAllowUpload !== false ? (
                <Form.Item name="require_file_upload" label="强制要求上传文件" valuePropName="checked" style={{ marginBottom: 0 }}>
                  <Switch />
                </Form.Item>
              ) : null}
            </Space>
            {watchedAllowUpload !== false ? (
              <div style={{ display: "grid", gridTemplateColumns: "1.4fr 1fr", gap: 12 }}>
                <Form.Item name="upload_hint" label="上传区引导提示">
                  <Input placeholder="例如：请上传季度销售明细 .xlsx 或隐患排查台账" />
                </Form.Item>
                <Form.Item name="allowed_extensions_text" label="允许格式白名单（留空不限，逗号分隔）">
                  <Input placeholder=".xlsx, .csv, .pdf, .docx" />
                </Form.Item>
              </div>
            ) : null}
          </div>

          {/* 结构化表单设计器 */}
          <div className="yp-apps-section-box">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
              <div className="yp-apps-section-title" style={{ marginBottom: 0 }}>
                3. 结构化业务表单字段（{formFields.length} 项）
              </div>
              <Button size="small" type="dashed" icon={<Plus size={12} />} onClick={addEmptyFormField}>
                添加表单字段
              </Button>
            </div>

            {formFields.length === 0 ? (
              <div style={{ fontSize: 12.5, color: "var(--yp-color-text-muted)", padding: "8px 0" }}>
                暂无自定义表单项（适合纯「上传文件 → 一键分析」场景，或点击右上角添加业务参数）。
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {formFields.map((field, idx) => (
                  <div key={`${idx}-${field.key}`} className="yp-apps-field-editor-row">
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1.2fr 120px 84px auto", gap: 8, alignItems: "center" }}>
                      <Input
                        size="small"
                        addonBefore="Key"
                        value={field.key}
                        onChange={(e) => updateFormField(idx, { key: e.target.value })}
                        placeholder="english_key"
                      />
                      <Input
                        size="small"
                        addonBefore="标签"
                        value={field.label}
                        onChange={(e) => updateFormField(idx, { label: e.target.value })}
                        placeholder="中文显示名"
                      />
                      <Select
                        size="small"
                        value={field.field_type}
                        onChange={(v) => updateFormField(idx, { field_type: v })}
                        options={FIELD_TYPE_OPTIONS}
                      />
                      <Space size={4}>
                        <Switch
                          size="small"
                          checked={field.required}
                          onChange={(checked) => updateFormField(idx, { required: checked })}
                        />
                        <span style={{ fontSize: 11.5 }}>必填</span>
                      </Space>
                      <Space size={2}>
                        <Button
                          size="small"
                          type="text"
                          disabled={idx === 0}
                          icon={<ArrowUp size={12} />}
                          onClick={() => moveFormField(idx, -1)}
                        />
                        <Button
                          size="small"
                          type="text"
                          disabled={idx === formFields.length - 1}
                          icon={<ArrowDown size={12} />}
                          onClick={() => moveFormField(idx, 1)}
                        />
                        <Button
                          size="small"
                          type="text"
                          danger
                          icon={<Trash2 size={12} />}
                          onClick={() => removeFormField(idx)}
                        />
                      </Space>
                    </div>

                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginTop: 8 }}>
                      <Input
                        size="small"
                        value={field.placeholder}
                        onChange={(e) => updateFormField(idx, { placeholder: e.target.value })}
                        placeholder="输入占位提示（可选）"
                      />
                      {field.field_type === "select" || field.field_type === "multi_select" ? (
                        <Input
                          size="small"
                          value={(field.options || []).join("，")}
                          onChange={(e) =>
                            updateFormField(idx, {
                              options: e.target.value
                                .split(/[,，\n]+/)
                                .map((s) => s.trim())
                                .filter(Boolean),
                            })
                          }
                          placeholder="候选项（用逗号分隔，如：选项A, 选项B）"
                        />
                      ) : field.field_type === "number" ? (
                        <Space size={6}>
                          <InputNumber
                            size="small"
                            placeholder="最小值"
                            value={field.min_value ?? undefined}
                            onChange={(v) => updateFormField(idx, { min_value: typeof v === "number" ? v : null })}
                          />
                          <InputNumber
                            size="small"
                            placeholder="最大值"
                            value={field.max_value ?? undefined}
                            onChange={(v) => updateFormField(idx, { max_value: typeof v === "number" ? v : null })}
                          />
                        </Space>
                      ) : (
                        <Input
                          size="small"
                          value={field.help_text}
                          onChange={(e) => updateFormField(idx, { help_text: e.target.value })}
                          placeholder="补充填写提示（可选）"
                        />
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Prompt 组装模板与提交按钮 */}
          <div className="yp-apps-section-box" style={{ marginBottom: 0 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 6 }}>
              <div className="yp-apps-section-title" style={{ marginBottom: 0 }}>
                4. 后台指令模板（业务人员不可见；留空则自动拼装全部参数）
              </div>
              {formFields.length > 0 ? (
                <Space size={4} wrap>
                  <span style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>点击插入变量：</span>
                  {formFields.map((f) => (
                    <Tag
                      key={f.key}
                      color="blue"
                      style={{ cursor: "pointer", marginInlineEnd: 0 }}
                      onClick={() => insertPlaceholderToTemplate(f.key)}
                    >
                      {`{{${f.key}}}`}
                    </Tag>
                  ))}
                </Space>
              ) : null}
            </div>
            <Form.Item name="prompt_template" style={{ marginBottom: 10 }}>
              <Input.TextArea
                rows={4}
                placeholder="例如：请根据上传文件和业务参数 {{analysis_goal}} 生成多工作表汇总 Excel 与图表，并输出管理层摘要。"
              />
            </Form.Item>
            <Form.Item name="submit_button_text" label="执行按钮文案" initialValue="开始执行" style={{ marginBottom: 0, maxWidth: 260 }}>
              <Input placeholder="例如：开始分析 / 启动排查" />
            </Form.Item>
          </div>
        </Form>
      </Modal>
    </div>
  );
}
