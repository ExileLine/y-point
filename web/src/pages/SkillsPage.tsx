import {
  Alert,
  App as AntdApp,
  Button,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Pagination,
  Popconfirm,
  Radio,
  Segmented,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Tooltip,
} from "antd";
import {
  Download,
  FileCode,
  FileText,
  FolderOpen,
  FolderUp,
  LayoutGrid,
  List,
  Package,
  Pencil,
  Play,
  Plus,
  Rocket,
  Save,
  SearchCheck,
  Trash2,
  Upload,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { useNavigate } from "react-router-dom";

import {
  ApiError,
  diagnoseSkillMatch,
  downloadSkillFile,
  downloadSkillPackageZip,
  fetchSkillFileBlob,
  getCachedUser,
  request,
  testRunSkillScript,
  updateSkillPackageFile,
  type PaginatedResult,
  type SkillFileContentResult,
  type SkillMatchDiagnoseResult,
  type SkillPackageFileItem,
  type SkillPackagePreviewResult,
  type SkillPackageSummary,
  type SkillScriptTestRunResult,
} from "../api";
import { StatusBadge } from "../components/StatusBadge";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { sanitizeDocxContainer } from "../utils/sanitize";

interface SkillRow {
  skill_uid: string;
  code: string;
  name: string;
  description: string;
  version: string;
  state: string;
  allow_auto_match: boolean;
  scripts_require_approval: boolean;
  is_enabled: boolean;
  has_instructions?: boolean;
  instructions_markdown?: string | null;
  package_uri?: string | null;
  has_package?: boolean;
  package_summary?: SkillPackageSummary;
  package_manifest_json?: SkillPackageFileItem[];
  tags_json: string[];
  is_shared?: boolean;
  can_manage?: boolean;
}

interface PendingUploadPayload {
  kind: "zip" | "folder";
  label: string;
  zipFile?: File;
  folderFiles?: Array<{ file: File; relativePath: string }>;
}

const CATEGORY_LABELS: Record<string, { label: string; color?: string }> = {
  skill_md: { label: "SKILL.md", color: "blue" },
  reference: { label: "references", color: "cyan" },
  script: { label: "scripts", color: "green" },
  asset_schema: { label: "schemas", color: "purple" },
  asset_example: { label: "examples", color: "geekblue" },
  asset_template: { label: "templates", color: "orange" },
  asset: { label: "assets" },
  other: { label: "other" },
};

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(2)} MB`;
}

export default function SkillsPage() {
  const navigate = useNavigate();
  const { message } = AntdApp.useApp();
  const isAdmin = Boolean(getCachedUser()?.is_admin);
  const [skills, setSkills] = useState<SkillRow[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(12);
  const [viewMode, setViewMode] = useState<"card" | "table">("card");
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

  const [skillOpen, setSkillOpen] = useState(false);
  const [editingSkill, setEditingSkill] = useState<SkillRow | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [savingSkill, setSavingSkill] = useState(false);
  const [skillForm] = Form.useForm();

  // 导入技能包状态
  const [importOpen, setImportOpen] = useState(false);
  const [pendingUpload, setPendingUpload] = useState<PendingUploadPayload | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewResult, setPreviewResult] = useState<SkillPackagePreviewResult | null>(null);
  const [importConflictMode, setImportConflictMode] = useState<"fail" | "overwrite">("overwrite");
  const [importCodeOverride, setImportCodeOverride] = useState("");
  const [importNameOverride, setImportNameOverride] = useState("");
  const [importAutoMatch, setImportAutoMatch] = useState(true);
  const [importScriptsApproval, setImportScriptsApproval] = useState(true);
  const [importShared, setImportShared] = useState(false);
  const [importing, setImporting] = useState(false);
  const zipInputRef = useRef<HTMLInputElement | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);

  // 包文件浏览抽屉状态
  const [filesDrawerSkill, setFilesDrawerSkill] = useState<SkillRow | null>(null);
  const [filesManifest, setFilesManifest] = useState<SkillPackageFileItem[]>([]);
  const [loadingManifest, setLoadingManifest] = useState(false);
  const [selectedFilePath, setSelectedFilePath] = useState<string | null>(null);
  const [fileContent, setFileContent] = useState<SkillFileContentResult | null>(null);
  const [loadingFileContent, setLoadingFileContent] = useState(false);
  const [loadingDocxPreview, setLoadingDocxPreview] = useState(false);
  const [docxPreviewError, setDocxPreviewError] = useState(false);
  const docxPreviewRef = useRef<HTMLDivElement | null>(null);
  const [exportingUid, setExportingUid] = useState<string | null>(null);

  // 包内文本在线编辑与脚本试运行状态
  const [editingFile, setEditingFile] = useState(false);
  const [editDraft, setEditDraft] = useState("");
  const [savingFile, setSavingFile] = useState(false);
  const [scriptArgsText, setScriptArgsText] = useState("{}");
  const [scriptCliText, setScriptCliText] = useState("");
  const [runningScript, setRunningScript] = useState(false);
  const [scriptRunResult, setScriptRunResult] = useState<SkillScriptTestRunResult | null>(null);

  // 自动匹配诊断弹窗状态
  const [diagnoseOpen, setDiagnoseOpen] = useState(false);
  const [diagnoseInput, setDiagnoseInput] = useState("");
  const [diagnosing, setDiagnosing] = useState(false);
  const [diagnoseResult, setDiagnoseResult] = useState<SkillMatchDiagnoseResult | null>(null);

  const isDocxBinaryFile = Boolean(fileContent?.is_binary && fileContent.path.toLowerCase().endsWith(".docx"));

  useEffect(() => {
    if (!filesDrawerSkill || !fileContent || !isDocxBinaryFile) {
      setLoadingDocxPreview(false);
      setDocxPreviewError(false);
      return;
    }
    let cancelled = false;
    setLoadingDocxPreview(true);
    setDocxPreviewError(false);
    void (async () => {
      try {
        const { blob } = await fetchSkillFileBlob(filesDrawerSkill.skill_uid, fileContent.path);
        if (cancelled) return;
        const container = docxPreviewRef.current;
        if (!container) return;
        container.innerHTML = "";
        const { renderAsync } = await import("docx-preview");
        if (cancelled) return;
        await renderAsync(blob, container, undefined, {
          inWrapper: true,
          ignoreWidth: false,
          ignoreHeight: false,
          breakPages: true,
          useBase64URL: true,
          renderAltChunks: false,
        });
        if (!cancelled) {
          sanitizeDocxContainer(container);
        }
      } catch {
        if (!cancelled) {
          setDocxPreviewError(true);
        }
      } finally {
        if (!cancelled) {
          setLoadingDocxPreview(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [filesDrawerSkill, fileContent, isDocxBinaryFile]);

  const loadSkills = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      params.set("page", String(page));
      params.set("page_size", String(pageSize));
      if (appliedQuery) {
        params.set("q", appliedQuery);
      }
      const res = await request<PaginatedResult<SkillRow>>(`/api/v1/skills?${params.toString()}`);
      if (res.items.length === 0 && res.total > 0 && page > 1) {
        setPage(Math.max(1, Math.ceil(res.total / pageSize)));
        return;
      }
      setSkills(res.items);
      setTotal(res.total);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载技能列表失败");
    } finally {
      setLoading(false);
    }
  }, [appliedQuery, message, page, pageSize]);

  useEffect(() => {
    void loadSkills();
  }, [loadSkills]);

  const openCreateSkillModal = () => {
    setEditingSkill(null);
    setLoadingDetail(false);
    skillForm.resetFields();
    skillForm.setFieldsValue({
      version: "1.0.0",
      tags_json: [],
      allow_auto_match: true,
      scripts_require_approval: true,
      is_enabled: true,
      is_shared: false,
    });
    setSkillOpen(true);
  };

  const openEditSkillModal = async (row: SkillRow) => {
    setEditingSkill(row);
    skillForm.resetFields();
    skillForm.setFieldsValue({
      name: row.name,
      code: row.code,
      description: row.description,
      version: row.version || "1.0.0",
      instructions_markdown: row.instructions_markdown || "",
      tags_json: row.tags_json || [],
      allow_auto_match: row.allow_auto_match ?? true,
      scripts_require_approval: row.scripts_require_approval ?? true,
      is_enabled: row.is_enabled,
      is_shared: Boolean(row.is_shared),
    });
    setSkillOpen(true);
    setLoadingDetail(true);
    try {
      const detail = await request<SkillRow>(`/api/v1/skills/${row.skill_uid}`);
      skillForm.setFieldsValue({
        instructions_markdown: detail.instructions_markdown || "",
        scripts_require_approval: detail.scripts_require_approval ?? true,
      });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载技能完整指令失败");
    } finally {
      setLoadingDetail(false);
    }
  };

  const handleSaveSkill = async () => {
    const values = await skillForm.validateFields();
    setSavingSkill(true);
    try {
      const common: Record<string, unknown> = {
        name: String(values.name || "").trim(),
        description: String(values.description || "").trim(),
        version: String(values.version || "1.0.0").trim(),
        instructions_markdown: String(values.instructions_markdown || "").trim() || null,
        tags_json: Array.isArray(values.tags_json) ? values.tags_json : [],
        allow_auto_match: Boolean(values.allow_auto_match),
        scripts_require_approval: Boolean(values.scripts_require_approval),
        is_enabled: Boolean(values.is_enabled),
      };
      if (isAdmin) {
        common.is_shared = Boolean(values.is_shared);
      }
      if (editingSkill) {
        await request(`/api/v1/skills/${editingSkill.skill_uid}`, {
          method: "PUT",
          body: JSON.stringify(common),
        });
        message.success("已更新技能");
      } else {
        await request("/api/v1/skills", {
          method: "POST",
          body: JSON.stringify({
            ...common,
            code: String(values.code || "").trim(),
          }),
        });
        message.success("已注册技能");
      }
      setSkillOpen(false);
      setEditingSkill(null);
      await loadSkills();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存技能失败");
    } finally {
      setSavingSkill(false);
    }
  };

  const handleDeleteSkill = async (skillUid: string) => {
    try {
      await request(`/api/v1/skills/${skillUid}`, { method: "DELETE" });
      message.success("已删除技能");
      await loadSkills();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除技能失败");
    }
  };

  // --- 标准技能包导入 ---
  const buildUploadFormData = (payload: PendingUploadPayload): FormData => {
    const form = new FormData();
    if (payload.kind === "zip" && payload.zipFile) {
      form.append("file", payload.zipFile);
    } else if (payload.kind === "folder" && payload.folderFiles) {
      for (const entry of payload.folderFiles) {
        form.append("files", entry.file);
        form.append("relative_paths", entry.relativePath);
      }
    }
    return form;
  };

  const runPreviewUpload = async (payload: PendingUploadPayload) => {
    setPendingUpload(payload);
    setPreviewResult(null);
    setPreviewLoading(true);
    try {
      const res = await request<SkillPackagePreviewResult>("/api/v1/skills/import/preview", {
        method: "POST",
        body: buildUploadFormData(payload),
      });
      setPreviewResult(res);
      setImportCodeOverride(res.metadata.code);
      setImportNameOverride(res.metadata.name);
      setImportConflictMode(res.conflict_exists ? "overwrite" : "fail");
      setImportScriptsApproval(true);
    } catch (err) {
      setPendingUpload(null);
      message.error(err instanceof ApiError ? err.message : "解析技能包失败");
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleZipChange = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    void runPreviewUpload({ kind: "zip", label: file.name, zipFile: file });
  };

  const handleFolderChange = (e: ChangeEvent<HTMLInputElement>) => {
    const fileList = Array.from(e.target.files || []);
    e.target.value = "";
    if (fileList.length === 0) return;
    const entries = fileList
      .map((f) => {
        const rel = (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name;
        return { file: f, relativePath: rel };
      })
      .filter((x) => !x.relativePath.includes("/.git/") && !x.relativePath.endsWith(".DS_Store"));
    const rootName = entries[0]?.relativePath.split("/")[0] || "本地目录";
    void runPreviewUpload({
      kind: "folder",
      label: `${rootName} (${entries.length} 个文件)`,
      folderFiles: entries,
    });
  };

  const openImportModal = () => {
    setPendingUpload(null);
    setPreviewResult(null);
    setImportCodeOverride("");
    setImportNameOverride("");
    setImportAutoMatch(true);
    setImportScriptsApproval(true);
    setImportShared(false);
    setImportOpen(true);
  };

  const handleConfirmImport = async () => {
    if (!pendingUpload || !previewResult) {
      message.warning("请先选择 .zip 技能包或本地技能文件夹");
      return;
    }
    setImporting(true);
    try {
      const form = buildUploadFormData(pendingUpload);
      form.append("on_conflict", importConflictMode);
      if (importCodeOverride.trim()) form.append("code_override", importCodeOverride.trim());
      if (importNameOverride.trim()) form.append("name_override", importNameOverride.trim());
      form.append("allow_auto_match", String(importAutoMatch));
      form.append("scripts_require_approval", String(importScriptsApproval));
      if (isAdmin) {
        form.append("is_shared", String(importShared));
      }

      await request<SkillRow>("/api/v1/skills/import", {
        method: "POST",
        body: form,
      });
      message.success("技能包导入成功");
      setImportOpen(false);
      await loadSkills();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "导入技能包失败");
    } finally {
      setImporting(false);
    }
  };

  // --- 标准导出 .zip ---
  const handleExportSkill = async (row: SkillRow) => {
    setExportingUid(row.skill_uid);
    try {
      await downloadSkillPackageZip(row.skill_uid, `${row.code}-${row.version || "1.0.0"}.zip`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "导出技能包失败");
    } finally {
      setExportingUid(null);
    }
  };

  // --- 包文件浏览抽屉 ---
  const loadSkillFilePreview = useCallback(
    async (skillUid: string, relPath: string) => {
      setSelectedFilePath(relPath);
      setEditingFile(false);
      setScriptRunResult(null);
      setLoadingFileContent(true);
      try {
        const res = await request<SkillFileContentResult>(
          `/api/v1/skills/${skillUid}/files/content?path=${encodeURIComponent(relPath)}`,
        );
        setFileContent(res);
        setEditDraft(res.content || "");
      } catch (err) {
        setFileContent(null);
        message.error(err instanceof ApiError ? err.message : "读取文件内容失败");
      } finally {
        setLoadingFileContent(false);
      }
    },
    [message],
  );

  const handleSaveEditedFile = async () => {
    if (!filesDrawerSkill || !fileContent) return;
    setSavingFile(true);
    try {
      const saved = await updateSkillPackageFile(filesDrawerSkill.skill_uid, fileContent.path, editDraft);
      setFileContent(saved.file);
      setFilesManifest(saved.manifest || filesManifest);
      setEditingFile(false);
      message.success(`已保存 ${fileContent.path}`);
      if (fileContent.path === "SKILL.md") {
        void loadSkills();
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存文件失败");
    } finally {
      setSavingFile(false);
    }
  };

  const handleTestRunScript = async () => {
    if (!filesDrawerSkill || !fileContent) return;
    let parsedArgs: Record<string, unknown> = {};
    const rawArgs = scriptArgsText.trim();
    if (rawArgs) {
      try {
        const loaded = JSON.parse(rawArgs);
        if (!loaded || typeof loaded !== "object" || Array.isArray(loaded)) {
          message.warning("脚本入参 arguments 必须为合法 JSON 对象，例如 {}");
          return;
        }
        parsedArgs = loaded as Record<string, unknown>;
      } catch {
        message.warning("脚本入参 JSON 解析失败，请检查格式");
        return;
      }
    }
    const cliArgs = scriptCliText.trim() ? scriptCliText.trim().split(/\s+/).filter(Boolean) : undefined;
    setRunningScript(true);
    setScriptRunResult(null);
    try {
      const res = await testRunSkillScript(filesDrawerSkill.skill_uid, {
        script_path: fileContent.path,
        arguments: parsedArgs,
        cli_args: cliArgs,
        timeout_seconds: 30,
      });
      setScriptRunResult(res);
      if (res.ok) {
        message.success(`脚本试运行成功（${res.duration_ms}ms）`);
      } else {
        message.warning(`脚本退出码 ${res.exit_code}，请查看下方输出`);
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "脚本试运行失败");
    } finally {
      setRunningScript(false);
    }
  };

  const handleRunDiagnose = async () => {
    const q = diagnoseInput.trim();
    if (!q) {
      message.warning("请输入一条模拟用户提问");
      return;
    }
    setDiagnosing(true);
    try {
      const res = await diagnoseSkillMatch(q, 5);
      setDiagnoseResult(res);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "匹配诊断失败");
    } finally {
      setDiagnosing(false);
    }
  };

  const openFilesDrawer = async (row: SkillRow) => {
    setFilesDrawerSkill(row);
    setFilesManifest([]);
    setSelectedFilePath(null);
    setFileContent(null);
    setLoadingManifest(true);
    try {
      const detail = await request<SkillRow>(`/api/v1/skills/${row.skill_uid}`);
      const manifest = detail.package_manifest_json || [];
      setFilesManifest(manifest);
      if (manifest.length > 0) {
        const defaultItem = manifest.find((m) => m.path === "SKILL.md") || manifest[0];
        void loadSkillFilePreview(row.skill_uid, defaultItem.path);
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载技能包文件清单失败");
    } finally {
      setLoadingManifest(false);
    }
  };

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">技能 Skills</h1>
            <p className="yp-page-subtitle">
              管理标准 Agent Skills（支持 SKILL.md + references / scripts / assets 导入导出，按需披露与沙箱脚本执行）。
            </p>
          </div>
          <Space wrap>
            <Button
              icon={<SearchCheck size={14} />}
              onClick={() => {
                setDiagnoseResult(null);
                setDiagnoseOpen(true);
              }}
            >
              匹配诊断
            </Button>
            <Button icon={<Upload size={14} />} onClick={openImportModal}>
              导入技能包
            </Button>
            <Button type="primary" icon={<Plus size={14} />} onClick={openCreateSkillModal}>
              新增技能
            </Button>
          </Space>
        </div>

        <div className="yp-panel">
          <div style={{ marginBottom: 16, display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <Input.Search
              allowClear
              placeholder="搜索技能名称、编码或说明"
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
            ) : skills.length === 0 ? (
              <Empty description="暂无匹配的技能" style={{ padding: "40px 0" }} />
            ) : (
              <>
                <div className="yp-agent-grid">
                  {skills.map((r) => {
                    const summary = r.package_summary;
                    const hasScripts = Boolean(summary && summary.scripts > 0);
                    const scriptPolicyLabel = hasScripts
                      ? r.scripts_require_approval
                        ? "需审批"
                        : "直接执行"
                      : "纯指令";
                    const scriptPolicyClass = hasScripts
                      ? r.scripts_require_approval
                        ? "is-warning"
                        : "is-success"
                      : "is-muted";
                    const bundleLabel =
                      r.has_package && summary
                        ? `${summary.scripts} 脚本 / ${summary.references} 参考 / ${summary.assets} 资产`
                        : "纯 Markdown 指令";
                    const tags = r.tags_json || [];
                    const visibleTags = tags.slice(0, 3);
                    const extraTags = tags.slice(3);

                    return (
                      <div key={r.skill_uid} className="yp-agent-card yp-kb-card">
                        <div className="yp-kb-card-head">
                          <div className="yp-kb-card-identity">
                            <span className="yp-agent-card-icon">
                              <Package size={16} />
                            </span>
                            <div className="yp-kb-card-titles">
                              <Tooltip title={r.name}>
                                <div className="yp-kb-card-name">{r.name}</div>
                              </Tooltip>
                              <Tooltip title={r.code}>
                                <div className="yp-kb-card-code yp-mono">
                                  {r.code}
                                  {r.is_shared ? " · 团队共享" : ""}
                                </div>
                              </Tooltip>
                            </div>
                          </div>
                          <StatusBadge value={r.is_enabled ? "active" : "disabled"} />
                        </div>

                        <div
                          className={`yp-agent-card-desc${r.description ? "" : " yp-kb-card-desc-empty"}`}
                          title={r.description || "暂未填写说明"}
                        >
                          {r.description || "暂未填写说明"}
                        </div>

                        <div className="yp-kb-card-specs">
                          <div className="yp-kb-spec-grid">
                            <div className="yp-kb-spec-item">
                              <span className="yp-kb-spec-label">对话匹配</span>
                              <span className={`yp-kb-spec-value ${r.allow_auto_match ? "is-brand" : "is-muted"}`}>
                                {r.allow_auto_match ? "自动匹配" : "仅手动"}
                              </span>
                            </div>
                            <div className="yp-kb-spec-item">
                              <span className="yp-kb-spec-label">版本</span>
                              <span className="yp-kb-spec-value yp-mono">v{r.version || "1.0.0"}</span>
                            </div>
                            <div className="yp-kb-spec-item">
                              <span className="yp-kb-spec-label">脚本策略</span>
                              <span className={`yp-kb-spec-value ${scriptPolicyClass}`}>{scriptPolicyLabel}</span>
                            </div>
                          </div>

                          <div className="yp-kb-spec-model">
                            <span className="yp-kb-spec-label" style={{ flexShrink: 0 }}>
                              技能包
                            </span>
                            <Tooltip title={bundleLabel}>
                              <span
                                className={`yp-kb-spec-model-value${r.has_package && summary ? " yp-mono is-vector" : ""}`}
                              >
                                {bundleLabel}
                              </span>
                            </Tooltip>
                          </div>
                        </div>

                        <div className="yp-skill-card-tags">
                          {visibleTags.length > 0 ? (
                            <>
                              {visibleTags.map((t) => (
                                <Tag key={t} style={{ marginInlineEnd: 0 }}>
                                  {t}
                                </Tag>
                              ))}
                              {extraTags.length > 0 ? (
                                <Tooltip title={extraTags.join("、")}>
                                  <Tag style={{ marginInlineEnd: 0 }}>+{extraTags.length}</Tag>
                                </Tooltip>
                              ) : null}
                            </>
                          ) : (
                            <span className="yp-skill-card-tags-empty">未设置领域标签</span>
                          )}
                        </div>

                        <div className="yp-agent-card-footer">
                          {r.has_package ? (
                            <Button
                              size="small"
                              className="yp-card-primary-btn"
                              icon={<FolderOpen size={13} />}
                              onClick={() => void openFilesDrawer(r)}
                            >
                              查看文件
                            </Button>
                          ) : r.can_manage !== false ? (
                            <Button
                              size="small"
                              className="yp-card-primary-btn"
                              icon={<Pencil size={13} />}
                              onClick={() => void openEditSkillModal(r)}
                            >
                              编辑技能
                            </Button>
                          ) : (
                            <Button
                              size="small"
                              className="yp-card-primary-btn"
                              icon={<Download size={13} />}
                              loading={exportingUid === r.skill_uid}
                              onClick={() => void handleExportSkill(r)}
                            >
                              导出技能包
                            </Button>
                          )}
                          <div className="yp-card-icon-actions">
                            <Tooltip title="发布为业务轻应用">
                              <Button
                                type="text"
                                size="small"
                                className="yp-card-icon-btn"
                                aria-label="发布为业务轻应用"
                                icon={<Rocket size={14} />}
                                onClick={() => navigate(`/apps?publish_skill=${encodeURIComponent(r.skill_uid)}`)}
                              />
                            </Tooltip>
                            {r.has_package || r.can_manage !== false ? (
                              <Tooltip title="导出技能包">
                                <Button
                                  type="text"
                                  size="small"
                                  className="yp-card-icon-btn"
                                  aria-label="导出技能包"
                                  icon={<Download size={14} />}
                                  loading={exportingUid === r.skill_uid}
                                  onClick={() => void handleExportSkill(r)}
                                />
                              </Tooltip>
                            ) : null}
                            {r.can_manage !== false && r.has_package ? (
                              <Tooltip title="编辑技能">
                                <Button
                                  type="text"
                                  size="small"
                                  className="yp-card-icon-btn"
                                  aria-label="编辑技能"
                                  icon={<Pencil size={14} />}
                                  onClick={() => void openEditSkillModal(r)}
                                />
                              </Tooltip>
                            ) : null}
                            {r.can_manage !== false ? (
                              <Tooltip title="删除技能">
                                <Popconfirm title={`确定删除技能「${r.name}」吗？`} onConfirm={() => void handleDeleteSkill(r.skill_uid)}>
                                  <Button
                                    type="text"
                                    danger
                                    size="small"
                                    className="yp-card-icon-btn"
                                    aria-label="删除技能"
                                    icon={<Trash2 size={14} />}
                                  />
                                </Popconfirm>
                              </Tooltip>
                            ) : (
                              <Tag style={{ marginInlineEnd: 0 }}>只读</Tag>
                            )}
                          </div>
                        </div>
                      </div>
                    );
                  })}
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
            <Table<SkillRow>
              rowKey="skill_uid"
              loading={loading}
              dataSource={skills}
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
                  width: 310,
                  render: (_v, r) => {
                    const summary = r.package_summary;
                    return (
                      <div
                        style={{
                          display: "flex",
                          flexDirection: "column",
                          alignItems: "flex-start",
                          gap: 6,
                          minWidth: 240,
                        }}
                      >
                        <Space size={6} wrap>
                          {r.allow_auto_match ? (
                            <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                              自动匹配
                            </Tag>
                          ) : (
                            <Tag style={{ marginInlineEnd: 0 }}>仅手动</Tag>
                          )}
                          {r.is_shared ? (
                            <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
                              团队共享
                            </Tag>
                          ) : null}
                        </Space>
                        <div className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)", lineHeight: 1.4 }}>
                          {r.code}
                        </div>
                        <div style={{ fontSize: 14, fontWeight: 600, color: "var(--yp-color-text)", lineHeight: 1.45 }}>
                          {r.name}
                        </div>
                        {r.has_package && summary ? (
                          <Space size={6} wrap>
                            <Tag color="geekblue" style={{ marginInlineEnd: 0 }}>
                              技能包 · {summary.scripts} 脚本 / {summary.references} 参考 / {summary.assets} 资产
                            </Tag>
                            {summary.scripts > 0 && r.scripts_require_approval ? (
                              <Tag color="orange" style={{ marginInlineEnd: 0 }}>
                                脚本需审批
                              </Tag>
                            ) : null}
                          </Space>
                        ) : null}
                        {r.tags_json?.length ? (
                          <Space size={4} wrap>
                            {r.tags_json.map((t) => (
                              <Tag key={t} style={{ marginInlineEnd: 0 }}>
                                {t}
                              </Tag>
                            ))}
                          </Space>
                        ) : null}
                      </div>
                    );
                  },
                },
                {
                  title: "说明",
                  dataIndex: "description",
                  render: (v: string) => (
                    <Tooltip title={v || "暂未填写说明"}>
                      <div className={`yp-skill-table-desc${v ? "" : " yp-kb-card-desc-empty"}`}>
                        {v || "暂未填写说明"}
                      </div>
                    </Tooltip>
                  ),
                },
                {
                  title: "版本",
                  dataIndex: "version",
                  width: 96,
                  render: (v: string) => <span className="yp-mono">v{v || "1.0.0"}</span>,
                },
                {
                  title: "状态",
                  dataIndex: "is_enabled",
                  width: 96,
                  render: (v: boolean) => <StatusBadge value={v ? "active" : "disabled"} />,
                },
                {
                  title: "操作",
                  key: "actions",
                  width: 248,
                  render: (_v, r) => (
                    <div className="yp-table-actions">
                      {r.has_package ? (
                        <Button
                          type="text"
                          size="small"
                          className="yp-action-primary"
                          icon={<FolderOpen size={13} />}
                          onClick={() => void openFilesDrawer(r)}
                        >
                          文件
                        </Button>
                      ) : null}
                      <Button
                        type="text"
                        size="small"
                        className="yp-action-secondary"
                        icon={<Download size={13} />}
                        loading={exportingUid === r.skill_uid}
                        onClick={() => void handleExportSkill(r)}
                      >
                        导出
                      </Button>
                      {r.can_manage !== false ? (
                        <>
                          <Button
                            type="text"
                            size="small"
                            className={r.has_package ? "yp-action-secondary" : "yp-action-primary"}
                            icon={<Pencil size={13} />}
                            onClick={() => void openEditSkillModal(r)}
                          >
                            编辑
                          </Button>
                          <span className="yp-table-action-divider" aria-hidden="true" />
                          <Popconfirm title={`确定删除技能「${r.name}」吗？`} onConfirm={() => void handleDeleteSkill(r.skill_uid)}>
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
          )}
        </div>

        {/* 新增 / 编辑技能弹窗 */}
        <Modal
          title={editingSkill ? "编辑技能" : "新增技能"}
          open={skillOpen}
          confirmLoading={savingSkill}
          okButtonProps={{ disabled: loadingDetail }}
          onOk={handleSaveSkill}
          onCancel={() => {
            setSkillOpen(false);
            setEditingSkill(null);
          }}
          width={620}
        >
          <Spin spinning={loadingDetail}>
            <Form form={skillForm} layout="vertical">
              <Form.Item label="技能名称" name="name" rules={[{ required: true, message: "请输入技能名称" }]}>
                <Input placeholder="例如：SQL 慢查询审计规范" />
              </Form.Item>
              <Form.Item label="唯一编码" name="code" rules={[{ required: !editingSkill, message: "请输入技能编码" }]}>
                <Input placeholder="例如：sql_audit_skill" disabled={Boolean(editingSkill)} />
              </Form.Item>
              <Form.Item label="简介说明" name="description">
                <Input placeholder="简要说明该技能适用场景（有助于对话自动匹配）" />
              </Form.Item>
              <Form.Item label="领域标签（可选，提升自动匹配精准度）" name="tags_json">
                <Select mode="tags" tokenSeparators={[",", "，", " "]} placeholder="输入标签后回车，如：SQL、慢查询、代码审查" />
              </Form.Item>
              <Form.Item label="技能指令正文（Markdown）" name="instructions_markdown" rules={[{ required: true, message: "请输入技能指令内容" }]}>
                <Input.TextArea rows={6} placeholder="例如：1. 先检查执行计划是否走索引；2. 给出可落地的复合索引建议..." />
              </Form.Item>
              <Space size={16} wrap>
                <Form.Item label="版本" name="version">
                  <Input style={{ width: 120 }} />
                </Form.Item>
                <Form.Item
                  label="允许对话自动匹配"
                  name="allow_auto_match"
                  valuePropName="checked"
                  tooltip="开启后对话将按用户消息自动召回该技能进入按需候选目录，由模型自主决定是否调用 load_skill；关闭后仅手动勾选或 Agent 绑定时生效"
                >
                  <Switch />
                </Form.Item>
                {editingSkill?.package_summary && editingSkill.package_summary.scripts > 0 ? (
                  <Form.Item
                    label="执行包内脚本需审批"
                    name="scripts_require_approval"
                    valuePropName="checked"
                    tooltip="开启后模型调用 run_skill_script 执行该技能包 scripts/ 下脚本前需人工批准"
                  >
                    <Switch />
                  </Form.Item>
                ) : null}
                <Form.Item label="启用" name="is_enabled" valuePropName="checked">
                  <Switch />
                </Form.Item>
                {isAdmin ? (
                  <Form.Item
                    label="团队共享"
                    name="is_shared"
                    valuePropName="checked"
                    tooltip="开启后全体团队成员可在对话自动匹配、Agent 绑定与浏览导出中只读使用该技能"
                  >
                    <Switch />
                  </Form.Item>
                ) : null}
              </Space>
            </Form>
          </Spin>
        </Modal>

        {/* 导入标准技能包弹窗 */}
        <Modal
          title="导入标准技能包（Agent Skills）"
          open={importOpen}
          confirmLoading={importing}
          okText="确认导入"
          okButtonProps={{ disabled: !previewResult || previewLoading }}
          onOk={handleConfirmImport}
          onCancel={() => setImportOpen(false)}
          width={680}
        >
          <input ref={zipInputRef} type="file" accept=".zip" style={{ display: "none" }} onChange={handleZipChange} />
          <input
            ref={folderInputRef}
            type="file"
            multiple
            style={{ display: "none" }}
            {...({ webkitdirectory: "", directory: "" } as Record<string, string>)}
            onChange={handleFolderChange}
          />

          <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <div
              style={{
                border: "1px dashed var(--yp-color-border-strong)",
                borderRadius: "var(--yp-radius-md)",
                padding: 16,
                background: "var(--yp-color-surface-muted)",
                display: "flex",
                flexDirection: "column",
                gap: 10,
                alignItems: "center",
                textAlign: "center",
              }}
            >
              <Package size={24} style={{ color: "var(--yp-color-brand)" }} />
              <div style={{ fontSize: 13, fontWeight: 500 }}>
                支持标准 <span className="yp-mono">SKILL.md + references/ + scripts/ + assets/</span> 目录结构
              </div>
              <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                自动解析 SKILL.md YAML Frontmatter，严防路径穿越与符号链接，单包最大 30 MB
              </div>
              <Space size={10} wrap>
                <Button icon={<Upload size={14} />} onClick={() => zipInputRef.current?.click()}>
                  选择 .zip 技能包
                </Button>
                <Button icon={<FolderUp size={14} />} onClick={() => folderInputRef.current?.click()}>
                  选择本地技能文件夹
                </Button>
              </Space>
              {pendingUpload ? (
                <div className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>
                  已选择：{pendingUpload.label}
                </div>
              ) : null}
            </div>

            <Spin spinning={previewLoading} tip="正在解析技能包...">
              {previewResult ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  {previewResult.conflict_exists ? (
                    <Alert
                      type="warning"
                      showIcon
                      message={`检测到同名编码「${previewResult.metadata.code}」（已有技能：${previewResult.existing_skill_name || previewResult.existing_skill_uid}）`}
                      description={
                        <Radio.Group
                          size="small"
                          value={importConflictMode}
                          onChange={(e) => setImportConflictMode(e.target.value as "fail" | "overwrite")}
                          style={{ marginTop: 6 }}
                        >
                          <Radio value="overwrite">覆盖更新现有技能与包文件</Radio>
                          <Radio value="fail">阻止覆盖（可修改下方编码另存为新技能）</Radio>
                        </Radio.Group>
                      }
                    />
                  ) : null}

                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns: "1fr 1fr",
                      gap: 10,
                    }}
                  >
                    <div>
                      <div style={{ fontSize: 12, color: "var(--yp-color-text-secondary)", marginBottom: 4 }}>技能名称</div>
                      <Input value={importNameOverride} onChange={(e) => setImportNameOverride(e.target.value)} />
                    </div>
                    <div>
                      <div style={{ fontSize: 12, color: "var(--yp-color-text-secondary)", marginBottom: 4 }}>唯一编码</div>
                      <Input value={importCodeOverride} onChange={(e) => setImportCodeOverride(e.target.value)} />
                    </div>
                  </div>

                  <Space size={8} wrap>
                    <Tag color="blue">版本 {previewResult.metadata.version}</Tag>
                    <Tag>共 {previewResult.summary.total_files} 个文件 ({formatBytes(previewResult.summary.total_bytes)})</Tag>
                    <Tag color="green">{previewResult.summary.scripts} 个脚本</Tag>
                    <Tag color="cyan">{previewResult.summary.references} 个参考文档</Tag>
                    <Tag color="purple">{previewResult.summary.assets} 个资产文件</Tag>
                  </Space>

                  {previewResult.dependencies && previewResult.dependencies.items.length > 0 ? (
                    <div
                      style={{
                        border: "1px solid var(--yp-color-border)",
                        borderRadius: "var(--yp-radius-sm)",
                        padding: 10,
                        background: "var(--yp-color-surface-muted)",
                        display: "flex",
                        flexDirection: "column",
                        gap: 8,
                      }}
                    >
                      <div style={{ fontSize: 12, fontWeight: 500 }}>
                        Python 依赖健康检查（检测自 requirements.txt / scripts/*.py）
                      </div>
                      <Space size={[6, 6]} wrap>
                        {previewResult.dependencies.items.map((dep) => {
                          const ok =
                            previewResult.dependencies?.sandbox_mode === "opensandbox"
                              ? dep.installed_in_sandbox_image
                              : dep.installed_in_host;
                          return (
                            <Tooltip
                              key={dep.package}
                              title={`来源：${dep.source} ｜ 宿主机：${dep.installed_in_host ? "已安装" : "缺失"} ｜ 预制镜像 yp-sandbox-py:3.12：${dep.installed_in_sandbox_image ? "已预装" : "未预装"}`}
                            >
                              <Tag color={ok ? "success" : "warning"} style={{ marginInlineEnd: 0 }}>
                                {dep.package}
                                {dep.specifier || ""}
                                {ok ? " ✓" : " 缺失"}
                              </Tag>
                            </Tooltip>
                          );
                        })}
                      </Space>
                      {previewResult.dependencies.recommend_switch_to_prebuilt_image ? (
                        <Alert
                          type="warning"
                          showIcon
                          message="当前 OpenSandbox 默认镜像为 python:3.12-slim（不含第三方库）"
                          description="建议切换 OPENSANDBOX_DEFAULT_IMAGE=yp-sandbox-py:3.12 或在沙箱治理页预热业务分析镜像，避免技能脚本报 ModuleNotFoundError。"
                        />
                      ) : previewResult.dependencies.missing_in_host.length > 0 &&
                        previewResult.dependencies.sandbox_mode !== "opensandbox" ? (
                        <Alert
                          type="warning"
                          showIcon
                          message={`当前本地沙箱缺少依赖：${previewResult.dependencies.missing_in_host.join("、")}`}
                          description="请在运行环境中安装上述依赖包，或启用预制镜像 OpenSandbox 后再执行技能脚本。"
                        />
                      ) : null}
                    </div>
                  ) : null}

                  <div
                    style={{
                      maxHeight: 170,
                      overflowY: "auto",
                      border: "1px solid var(--yp-color-border)",
                      borderRadius: "var(--yp-radius-sm)",
                      padding: 8,
                      display: "flex",
                      flexDirection: "column",
                      gap: 4,
                    }}
                  >
                    {previewResult.manifest.map((f) => {
                      const catMeta = CATEGORY_LABELS[f.category] || { label: f.category };
                      return (
                        <div
                          key={f.path}
                          style={{
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "space-between",
                            fontSize: 12,
                            gap: 8,
                          }}
                        >
                          <Space size={6} style={{ minWidth: 0 }}>
                            <Tag color={catMeta.color} style={{ marginInlineEnd: 0 }}>
                              {catMeta.label}
                            </Tag>
                            <span className="yp-mono">{f.path}</span>
                          </Space>
                          <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)", flexShrink: 0 }}>
                            {formatBytes(f.size_bytes)}
                          </span>
                        </div>
                      );
                    })}
                  </div>

                  <Space size={20} wrap>
                    <Space size={8}>
                      <Switch checked={importAutoMatch} onChange={setImportAutoMatch} />
                      <span style={{ fontSize: 13 }}>允许对话自动匹配</span>
                    </Space>
                    {previewResult.has_scripts ? (
                      <Space size={8}>
                        <Switch checked={importScriptsApproval} onChange={setImportScriptsApproval} />
                        <span style={{ fontSize: 13 }}>执行 scripts/ 脚本默认需人工审批</span>
                      </Space>
                    ) : null}
                    {isAdmin ? (
                      <Space size={8}>
                        <Switch checked={importShared} onChange={setImportShared} />
                        <span style={{ fontSize: 13 }}>设为团队共享</span>
                      </Space>
                    ) : null}
                  </Space>
                </div>
              ) : null}
            </Spin>
          </div>
        </Modal>

        {/* 包内文件浏览抽屉 */}
        <Drawer
          title={filesDrawerSkill ? `技能包文件 · ${filesDrawerSkill.name} (${filesDrawerSkill.code})` : "技能包文件"}
          open={Boolean(filesDrawerSkill)}
          onClose={() => {
            setFilesDrawerSkill(null);
            setSelectedFilePath(null);
            setFileContent(null);
          }}
          width={820}
          extra={
            filesDrawerSkill ? (
              <Button
                size="small"
                icon={<Download size={13} />}
                loading={exportingUid === filesDrawerSkill.skill_uid}
                onClick={() => void handleExportSkill(filesDrawerSkill)}
              >
                导出标准 .zip
              </Button>
            ) : null
          }
        >
          <Spin spinning={loadingManifest}>
            {filesManifest.length === 0 ? (
              <Empty description="暂无技能包文件" image={Empty.PRESENTED_IMAGE_SIMPLE} />
            ) : (
              <div style={{ display: "grid", gridTemplateColumns: "250px 1fr", gap: 14, minHeight: 460 }}>
                <div
                  style={{
                    borderRight: "1px solid var(--yp-color-border-subtle)",
                    paddingRight: 10,
                    display: "flex",
                    flexDirection: "column",
                    gap: 4,
                    maxHeight: "72vh",
                    overflowY: "auto",
                  }}
                >
                  {filesManifest.map((item) => {
                    const active = selectedFilePath === item.path;
                    const catMeta = CATEGORY_LABELS[item.category] || { label: item.category };
                    return (
                      <button
                        key={item.path}
                        type="button"
                        onClick={() => filesDrawerSkill && void loadSkillFilePreview(filesDrawerSkill.skill_uid, item.path)}
                        style={{
                          display: "flex",
                          flexDirection: "column",
                          alignItems: "flex-start",
                          gap: 2,
                          padding: "7px 8px",
                          borderRadius: "var(--yp-radius-sm)",
                          border: active ? "1px solid var(--yp-color-chat-user-border)" : "1px solid transparent",
                          background: active ? "var(--yp-color-brand-soft)" : "transparent",
                          color: active ? "var(--yp-color-brand)" : "var(--yp-color-text)",
                          cursor: "pointer",
                          textAlign: "left",
                          width: "100%",
                        }}
                      >
                        <Space size={6}>
                          {item.category === "script" ? <FileCode size={13} /> : <FileText size={13} />}
                          <span className="yp-mono" style={{ fontSize: 12, wordBreak: "break-all" }}>
                            {item.path}
                          </span>
                        </Space>
                        <Space size={6}>
                          <Tag color={catMeta.color} style={{ marginInlineEnd: 0, fontSize: 10, lineHeight: "16px" }}>
                            {catMeta.label}
                          </Tag>
                          <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                            {formatBytes(item.size_bytes)}
                          </span>
                        </Space>
                      </button>
                    );
                  })}
                </div>

                <div style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: 10 }}>
                  <Spin spinning={loadingFileContent}>
                    {fileContent && filesDrawerSkill ? (
                      <>
                        <div
                          style={{
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "space-between",
                            gap: 8,
                            paddingBottom: 8,
                            borderBottom: "1px solid var(--yp-color-border-subtle)",
                          }}
                        >
                          <span className="yp-mono" style={{ fontSize: 12, fontWeight: 500 }}>
                            {fileContent.path}
                          </span>
                          <Space size={8}>
                            <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                              {fileContent.mime_type} · {formatBytes(fileContent.size_bytes)}
                            </span>
                            {!fileContent.is_binary && !fileContent.truncated && filesDrawerSkill.can_manage !== false ? (
                              editingFile ? (
                                <>
                                  <Button
                                    size="small"
                                    type="primary"
                                    icon={<Save size={12} />}
                                    loading={savingFile}
                                    onClick={() => void handleSaveEditedFile()}
                                  >
                                    保存
                                  </Button>
                                  <Button
                                    size="small"
                                    onClick={() => {
                                      setEditingFile(false);
                                      setEditDraft(fileContent.content || "");
                                    }}
                                  >
                                    取消
                                  </Button>
                                </>
                              ) : (
                                <Button
                                  size="small"
                                  icon={<Pencil size={12} />}
                                  onClick={() => {
                                    setEditDraft(fileContent.content || "");
                                    setEditingFile(true);
                                  }}
                                >
                                  编辑
                                </Button>
                              )
                            ) : null}
                            <Button
                              size="small"
                              icon={<Download size={12} />}
                              onClick={() => void downloadSkillFile(filesDrawerSkill.skill_uid, fileContent.path)}
                            >
                              下载
                            </Button>
                          </Space>
                        </div>

                        {fileContent.is_binary ? (
                          isDocxBinaryFile && !docxPreviewError ? (
                            <Spin spinning={loadingDocxPreview}>
                              <div
                                ref={docxPreviewRef}
                                style={{
                                  marginTop: 8,
                                  maxHeight: "64vh",
                                  overflow: "auto",
                                  border: "1px solid var(--yp-color-border)",
                                  borderRadius: "var(--yp-radius-md)",
                                  background: "#e5e7eb",
                                  padding: 12,
                                }}
                              />
                            </Spin>
                          ) : (
                            <div
                              style={{
                                padding: 32,
                                textAlign: "center",
                                border: "1px solid var(--yp-color-border)",
                                borderRadius: "var(--yp-radius-md)",
                                background: "var(--yp-color-surface-muted)",
                                marginTop: 8,
                              }}
                            >
                              <div style={{ fontSize: 13, marginBottom: 8 }}>二进制资产文件不支持纯文本预览</div>
                              <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)", marginBottom: 14 }}>
                                运行时脚本可通过环境变量 <span className="yp-mono">YP_SKILL_DIR</span> 直接读取该模板文件
                              </div>
                              <Button
                                type="primary"
                                size="small"
                                icon={<Download size={13} />}
                                onClick={() => void downloadSkillFile(filesDrawerSkill.skill_uid, fileContent.path)}
                              >
                                下载文件
                              </Button>
                            </div>
                          )
                        ) : (
                          <>
                            {fileContent.truncated ? (
                              <Alert type="info" showIcon message="文件超过 64 KB，预览已截断，完整内容请点击右上角下载。" />
                            ) : null}
                            {editingFile ? (
                              <Input.TextArea
                                className="yp-mono"
                                value={editDraft}
                                onChange={(e) => setEditDraft(e.target.value)}
                                rows={18}
                                style={{ marginTop: 8, fontSize: 12, lineHeight: 1.55 }}
                              />
                            ) : (
                              <pre
                                className="yp-mono"
                                style={{
                                  margin: "8px 0 0",
                                  padding: 12,
                                  borderRadius: "var(--yp-radius-md)",
                                  border: "1px solid var(--yp-color-border)",
                                  background: "var(--yp-color-surface-muted)",
                                  fontSize: 12,
                                  lineHeight: 1.55,
                                  maxHeight: "48vh",
                                  overflow: "auto",
                                  whiteSpace: "pre-wrap",
                                  wordBreak: "break-word",
                                }}
                              >
                                {fileContent.content}
                              </pre>
                            )}

                            {fileContent.category === "script" &&
                            (fileContent.path.toLowerCase().endsWith(".py") || fileContent.path.toLowerCase().endsWith(".sh")) &&
                            filesDrawerSkill.can_manage !== false ? (
                              <div
                                style={{
                                  marginTop: 12,
                                  padding: 12,
                                  borderRadius: "var(--yp-radius-md)",
                                  border: "1px solid var(--yp-color-border)",
                                  background: "var(--yp-color-surface-subtle)",
                                  display: "flex",
                                  flexDirection: "column",
                                  gap: 8,
                                }}
                              >
                                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                                  <span style={{ fontSize: 12.5, fontWeight: 600 }}>在线沙箱试运行脚本</span>
                                  <Button
                                    size="small"
                                    type="primary"
                                    icon={<Play size={12} />}
                                    loading={runningScript}
                                    disabled={editingFile}
                                    onClick={() => void handleTestRunScript()}
                                  >
                                    沙箱试运行
                                  </Button>
                                </div>
                                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                                  <div>
                                    <div style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)", marginBottom: 4 }}>
                                      JSON 入参（YP_TOOL_ARGS_JSON）
                                    </div>
                                    <Input
                                      size="small"
                                      className="yp-mono"
                                      value={scriptArgsText}
                                      onChange={(e) => setScriptArgsText(e.target.value)}
                                      placeholder='{"input": "demo"}'
                                    />
                                  </div>
                                  <div>
                                    <div style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)", marginBottom: 4 }}>
                                      可选 CLI 参数（空格分隔）
                                    </div>
                                    <Input
                                      size="small"
                                      className="yp-mono"
                                      value={scriptCliText}
                                      onChange={(e) => setScriptCliText(e.target.value)}
                                      placeholder="--help"
                                    />
                                  </div>
                                </div>
                                {scriptRunResult ? (
                                  <div
                                    style={{
                                      borderRadius: "var(--yp-radius-sm)",
                                      border: "1px solid var(--yp-color-border)",
                                      background: "var(--yp-color-surface)",
                                      padding: 8,
                                      display: "flex",
                                      flexDirection: "column",
                                      gap: 6,
                                    }}
                                  >
                                    <Space size={6} wrap>
                                      <Tag color={scriptRunResult.ok ? "success" : "error"} style={{ marginInlineEnd: 0 }}>
                                        {scriptRunResult.ok ? "运行成功" : `运行失败 (exit=${scriptRunResult.exit_code})`}
                                      </Tag>
                                      <Tag style={{ marginInlineEnd: 0 }}>{scriptRunResult.sandbox_mode}</Tag>
                                      <span className="yp-mono" style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>
                                        {scriptRunResult.duration_ms}ms
                                      </span>
                                    </Space>
                                    {scriptRunResult.stdout ? (
                                      <pre
                                        className="yp-mono"
                                        style={{
                                          margin: 0,
                                          maxHeight: 150,
                                          overflow: "auto",
                                          fontSize: 11.5,
                                          whiteSpace: "pre-wrap",
                                        }}
                                      >
                                        {scriptRunResult.stdout}
                                      </pre>
                                    ) : null}
                                    {scriptRunResult.stderr || scriptRunResult.error ? (
                                      <pre
                                        className="yp-mono"
                                        style={{
                                          margin: 0,
                                          maxHeight: 120,
                                          overflow: "auto",
                                          fontSize: 11.5,
                                          color: "var(--yp-color-error, #cf1322)",
                                          whiteSpace: "pre-wrap",
                                        }}
                                      >
                                        {scriptRunResult.stderr || scriptRunResult.error}
                                      </pre>
                                    ) : null}
                                    {scriptRunResult.output_files.length > 0 ? (
                                      <div style={{ fontSize: 11.5, color: "var(--yp-color-text-secondary)" }}>
                                        产出文件：{scriptRunResult.output_files.map((f) => `${f.name} (${formatBytes(f.size_bytes)})`).join("、")}
                                      </div>
                                    ) : null}
                                  </div>
                                ) : null}
                              </div>
                            ) : null}
                          </>
                        )}
                      </>
                    ) : (
                      <Empty description="点击左侧文件查看内容" image={Empty.PRESENTED_IMAGE_SIMPLE} />
                    )}
                  </Spin>
                </div>
              </div>
            )}
          </Spin>
        </Drawer>

        {/* 技能自动匹配诊断弹窗 */}
        <Modal
          title="技能自动匹配诊断（中文 / 混合词元路由调试）"
          open={diagnoseOpen}
          onCancel={() => setDiagnoseOpen(false)}
          footer={null}
          width={640}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 12, marginTop: 8 }}>
            <Input.TextArea
              rows={3}
              value={diagnoseInput}
              onChange={(e) => setDiagnoseInput(e.target.value)}
              placeholder="输入一条模拟用户提问，例如：请对水泥杆F列登杆隐患做风险统计并导出Excel报表"
            />
            <div style={{ display: "flex", justifyContent: "flex-end" }}>
              <Button type="primary" icon={<SearchCheck size={14} />} loading={diagnosing} onClick={() => void handleRunDiagnose()}>
                运行匹配诊断
              </Button>
            </div>
            {diagnoseResult ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <div>
                  <div style={{ fontSize: 12, fontWeight: 500, marginBottom: 4 }}>
                    直接提取词元（{diagnoseResult.query_tokens.length}）
                  </div>
                  <Space size={[4, 4]} wrap>
                    {diagnoseResult.query_tokens.slice(0, 30).map((tok) => (
                      <Tag key={tok} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                        {tok}
                      </Tag>
                    ))}
                  </Space>
                </div>
                {diagnoseResult.expanded_tokens.length > 0 ? (
                  <div>
                    <div style={{ fontSize: 12, fontWeight: 500, marginBottom: 4 }}>
                      双语语义扩展词（{diagnoseResult.expanded_tokens.length}）
                    </div>
                    <Space size={[4, 4]} wrap>
                      {diagnoseResult.expanded_tokens.slice(0, 24).map((tok) => (
                        <Tag key={tok} color="cyan" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                          {tok}
                        </Tag>
                      ))}
                    </Space>
                  </div>
                ) : null}
                <div>
                  <div style={{ fontSize: 12, fontWeight: 500, marginBottom: 6 }}>
                    命中技能结果（共扫描 {diagnoseResult.routing.total_enabled} 个启用技能，命中{" "}
                    {diagnoseResult.selected_skills.length} 个）
                  </div>
                  {diagnoseResult.selected_skills.length === 0 ? (
                    <Empty description="当前消息未达到自动匹配得分阈值（2.0）" image={Empty.PRESENTED_IMAGE_SIMPLE} />
                  ) : (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                      {diagnoseResult.selected_skills.map((s) => (
                        <div
                          key={s.skill_uid}
                          style={{
                            padding: 10,
                            borderRadius: "var(--yp-radius-sm)",
                            border: "1px solid var(--yp-color-border)",
                            background: "var(--yp-color-surface-subtle)",
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                            <Space size={6}>
                              <span style={{ fontWeight: 600, fontSize: 13 }}>{s.name}</span>
                              <span className="yp-mono" style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>
                                {s.code}
                              </span>
                            </Space>
                            <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                              得分 {s.match_score}
                            </Tag>
                          </div>
                          {s.match_reasons.length > 0 ? (
                            <div style={{ fontSize: 12, color: "var(--yp-color-text-secondary)", marginTop: 4 }}>
                              {s.match_reasons.join(" ｜ ")}
                            </div>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            ) : null}
          </div>
        </Modal>
      </div>
    </div>
  );
}
