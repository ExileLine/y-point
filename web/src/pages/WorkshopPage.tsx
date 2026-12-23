import {
  Alert,
  App as AntdApp,
  Button,
  Collapse,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Segmented,
  Select,
  Space,
  Spin,
  Switch,
  Tabs,
  Tag,
  Tooltip,
} from "antd";
import {
  ArrowUpRight,
  BookOpen,
  CheckCircle2,
  Download,
  Edit3,
  Eye,
  FileDown,
  FileText,
  Library,
  Pause,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Sparkles,
  Trash2,
  XCircle,
} from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { useNavigate, useSearchParams } from "react-router-dom";
import remarkGfm from "remark-gfm";

import {
  ApiError,
  createWorkshopProject,
  deleteWorkshopProject,
  downloadAuthenticatedUrl,
  exportWorkshopProject,
  fetchWorkshopProjectDetail,
  fetchWorkshopProjects,
  generateWorkshopOutline,
  isEmbeddingModel,
  notifyInboxUpdated,
  pauseWorkshopProject,
  regenerateWorkshopSection,
  request,
  startWorkshopProject,
  updateWorkshopProject,
  updateWorkshopSection,
  type AgentItem,
  type ArtifactMeta,
  type KbSummaryItem,
  type ModelConfigItem,
  type PaginatedResult,
  type WorkshopDocType,
  type WorkshopProjectDetail,
  type WorkshopProjectItem,
  type WorkshopProjectState,
  type WorkshopSectionInput,
  type WorkshopSectionItem,
} from "../api";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { sanitizeAssistantMarkdown } from "../utils/sanitize";

const ArtifactPreviewDrawer = lazy(() => import("../components/ArtifactPreviewDrawer"));

const DOC_TYPE_OPTIONS: Array<{ value: WorkshopDocType; label: string }> = [
  { value: "book", label: "技术专著 / 长篇书籍" },
  { value: "whitepaper", label: "企业架构白皮书" },
  { value: "handbook", label: "工程实战手册 / SOP" },
  { value: "batch_report", label: "批量专题研究报告" },
];

const PROJECT_STATE_META: Record<WorkshopProjectState, { label: string; color: string }> = {
  draft: { label: "草稿", color: "default" },
  generating_outline: { label: "大纲规划中", color: "processing" },
  outline_ready: { label: "大纲就绪", color: "blue" },
  running: { label: "逐节撰写中", color: "processing" },
  paused: { label: "已暂停（可续跑）", color: "gold" },
  completed: { label: "已完成交付", color: "green" },
  failed: { label: "失败停在断点", color: "red" },
};

const PRESET_TEMPLATES: Array<{
  key: string;
  label: string;
  title: string;
  doc_type: WorkshopDocType;
  target_total_words: number;
  topic_prompt: string;
  style_guide: string;
}> = [
  {
    key: "book",
    label: "云原生技术专著",
    title: "云原生数据平台工程实践：从湖仓一体到实时智能",
    doc_type: "book",
    target_total_words: 120000,
    topic_prompt:
      "面向数据平台架构师、数据工程师与企业技术负责人，系统讲解现代企业数据平台的工程化建设。覆盖：数据战略与平台边界、总体架构与分层设计、湖仓一体与表格式、批流一体与 CDC 管道、元数据治理与数据质量可观测、安全权限合规、成本调度与团队协作。",
    style_guide:
      "中文正式出版风格，由浅入深，理论结合具体落地架构、检查清单、反模式与工程案例；术语全书统一，不写空话，不编造可核查的虚假精确统计数据。",
  },
  {
    key: "whitepaper",
    label: "企业 AI 架构白皮书",
    title: "企业级多 Agent 协同平台架构与治理白皮书",
    doc_type: "whitepaper",
    target_total_words: 40000,
    topic_prompt:
      "系统阐述企业内部落地多智能体（Multi-Agent）协同平台的参考架构、安全沙箱隔离、知识库混合检索、人机协同审批、成本可观测治理与分阶段演进路线图。",
    style_guide: "面向 CTO 与架构委员会的权威白皮书体例，结构清晰，善用对比矩阵与风险缓解清单。",
  },
  {
    key: "handbook",
    label: "高可用运维手册",
    title: "分布式微服务高可用保障与应急响应 SOP 手册",
    doc_type: "handbook",
    target_total_words: 35000,
    topic_prompt:
      "覆盖容量评估、全链路压测、熔断降级、数据库主从切换、消息堆积止血、故障分级复盘与值班 SOP 检查表，可直接供研发与 SRE 团队日常查表执行。",
    style_guide: "实战操作手册风格，每个小节给出明确步骤、排查命令模板、回滚条件与验证标准。",
  },
  {
    key: "batch_report",
    label: "批量专题研究报告",
    title: "2026 重点行业数字化与智能化转型专题研究汇编",
    doc_type: "batch_report",
    target_total_words: 45000,
    topic_prompt:
      "按金融、制造、能源、医疗、零售五大行业分别形成独立深度专题研究章节，每章包含核心业务痛点、典型落地场景、投入产出评估维度与风险合规建议。",
    style_guide: "研究报告风格，各行业章节框架统一便于横向对比，结论克制客观。",
  },
];

interface CreateFormValues {
  title: string;
  doc_type: WorkshopDocType;
  target_total_words: number;
  topic_prompt: string;
  style_guide?: string;
  agent_uid?: string;
  model_uid?: string;
  kb_uids?: string[];
  enable_web_search?: boolean;
  auto_generate_outline?: boolean;
  auto_start?: boolean;
}

interface SectionEditFormValues {
  chapter_index: number;
  chapter_title: string;
  title: string;
  target_words: number;
  outline_points_text: string;
}

export default function WorkshopPage() {
  const { message } = AntdApp.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const [projects, setProjects] = useState<WorkshopProjectItem[]>([]);
  const [loadingList, setLoadingList] = useState(true);
  const [searchText, setSearchText] = useState("");
  const debouncedSearch = useDebouncedValue(searchText, 250);
  const [stateFilter, setStateFilter] = useState<string | undefined>(undefined);

  const [selectedProjectUid, setSelectedProjectUid] = useState<string | null>(() => searchParams.get("project"));
  const [detail, setDetail] = useState<WorkshopProjectDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const [selectedSectionUid, setSelectedSectionUid] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<"section" | "full">("section");
  const [editingMarkdown, setEditingMarkdown] = useState(false);
  const [draftMarkdown, setDraftMarkdown] = useState("");
  const [savingSectionMd, setSavingSectionMd] = useState(false);
  const [regeneratingUid, setRegeneratingUid] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState<string | null>(null);

  const [createOpen, setCreateOpen] = useState(() => searchParams.get("new") === "1");
  const [createSubmitting, setCreateSubmitting] = useState(false);
  const [createForm] = Form.useForm<CreateFormValues>();

  const [secModalOpen, setSecModalOpen] = useState(false);
  const [editingSecObj, setEditingSecObj] = useState<WorkshopSectionItem | null>(null);
  const [secForm] = Form.useForm<SectionEditFormValues>();
  const [savingOutline, setSavingOutline] = useState(false);

  const [newTermKey, setNewTermKey] = useState("");
  const [newTermDesc, setNewTermDesc] = useState("");
  const [savingGlossary, setSavingGlossary] = useState(false);

  const [agents, setAgents] = useState<AgentItem[]>([]);
  const [models, setModels] = useState<ModelConfigItem[]>([]);
  const [kbs, setKbs] = useState<KbSummaryItem[]>([]);
  const [previewArt, setPreviewArt] = useState<ArtifactMeta | null>(null);

  const prevStateRef = useRef<string | null>(null);
  const lastUrlProjectRef = useRef<string | null>(searchParams.get("project"));

  const syncProjectUrlParam = useCallback(
    (uid: string | null) => {
      lastUrlProjectRef.current = uid;
      setSearchParams(
        (prev) => {
          const cur = prev.get("project");
          const hasNew = prev.has("new");
          if ((uid ? cur === uid : !cur) && !hasNew) {
            return prev;
          }
          const next = new URLSearchParams(prev);
          if (uid) {
            next.set("project", uid);
          } else {
            next.delete("project");
          }
          next.delete("new");
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const enabledChatModels = useMemo(() => models.filter((m) => m.is_enabled && !isEmbeddingModel(m)), [models]);

  const loadMetaOptions = useCallback(async () => {
    try {
      const [agRes, mdlRes, kbRes] = await Promise.all([
        request<PaginatedResult<AgentItem>>("/api/v1/agents?page=1&page_size=100").then((r) => r.items),
        request<PaginatedResult<ModelConfigItem>>("/api/v1/llm/models?page=1&page_size=100").then((r) => r.items),
        request<PaginatedResult<KbSummaryItem>>("/api/v1/knowledge-bases?page=1&page_size=100").then((r) => r.items),
      ]);
      setAgents(agRes.filter((a) => a.is_enabled));
      setModels(mdlRes);
      setKbs(kbRes);
    } catch {
      // 忽略次要下拉元数据加载失败
    }
  }, []);

  const loadProjects = useCallback(
    async (opts?: { silent?: boolean }): Promise<WorkshopProjectItem[]> => {
      if (!opts?.silent) setLoadingList(true);
      try {
        const res = await fetchWorkshopProjects({
          state: stateFilter,
          q: debouncedSearch || undefined,
          page: 1,
          page_size: 50,
        });
        setProjects(res.items);
        const urlUid = searchParams.get("project");
        const isUnfiltered = !stateFilter && !debouncedSearch.trim();
        let resolvedUid: string | null = null;
        setSelectedProjectUid((cur) => {
          if (cur && res.items.some((p) => p.project_uid === cur)) {
            resolvedUid = cur;
            return cur;
          }
          if (urlUid && res.items.some((p) => p.project_uid === urlUid)) {
            resolvedUid = urlUid;
            return urlUid;
          }
          resolvedUid = res.items[0]?.project_uid ?? null;
          return resolvedUid;
        });
        if (isUnfiltered && urlUid && resolvedUid !== urlUid) {
          syncProjectUrlParam(resolvedUid);
        }
        return res.items;
      } catch (err) {
        if (!opts?.silent) {
          message.error(err instanceof ApiError ? err.message : "加载长文工坊列表失败");
        }
        return [];
      } finally {
        if (!opts?.silent) setLoadingList(false);
      }
    },
    [debouncedSearch, message, searchParams, stateFilter, syncProjectUrlParam],
  );

  const loadDetail = useCallback(
    async (uid: string, opts?: { silent?: boolean }) => {
      if (!opts?.silent) setLoadingDetail(true);
      try {
        const data = await fetchWorkshopProjectDetail(uid);
        setDetail(data);
        setProjects((prev) => prev.map((p) => (p.project_uid === data.project_uid ? { ...p, ...data } : p)));

        const prevSt = prevStateRef.current;
        prevStateRef.current = data.state;
        if (
          prevSt &&
          (prevSt === "running" || prevSt === "generating_outline") &&
          (data.state === "completed" || data.state === "failed")
        ) {
          notifyInboxUpdated();
          if (data.state === "completed") {
            message.success(`《${data.title}》已完成全部小节撰写并自动合稿导出`);
          } else {
            message.warning(`《${data.title}》执行遇到异常并停在断点，可在修复后点击断点续跑`);
          }
        }

        setSelectedSectionUid((cur) => {
          if (cur && data.sections.some((s) => s.section_uid === cur)) return cur;
          if (data.current_section_uid && data.sections.some((s) => s.section_uid === data.current_section_uid)) {
            return data.current_section_uid;
          }
          return data.sections[0]?.section_uid ?? null;
        });
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          setDetail(null);
          setSelectedSectionUid(null);
          setProjects((prev) => {
            const remaining = prev.filter((p) => p.project_uid !== uid);
            const fallback = remaining[0]?.project_uid ?? null;
            setSelectedProjectUid(fallback);
            syncProjectUrlParam(fallback);
            return remaining;
          });
          return;
        }
        if (!opts?.silent) {
          message.error(err instanceof ApiError ? err.message : "加载工程详情失败");
        }
      } finally {
        if (!opts?.silent) setLoadingDetail(false);
      }
    },
    [message, syncProjectUrlParam],
  );

  useEffect(() => {
    void loadMetaOptions();
  }, [loadMetaOptions]);

  useEffect(() => {
    void loadProjects();
  }, [loadProjects]);

  useEffect(() => {
    const pParam = searchParams.get("project");
    if (pParam !== lastUrlProjectRef.current) {
      lastUrlProjectRef.current = pParam;
      if (pParam) {
        setSelectedProjectUid(pParam);
      }
    }
    if (searchParams.get("new") === "1") {
      setCreateOpen(true);
    }
  }, [searchParams]);

  useEffect(() => {
    prevStateRef.current = null;
    setEditingMarkdown(false);
    if (!selectedProjectUid) {
      setDetail(null);
      setSelectedSectionUid(null);
      return;
    }
    void loadDetail(selectedProjectUid);
  }, [selectedProjectUid, loadDetail]);

  const isPollingNeeded = useMemo(() => {
    if (detail && (detail.state === "running" || detail.state === "generating_outline")) return true;
    return projects.some((p) => p.state === "running" || p.state === "generating_outline");
  }, [detail, projects]);

  useEffect(() => {
    if (!isPollingNeeded) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "visible") return;
      if (selectedProjectUid) {
        void loadDetail(selectedProjectUid, { silent: true });
      }
      void loadProjects({ silent: true });
    }, 2500);
    return () => window.clearInterval(timer);
  }, [isPollingNeeded, loadDetail, loadProjects, selectedProjectUid]);

  const activeSection = useMemo(
    () => detail?.sections.find((s) => s.section_uid === selectedSectionUid) ?? null,
    [detail, selectedSectionUid],
  );

  const groupedChapters = useMemo(() => {
    if (!detail) return [];
    const map = new Map<string, { chapterIndex: number; chapterTitle: string; sections: WorkshopSectionItem[] }>();
    for (const sec of detail.sections) {
      const key = `${sec.chapter_index}::${sec.chapter_title}`;
      let grp = map.get(key);
      if (!grp) {
        grp = { chapterIndex: sec.chapter_index, chapterTitle: sec.chapter_title, sections: [] };
        map.set(key, grp);
      }
      grp.sections.push(sec);
    }
    return Array.from(map.values());
  }, [detail]);

  const fullBookMarkdown = useMemo(() => {
    if (!detail) return "";
    const parts: string[] = [`# ${detail.title}\n`];
    let lastChap = "";
    for (const sec of detail.sections) {
      if (!sec.content_markdown?.trim()) continue;
      if (sec.chapter_title !== lastChap) {
        lastChap = sec.chapter_title;
        parts.push(`\n---\n\n# ${sec.chapter_title}\n`);
      }
      parts.push(`\n## ${sec.title}\n\n${sec.content_markdown.trim()}\n`);
    }
    return parts.length > 1 ? parts.join("\n") : "";
  }, [detail]);

  const handleSelectProject = (uid: string) => {
    setSelectedProjectUid(uid);
    syncProjectUrlParam(uid);
  };

  const handleManualRefresh = async () => {
    const latestItems = await loadProjects();
    const targetUid =
      selectedProjectUid && latestItems.some((p) => p.project_uid === selectedProjectUid)
        ? selectedProjectUid
        : latestItems[0]?.project_uid ?? null;
    if (targetUid) {
      await loadDetail(targetUid);
    }
  };

  const applyPresetToForm = (preset: (typeof PRESET_TEMPLATES)[number]) => {
    createForm.setFieldsValue({
      title: preset.title,
      doc_type: preset.doc_type,
      target_total_words: preset.target_total_words,
      topic_prompt: preset.topic_prompt,
      style_guide: preset.style_guide,
    });
  };

  const handleCreateSubmit = async () => {
    try {
      const vals = await createForm.validateFields();
      setCreateSubmitting(true);
      const created = await createWorkshopProject({
        title: vals.title.trim(),
        doc_type: vals.doc_type,
        target_total_words: vals.target_total_words,
        topic_prompt: vals.topic_prompt.trim(),
        style_guide: vals.style_guide?.trim() || "",
        agent_uid: vals.agent_uid || null,
        model_uid: vals.model_uid || null,
        kb_uids: vals.kb_uids || [],
        enable_web_search: Boolean(vals.enable_web_search),
        auto_generate_outline: Boolean(vals.auto_generate_outline),
        auto_start: Boolean(vals.auto_start),
      });
      message.success(
        vals.auto_generate_outline
          ? `工程《${created.title}》已创建，后台正在自动规划大纲`
          : `工程《${created.title}》已创建`,
      );
      setCreateOpen(false);
      createForm.resetFields();
      await loadProjects({ silent: true });
      handleSelectProject(created.project_uid);
      setDetail(created);
    } catch (err) {
      if (err instanceof ApiError) {
        message.error(err.message);
      }
    } finally {
      setCreateSubmitting(false);
    }
  };

  const handleGenerateOutline = async (autoStart = false) => {
    if (!detail) return;
    setActionBusy("outline");
    try {
      const updated = await generateWorkshopOutline(detail.project_uid, {
        auto_start: autoStart,
        run_in_background: true,
      });
      setDetail(updated);
      message.success(autoStart ? "已触发大纲规划并将在就绪后自动撰写" : "后台正在为您规划多章结构大纲与术语表");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "大纲规划触发失败");
    } finally {
      setActionBusy(null);
    }
  };

  const handleStartOrResume = async () => {
    if (!detail) return;
    setActionBusy("start");
    try {
      const updated = await startWorkshopProject(detail.project_uid);
      setDetail(updated);
      message.success("已启动逐节持久化撰写流水线（自动跳过已完成断点）");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "启动失败");
    } finally {
      setActionBusy(null);
    }
  };

  const handlePause = async () => {
    if (!detail) return;
    setActionBusy("pause");
    try {
      const updated = await pauseWorkshopProject(detail.project_uid);
      setDetail(updated);
      message.info("流水线已安全暂停，已完成小节均已保存，随时可断点续跑");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "暂停失败");
    } finally {
      setActionBusy(null);
    }
  };

  const handleExport = async () => {
    if (!detail) return;
    setActionBusy("export");
    try {
      const updated = await exportWorkshopProject(detail.project_uid);
      setDetail(updated);
      notifyInboxUpdated();
      message.success("已合稿生成完整 Markdown (.md) 与 Word (.docx) 产物");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "合稿导出失败");
    } finally {
      setActionBusy(null);
    }
  };

  const handleDeleteProject = async (uid: string) => {
    try {
      await deleteWorkshopProject(uid);
      message.success("长文工程已删除");
      const remaining = projects.filter((p) => p.project_uid !== uid);
      const fallbackUid = remaining[0]?.project_uid ?? null;
      if (selectedProjectUid === uid || searchParams.get("project") === uid) {
        setSelectedProjectUid(fallbackUid);
        setDetail(null);
        setSelectedSectionUid(null);
        syncProjectUrlParam(fallbackUid);
      }
      await loadProjects();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除失败");
    }
  };

  const openSectionModal = (sec: WorkshopSectionItem | null) => {
    setEditingSecObj(sec);
    if (sec) {
      secForm.setFieldsValue({
        chapter_index: sec.chapter_index,
        chapter_title: sec.chapter_title,
        title: sec.title,
        target_words: sec.target_words,
        outline_points_text: (sec.outline_points || []).join("\n"),
      });
    } else {
      const last = detail?.sections[detail.sections.length - 1];
      secForm.setFieldsValue({
        chapter_index: last ? last.chapter_index : 1,
        chapter_title: last ? last.chapter_title : "第1章 核心主题",
        title: "",
        target_words: 3000,
        outline_points_text: "",
      });
    }
    setSecModalOpen(true);
  };

  const handleSaveSectionModal = async () => {
    if (!detail) return;
    try {
      const vals = await secForm.validateFields();
      const pts = vals.outline_points_text
        .split("\n")
        .map((x) => x.trim())
        .filter(Boolean);
      setSavingOutline(true);
      if (editingSecObj) {
        const updated = await updateWorkshopSection(detail.project_uid, editingSecObj.section_uid, {
          chapter_index: vals.chapter_index,
          chapter_title: vals.chapter_title.trim(),
          title: vals.title.trim(),
          target_words: vals.target_words,
          outline_points: pts,
        });
        setDetail(updated);
      } else {
        const nextSections: WorkshopSectionInput[] = [
          ...detail.sections.map((s) => ({
            section_uid: s.section_uid,
            chapter_index: s.chapter_index,
            chapter_title: s.chapter_title,
            title: s.title,
            outline_points: s.outline_points,
            target_words: s.target_words,
          })),
          {
            chapter_index: vals.chapter_index,
            chapter_title: vals.chapter_title.trim(),
            title: vals.title.trim(),
            outline_points: pts,
            target_words: vals.target_words,
          },
        ];
        const updated = await updateWorkshopProject(detail.project_uid, { sections: nextSections });
        setDetail(updated);
        const added = updated.sections[updated.sections.length - 1];
        if (added) setSelectedSectionUid(added.section_uid);
      }
      setSecModalOpen(false);
      message.success("章节大纲已更新");
    } catch (err) {
      if (err instanceof ApiError) message.error(err.message);
    } finally {
      setSavingOutline(false);
    }
  };

  const handleDeleteSection = async (secUid: string) => {
    if (!detail) return;
    try {
      const nextSections: WorkshopSectionInput[] = detail.sections
        .filter((s) => s.section_uid !== secUid)
        .map((s) => ({
          section_uid: s.section_uid,
          chapter_index: s.chapter_index,
          chapter_title: s.chapter_title,
          title: s.title,
          outline_points: s.outline_points,
          target_words: s.target_words,
        }));
      const updated = await updateWorkshopProject(detail.project_uid, { sections: nextSections });
      setDetail(updated);
      if (selectedSectionUid === secUid) {
        setSelectedSectionUid(updated.sections[0]?.section_uid ?? null);
      }
      message.success("已移除该小节");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "移除小节失败");
    }
  };

  const handleSaveManualMarkdown = async () => {
    if (!detail || !activeSection) return;
    setSavingSectionMd(true);
    try {
      const updated = await updateWorkshopSection(detail.project_uid, activeSection.section_uid, {
        content_markdown: draftMarkdown,
      });
      setDetail(updated);
      setEditingMarkdown(false);
      message.success("小节正文与字数统计已保存");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存正文失败");
    } finally {
      setSavingSectionMd(false);
    }
  };

  const handleRegenerateSection = async (sec: WorkshopSectionItem) => {
    if (!detail) return;
    setRegeneratingUid(sec.section_uid);
    try {
      const updated = await regenerateWorkshopSection(detail.project_uid, sec.section_uid);
      setDetail(updated);
      message.success(`《${sec.title}》已完成重写`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "重写失败");
    } finally {
      setRegeneratingUid(null);
    }
  };

  const handleAddGlossaryTerm = async () => {
    if (!detail) return;
    const k = newTermKey.trim();
    const v = newTermDesc.trim();
    if (!k || !v) {
      message.warning("请填写术语名称与统一定义");
      return;
    }
    setSavingGlossary(true);
    try {
      const updated = await updateWorkshopProject(detail.project_uid, {
        glossary: { ...detail.glossary, [k]: v },
      });
      setDetail(updated);
      setNewTermKey("");
      setNewTermDesc("");
      message.success("术语已保存");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存术语失败");
    } finally {
      setSavingGlossary(false);
    }
  };

  const handleRemoveGlossaryTerm = async (term: string) => {
    if (!detail) return;
    const next = { ...detail.glossary };
    delete next[term];
    setSavingGlossary(true);
    try {
      const updated = await updateWorkshopProject(detail.project_uid, { glossary: next });
      setDetail(updated);
      message.success("术语已移除");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "移除术语失败");
    } finally {
      setSavingGlossary(false);
    }
  };

  const isProjectBusy = Boolean(detail && (detail.state === "running" || detail.state === "generating_outline"));

  return (
    <div className="yp-workshop-shell">
      <div className="yp-workshop-container">
        <div className="yp-page-header yp-workshop-header">
          <div>
            <h1 className="yp-page-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <Library size={20} />
              <span>长文工坊</span>
            </h1>
            <p className="yp-page-subtitle">
              专为数万至数十万字书籍、企业白皮书与批量专题报告打造：大纲规划 → O(1) 滚动记忆逐节撰写 → 断点续跑 → 一键导出 Markdown 与 Word (.docx)
            </p>
          </div>
          <Space size={10} wrap>
            <Button icon={<RefreshCw size={14} />} onClick={() => void handleManualRefresh()}>
              刷新
            </Button>
            <Button
              type="primary"
              icon={<Plus size={14} />}
              onClick={() => {
                createForm.setFieldsValue({
                  doc_type: "book",
                  target_total_words: 30000,
                  enable_web_search: false,
                  auto_generate_outline: true,
                  auto_start: false,
                });
                setCreateOpen(true);
              }}
            >
              新建长文工程
            </Button>
          </Space>
        </div>

        <div className="yp-workshop-grid">
          {/* 左侧：工程列表 */}
          <div className="yp-workshop-card">
            <div style={{ padding: "14px 14px 12px", borderBottom: "1px solid var(--yp-color-border)", display: "flex", flexDirection: "column", gap: 8 }}>
            <Input.Search
              allowClear
              size="small"
              placeholder="搜索书名或主题"
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
            />
            <Select
              allowClear
              size="small"
              placeholder="按状态筛选"
              value={stateFilter}
              onChange={(v) => setStateFilter(v)}
              options={Object.entries(PROJECT_STATE_META).map(([k, v]) => ({ value: k, label: v.label }))}
            />
          </div>

          <div style={{ flex: 1, overflowY: "auto", padding: 8 }}>
            {loadingList ? (
              <div style={{ padding: 32, textAlign: "center" }}>
                <Spin />
              </div>
            ) : projects.length === 0 ? (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="还没有长文工程"
                style={{ marginTop: 40 }}
              />
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {projects.map((p) => {
                  const st = PROJECT_STATE_META[p.state] || { label: p.state, color: "default" };
                  const active = p.project_uid === selectedProjectUid;
                  return (
                    <div
                      key={p.project_uid}
                      onClick={() => handleSelectProject(p.project_uid)}
                      style={{
                        padding: "10px 12px",
                        borderRadius: 10,
                        cursor: "pointer",
                        border: active ? "1px solid var(--yp-color-brand)" : "1px solid var(--yp-color-border)",
                        background: active ? "var(--yp-color-brand-soft, rgba(37, 99, 235, 0.06))" : "transparent",
                        transition: "all 0.15s ease",
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 6 }}>
                        <div style={{ fontWeight: 600, fontSize: 13.5, lineHeight: 1.35, wordBreak: "break-word" }}>
                          {p.title}
                        </div>
                        <Tag color={st.color} style={{ marginInlineEnd: 0, flexShrink: 0, fontSize: 11 }}>
                          {st.label}
                        </Tag>
                      </div>
                      <div style={{ marginTop: 6, fontSize: 12, color: "var(--yp-color-text-muted)", display: "flex", justifyContent: "space-between" }}>
                        <span>
                          {p.completed_sections}/{p.total_sections} 节
                        </span>
                        <span className="yp-mono">
                          {p.actual_word_count.toLocaleString()} / {p.target_total_words.toLocaleString()} 字
                        </span>
                      </div>
                      <Progress
                        percent={p.progress_percent}
                        size="small"
                        showInfo={false}
                        status={p.state === "failed" ? "exception" : p.state === "running" ? "active" : undefined}
                        style={{ marginTop: 4, marginBottom: 0 }}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>

        {/* 右侧：当前工程工作台 */}
        <div className="yp-workshop-card">
          {loadingDetail && !detail ? (
            <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center" }}>
              <Spin />
            </div>
          ) : !detail ? (
            <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", padding: 32 }}>
              <Empty description="在左侧选择工程，或点击右上角「新建长文工程」开启多章书稿流水线" />
            </div>
          ) : (
            <>
              {/* 工程顶栏与进度控制 */}
              <div className="yp-workshop-proj-head">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 16, flexWrap: "wrap" }}>
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <Space size={8} wrap>
                      <span style={{ fontSize: 17, fontWeight: 650 }}>{detail.title}</span>
                      <Tag color={PROJECT_STATE_META[detail.state]?.color}>
                        {PROJECT_STATE_META[detail.state]?.label || detail.state}
                      </Tag>
                      <Tag>{DOC_TYPE_OPTIONS.find((d) => d.value === detail.doc_type)?.label || detail.doc_type}</Tag>
                    </Space>
                    <div style={{ marginTop: 6, fontSize: 12.5, color: "var(--yp-color-text-muted)", display: "flex", gap: 14, flexWrap: "wrap" }}>
                      <span>
                        章节进度：<strong className="yp-mono">{detail.completed_sections} / {detail.total_sections}</strong> 节（{detail.progress_percent}%）
                      </span>
                      <span>
                        累计产出：<strong className="yp-mono">{detail.actual_word_count.toLocaleString()}</strong> / {detail.target_total_words.toLocaleString()} 字
                      </span>
                      {detail.enable_web_search ? <Tag color="cyan" style={{ marginInlineEnd: 0 }}>已开联网参考</Tag> : null}
                      {detail.kb_uids.length > 0 ? <Tag color="green" style={{ marginInlineEnd: 0 }}>挂载 {detail.kb_uids.length} 个知识库</Tag> : null}
                    </div>
                  </div>

                  <Space wrap size={6}>
                    {!isProjectBusy ? (
                      <Button
                        size="small"
                        icon={<Sparkles size={13} />}
                        loading={actionBusy === "outline"}
                        onClick={() => void handleGenerateOutline(false)}
                      >
                        {detail.total_sections > 0 ? "重规划大纲" : "AI 规划大纲"}
                      </Button>
                    ) : null}

                    {isProjectBusy ? (
                      <Button
                        size="small"
                        danger
                        icon={<Pause size={13} />}
                        loading={actionBusy === "pause"}
                        onClick={() => void handlePause()}
                      >
                        安全暂停
                      </Button>
                    ) : detail.total_sections > 0 && detail.completed_sections < detail.total_sections ? (
                      <Button
                        size="small"
                        type="primary"
                        icon={<Play size={13} />}
                        loading={actionBusy === "start"}
                        onClick={() => void handleStartOrResume()}
                      >
                        {detail.completed_sections > 0 || detail.state === "failed" || detail.state === "paused"
                          ? "断点续跑"
                          : "开始全书撰写"}
                      </Button>
                    ) : null}

                    {detail.completed_sections > 0 && !isProjectBusy ? (
                      <Button
                        size="small"
                        icon={<FileDown size={13} />}
                        loading={actionBusy === "export"}
                        onClick={() => void handleExport()}
                      >
                        合稿导出 (.md + .docx)
                      </Button>
                    ) : null}

                    {detail.session_uid ? (
                      <Button
                        size="small"
                        icon={<ArrowUpRight size={13} />}
                        onClick={() => navigate(`/chat?session=${encodeURIComponent(detail.session_uid!)}`)}
                      >
                        归档对话
                      </Button>
                    ) : null}

                    <Popconfirm
                      title="确认删除该长文工程？"
                      description="将停止后台任务并移除全部章节内容。"
                      onConfirm={() => void handleDeleteProject(detail.project_uid)}
                    >
                      <Button size="small" type="text" danger icon={<Trash2 size={13} />} />
                    </Popconfirm>
                  </Space>
                </div>

                <Progress
                  percent={detail.progress_percent}
                  size="small"
                  status={detail.state === "failed" ? "exception" : isProjectBusy ? "active" : undefined}
                  style={{ marginTop: 8, marginBottom: 0 }}
                />

                {detail.error_message ? (
                  <Alert
                    type="error"
                    showIcon
                    style={{ marginTop: 8 }}
                    message={detail.error_message}
                  />
                ) : null}

                {detail.artifacts && detail.artifacts.length > 0 ? (
                  <div style={{ marginTop: 8, display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>最新合稿产物：</span>
                    {detail.artifacts.map((art) => (
                      <Space.Compact key={art.artifact_uid} size="small">
                        <Button
                          size="small"
                          icon={<Eye size={12} />}
                          onClick={() => setPreviewArt(art)}
                        >
                          在线预览 {art.name}
                        </Button>
                        <Tooltip title="下载文件">
                          <Button
                            size="small"
                            icon={<Download size={12} />}
                            onClick={() =>
                              void downloadAuthenticatedUrl(`/api/v1/artifacts/${art.artifact_uid}/download`, art.name)
                            }
                          />
                        </Tooltip>
                      </Space.Compact>
                    ))}
                  </div>
                ) : null}
              </div>

              {/* 下部双栏：左（章节大纲 / 术语表） + 右（正文阅读与编辑画布） */}
              <div className="yp-workshop-split">
                {/* 左栏：大纲树与术语表 */}
                <div className="yp-workshop-outline-col">
                  <Tabs
                    size="small"
                    className="yp-workshop-tabs"
                    items={[
                      {
                        key: "outline",
                        label: `章节目录 (${detail.sections.length})`,
                        children: (
                          <div className="yp-workshop-tab-body">
                            <div style={{ marginBottom: 10, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                              <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>点击小节查看正文或调整大纲</span>
                              <Button
                                size="small"
                                type="dashed"
                                disabled={isProjectBusy}
                                icon={<Plus size={12} />}
                                onClick={() => openSectionModal(null)}
                              >
                                新增小节
                              </Button>
                            </div>
                            <div style={{ flex: 1, overflowY: "auto", paddingRight: 4 }}>
                              {groupedChapters.length === 0 ? (
                                <Empty
                                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                                  description="尚无章节大纲，点击上方「AI 规划大纲」或手动新增小节"
                                  style={{ marginTop: 28 }}
                                />
                              ) : (
                                groupedChapters.map((chap) => (
                                  <div key={`${chap.chapterIndex}-${chap.chapterTitle}`} style={{ marginBottom: 12 }}>
                                    <div style={{ fontSize: 12.5, fontWeight: 650, padding: "4px 6px", color: "var(--yp-color-text-secondary)" }}>
                                      {chap.chapterTitle}
                                    </div>
                                    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                                      {chap.sections.map((sec) => {
                                        const isSel = sec.section_uid === selectedSectionUid;
                                        return (
                                          <div
                                            key={sec.section_uid}
                                            onClick={() => {
                                              setSelectedSectionUid(sec.section_uid);
                                              setViewMode("section");
                                              setEditingMarkdown(false);
                                            }}
                                            style={{
                                              padding: "7px 9px",
                                              borderRadius: 8,
                                              cursor: "pointer",
                                              border: isSel ? "1px solid var(--yp-color-brand)" : "1px solid transparent",
                                              background: isSel ? "var(--yp-color-brand-soft, rgba(37, 99, 235, 0.08))" : "var(--yp-color-surface-subtle, rgba(0,0,0,0.02))",
                                            }}
                                          >
                                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                                              <span style={{ fontSize: 12.5, fontWeight: isSel ? 600 : 500, flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                                                {sec.title}
                                              </span>
                                              {sec.state === "completed" ? (
                                                <CheckCircle2 size={14} style={{ color: "#16a34a", flexShrink: 0 }} />
                                              ) : sec.state === "running" ? (
                                                <Spin size="small" />
                                              ) : sec.state === "failed" ? (
                                                <XCircle size={14} style={{ color: "#dc2626", flexShrink: 0 }} />
                                              ) : (
                                                <Tag style={{ marginInlineEnd: 0, fontSize: 10 }}>待写</Tag>
                                              )}
                                            </div>
                                            <div style={{ marginTop: 4, display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                                              <span className="yp-mono">
                                                {sec.word_count > 0 ? `${sec.word_count.toLocaleString()} 字` : `目标 ${sec.target_words.toLocaleString()} 字`}
                                              </span>
                                              {!isProjectBusy ? (
                                                <Space size={2} onClick={(e) => e.stopPropagation()}>
                                                  <Tooltip title="编辑大纲">
                                                    <Button
                                                      type="text"
                                                      size="small"
                                                      icon={<Edit3 size={11} />}
                                                      onClick={() => openSectionModal(sec)}
                                                    />
                                                  </Tooltip>
                                                  <Tooltip title="单独重写本节">
                                                    <Button
                                                      type="text"
                                                      size="small"
                                                      loading={regeneratingUid === sec.section_uid}
                                                      icon={<RotateCcw size={11} />}
                                                      onClick={() => void handleRegenerateSection(sec)}
                                                    />
                                                  </Tooltip>
                                                  <Popconfirm title="删除该小节？" onConfirm={() => void handleDeleteSection(sec.section_uid)}>
                                                    <Button type="text" size="small" danger icon={<Trash2 size={11} />} />
                                                  </Popconfirm>
                                                </Space>
                                              ) : null}
                                            </div>
                                          </div>
                                        );
                                      })}
                                    </div>
                                  </div>
                                ))
                              )}
                            </div>
                          </div>
                        ),
                      },
                      {
                        key: "glossary",
                        label: `全局术语 (${Object.keys(detail.glossary || {}).length})`,
                        children: (
                          <div className="yp-workshop-tab-body" style={{ gap: 10, overflowY: "auto" }}>
                            <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                              每节撰写都会自动注入此术语表，保证全书概念口径 100% 统一。
                            </div>
                            <Space.Compact style={{ width: "100%" }}>
                              <Input
                                size="small"
                                placeholder="术语名称"
                                value={newTermKey}
                                onChange={(e) => setNewTermKey(e.target.value)}
                                style={{ width: "36%" }}
                              />
                              <Input
                                size="small"
                                placeholder="统一定义与约束"
                                value={newTermDesc}
                                onChange={(e) => setNewTermDesc(e.target.value)}
                                style={{ width: "48%" }}
                              />
                              <Button
                                size="small"
                                type="primary"
                                loading={savingGlossary}
                                onClick={() => void handleAddGlossaryTerm()}
                              >
                                添加
                              </Button>
                            </Space.Compact>
                            {Object.keys(detail.glossary || {}).length === 0 ? (
                              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无术语条目（AI 规划大纲时会自动提炼）" />
                            ) : (
                              Object.entries(detail.glossary).map(([term, desc]) => (
                                <div
                                  key={term}
                                  style={{
                                    padding: "8px 10px",
                                    borderRadius: 8,
                                    border: "1px solid var(--yp-color-border)",
                                    display: "flex",
                                    justifyContent: "space-between",
                                    gap: 8,
                                  }}
                                >
                                  <div style={{ minWidth: 0 }}>
                                    <div style={{ fontWeight: 600, fontSize: 12.5 }}>{term}</div>
                                    <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)", marginTop: 2 }}>{desc}</div>
                                  </div>
                                  <Button
                                    size="small"
                                    type="text"
                                    danger
                                    icon={<Trash2 size={12} />}
                                    onClick={() => void handleRemoveGlossaryTerm(term)}
                                  />
                                </div>
                              ))
                            )}
                          </div>
                        ),
                      },
                    ]}
                  />
                </div>

                {/* 右栏：小节阅读 / 修订 / 全书合稿连读 */}
                <div style={{ display: "flex", flexDirection: "column", minHeight: 0, overflow: "hidden" }}>
                  <div className="yp-workshop-reader-bar">
                    <Segmented
                      size="small"
                      value={viewMode}
                      onChange={(val) => {
                        setViewMode(val as "section" | "full");
                        setEditingMarkdown(false);
                      }}
                      options={[
                        { value: "section", label: "当前小节", icon: <FileText size={12} /> },
                        { value: "full", label: `全书连读 (${detail.completed_sections} 节)`, icon: <BookOpen size={12} /> },
                      ]}
                    />

                    {viewMode === "section" && activeSection ? (
                      <Space size={6}>
                        {editingMarkdown ? (
                          <>
                            <Button size="small" onClick={() => setEditingMarkdown(false)}>
                              取消
                            </Button>
                            <Button
                              size="small"
                              type="primary"
                              icon={<Save size={13} />}
                              loading={savingSectionMd}
                              onClick={() => void handleSaveManualMarkdown()}
                            >
                              保存修订
                            </Button>
                          </>
                        ) : (
                          <>
                            <Button
                              size="small"
                              disabled={isProjectBusy}
                              icon={<Edit3 size={13} />}
                              onClick={() => {
                                setDraftMarkdown(activeSection.content_markdown || "");
                                setEditingMarkdown(true);
                              }}
                            >
                              编辑正文
                            </Button>
                            <Button
                              size="small"
                              disabled={isProjectBusy}
                              loading={regeneratingUid === activeSection.section_uid}
                              icon={<RotateCcw size={13} />}
                              onClick={() => void handleRegenerateSection(activeSection)}
                            >
                              重写本节
                            </Button>
                          </>
                        )}
                      </Space>
                    ) : null}
                  </div>

                  <div style={{ flex: 1, overflowY: "auto", padding: "16px 22px" }}>
                    {viewMode === "full" ? (
                      fullBookMarkdown ? (
                        <div className="yp-markdown-body">
                          <ReactMarkdown remarkPlugins={[remarkGfm]}>
                            {sanitizeAssistantMarkdown(fullBookMarkdown)}
                          </ReactMarkdown>
                        </div>
                      ) : (
                        <Empty description="暂无已完成章节，点击上方「开始全书撰写」即可逐节生成" style={{ marginTop: 60 }} />
                      )
                    ) : !activeSection ? (
                      <Empty description="请在左侧选择一个小节查看提纲与正文" style={{ marginTop: 60 }} />
                    ) : (
                      <div>
                        <div style={{ marginBottom: 12 }}>
                          <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>{activeSection.chapter_title}</div>
                          <h2 style={{ margin: "2px 0 8px", fontSize: 18 }}>{activeSection.title}</h2>
                          {activeSection.outline_points.length > 0 ? (
                            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 10 }}>
                              {activeSection.outline_points.map((pt, idx) => (
                                <Tag key={`${idx}-${pt}`} style={{ marginInlineEnd: 0, whiteSpace: "normal" }}>
                                  {idx + 1}. {pt}
                                </Tag>
                              ))}
                            </div>
                          ) : null}
                          {activeSection.error_message ? (
                            <Alert type="error" showIcon message={activeSection.error_message} style={{ marginBottom: 10 }} />
                          ) : null}
                          {activeSection.rolling_summary ? (
                            <Collapse
                              size="small"
                              style={{ marginBottom: 12 }}
                              items={[
                                {
                                  key: "summary",
                                  label: "本节自动提炼的「承上启下滚动记忆摘要」（用于注入下一节上下文）",
                                  children: <div style={{ fontSize: 12.5, lineHeight: 1.6 }}>{activeSection.rolling_summary}</div>,
                                },
                              ]}
                            />
                          ) : null}
                        </div>

                        {editingMarkdown ? (
                          <Input.TextArea
                            rows={20}
                            value={draftMarkdown}
                            onChange={(e) => setDraftMarkdown(e.target.value)}
                            placeholder="支持标准 Markdown 语法（子标题 ###、列表、表格、代码块）"
                            style={{ fontFamily: "var(--yp-font-mono, monospace)", fontSize: 13 }}
                          />
                        ) : activeSection.content_markdown ? (
                          <div className="yp-markdown-body">
                            <ReactMarkdown remarkPlugins={[remarkGfm]}>
                              {sanitizeAssistantMarkdown(activeSection.content_markdown)}
                            </ReactMarkdown>
                          </div>
                        ) : (
                          <Empty
                            description={
                              activeSection.state === "running"
                                ? "AI 主笔正在结合全局术语表与前序滚动记忆撰写本节..."
                                : "本节尚未撰写，可点击「开始全书撰写」或右上角「重写本节」生成正文"
                            }
                            style={{ marginTop: 48 }}
                          />
                        )}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            </>
          )}
        </div>
      </div>

      {/* 新建长文工程弹窗 */}
      <Modal
        title="新建长文工坊工程"
        open={createOpen}
        width={680}
        confirmLoading={createSubmitting}
        onOk={() => void handleCreateSubmit()}
        onCancel={() => setCreateOpen(false)}
        okText="创建工程"
      >
        <div style={{ marginBottom: 12 }}>
          <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)", marginBottom: 6 }}>一键填充场景模板：</div>
          <Space wrap size={6}>
            {PRESET_TEMPLATES.map((tpl) => (
              <Button key={tpl.key} size="small" onClick={() => applyPresetToForm(tpl)}>
                {tpl.label}
              </Button>
            ))}
          </Space>
        </div>

        <Form form={createForm} layout="vertical">
          <Form.Item name="title" label="书名 / 长文标题" rules={[{ required: true, message: "请输入标题" }]}>
            <Input placeholder="例如：《云原生数据平台工程实践：从湖仓一体到实时智能》" />
          </Form.Item>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Form.Item name="doc_type" label="文档类型" initialValue="book">
              <Select options={DOC_TYPE_OPTIONS} />
            </Form.Item>
            <Form.Item name="target_total_words" label="目标总字数（支持 1,500 ~ 1,000,000）" initialValue={30000}>
              <InputNumber min={1500} max={1000000} step={5000} style={{ width: "100%" }} />
            </Form.Item>
          </div>
          <Form.Item
            name="topic_prompt"
            label="创作需求、受众定位与必须覆盖的内容"
            rules={[{ required: true, message: "请输入创作主题要求" }]}
          >
            <Input.TextArea rows={4} placeholder="说明目标读者、核心章节范围、深度要求与案例方向..." />
          </Form.Item>
          <Form.Item name="style_guide" label="统一文风与出版规范（可选）">
            <Input.TextArea rows={2} placeholder="例如：正式出版风格、术语统一、理论结合检查清单与反模式、不编造统计数据" />
          </Form.Item>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Form.Item name="agent_uid" label="绑定主笔 Agent（可选）">
              <Select
                allowClear
                placeholder="默认跟随协调助手"
                options={agents.map((a) => ({ value: a.agent_uid, label: a.name }))}
              />
            </Form.Item>
            <Form.Item name="model_uid" label="指定执行模型（可选）">
              <Select
                allowClear
                placeholder="默认跟随 Agent / 平台默认模型"
                options={enabledChatModels.map((m) => ({ value: m.model_uid, label: m.display_name || m.model_code }))}
              />
            </Form.Item>
          </div>
          <Form.Item name="kb_uids" label="关联参考知识库（可选，每节撰写前自动混合检索注入）">
            <Select
              mode="multiple"
              allowClear
              placeholder="选择需要引用的企业文档知识库"
              options={kbs.map((k) => ({ value: k.kb_uid, label: k.name }))}
            />
          </Form.Item>
          <Space size={20} wrap>
            <Form.Item name="enable_web_search" label="每节联网补充检索" valuePropName="checked" style={{ marginBottom: 0 }}>
              <Switch />
            </Form.Item>
            <Form.Item name="auto_generate_outline" label="创建后自动规划大纲" valuePropName="checked" initialValue={true} style={{ marginBottom: 0 }}>
              <Switch />
            </Form.Item>
            <Form.Item name="auto_start" label="大纲就绪后自动开写" valuePropName="checked" initialValue={false} style={{ marginBottom: 0 }}>
              <Switch />
            </Form.Item>
          </Space>
        </Form>
      </Modal>

      {/* 新增 / 编辑小节大纲弹窗 */}
      <Modal
        title={editingSecObj ? "编辑小节大纲" : "新增章节小节"}
        open={secModalOpen}
        confirmLoading={savingOutline}
        onOk={() => void handleSaveSectionModal()}
        onCancel={() => setSecModalOpen(false)}
      >
        <Form form={secForm} layout="vertical">
          <div style={{ display: "grid", gridTemplateColumns: "110px 1fr", gap: 10 }}>
            <Form.Item name="chapter_index" label="章序号" rules={[{ required: true }]}>
              <InputNumber min={1} max={200} style={{ width: "100%" }} />
            </Form.Item>
            <Form.Item name="chapter_title" label="所属章标题" rules={[{ required: true, message: "请输入章标题" }]}>
              <Input placeholder="例如：第1章 数据战略与平台边界" />
            </Form.Item>
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 140px", gap: 10 }}>
            <Form.Item name="title" label="小节标题" rules={[{ required: true, message: "请输入小节标题" }]}>
              <Input placeholder="例如：1.1 企业数据资产化演进路径" />
            </Form.Item>
            <Form.Item name="target_words" label="目标字数" rules={[{ required: true }]}>
              <InputNumber min={300} max={30000} step={500} style={{ width: "100%" }} />
            </Form.Item>
          </div>
          <Form.Item name="outline_points_text" label="本节核心提纲要点（每行一条）">
            <Input.TextArea rows={4} placeholder="每行填写一条核心要点，撰写时将严格逐点展开..." />
          </Form.Item>
        </Form>
      </Modal>

      <Suspense fallback={null}>
        <ArtifactPreviewDrawer artifact={previewArt} onClose={() => setPreviewArt(null)} />
      </Suspense>
      </div>
    </div>
  );
}
