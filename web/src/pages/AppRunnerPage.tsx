import {
  Alert,
  App as AntdApp,
  Button,
  Collapse,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Progress,
  Select,
  Space,
  Spin,
  Switch,
  Tag,
} from "antd";
import {
  ArrowLeft,
  ArrowUpRight,
  Check,
  CheckCircle2,
  Copy,
  FileText,
  History,
  Paperclip,
  Pencil,
  Play,
  RotateCcw,
  ShieldAlert,
  Sparkles,
  Square,
  Upload,
  Wrench,
  X,
  XCircle,
} from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent, type DragEvent } from "react";
import { useNavigate, useParams } from "react-router-dom";

import {
  createInitialLiveRunState,
  reduceAgUiEvent,
  streamAgUiRun,
  type LiveRunState,
} from "../ag-ui";
import {
  ApiError,
  createClientId,
  fetchMyPublishedAppRuns,
  fetchPublishedAppDetail,
  request,
  uploadAttachment,
  type ArtifactMeta,
  type PublishedAppHistoryRunItem,
  type PublishedAppItem,
  type UploadedAttachment,
} from "../api";
import { AskUserInterruptCard, type AskUserSubmitPayload } from "../components/AskUserInterruptCard";
import { copyToClipboard, MarkdownWithCitations, TurnArtifactCards } from "../components/chat/ChatMarkdown";
import { StatusBadge } from "../components/StatusBadge";
import { sanitizeAssistantMarkdown } from "../utils/sanitize";

const ArtifactPreviewDrawer = lazy(() => import("../components/ArtifactPreviewDrawer"));

export default function AppRunnerPage() {
  const { appRef = "" } = useParams();
  const navigate = useNavigate();
  const { message } = AntdApp.useApp();
  const [form] = Form.useForm();

  const [app, setApp] = useState<PublishedAppItem | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [attachments, setAttachments] = useState<UploadedAttachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [extraNote, setExtraNote] = useState("");
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [sessionUid, setSessionUid] = useState<string | null>(null);
  const [live, setLive] = useState<LiveRunState>(() => createInitialLiveRunState());
  const [resuming, setResuming] = useState(false);
  const [copiedMd, setCopiedMd] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyRuns, setHistoryRuns] = useState<PublishedAppHistoryRunItem[]>([]);
  const [previewArt, setPreviewArt] = useState<ArtifactMeta | null>(null);

  const loadAppDetail = useCallback(async () => {
    if (!appRef) return;
    setLoading(true);
    setLoadError(null);
    try {
      const data = await fetchPublishedAppDetail(appRef);
      setApp(data);
      const defaults: Record<string, unknown> = {};
      for (const f of data.form_schema || []) {
        if (f.default_value !== undefined && f.default_value !== null && f.default_value !== "") {
          defaults[f.key] = f.default_value;
        } else if (f.field_type === "switch") {
          defaults[f.key] = false;
        }
      }
      form.setFieldsValue(defaults);
    } catch (err) {
      setLoadError(err instanceof ApiError ? err.message : "加载业务轻应用失败");
      setApp(null);
    } finally {
      setLoading(false);
    }
  }, [appRef, form]);

  const loadHistory = useCallback(async () => {
    if (!appRef) return;
    setHistoryLoading(true);
    try {
      const list = await fetchMyPublishedAppRuns(appRef, 20);
      setHistoryRuns(list);
    } catch {
      setHistoryRuns([]);
    } finally {
      setHistoryLoading(false);
    }
  }, [appRef]);

  useEffect(() => {
    void loadAppDetail();
    void loadHistory();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadAppDetail, loadHistory]);

  const handleUploadFiles = async (fileList: FileList | File[]) => {
    if (!app || !app.allow_file_upload) return;
    const files = Array.from(fileList);
    if (files.length === 0) return;

    const allowed = (app.allowed_extensions || []).map((e) => e.toLowerCase());
    if (allowed.length > 0) {
      for (const f of files) {
        const dotIdx = f.name.lastIndexOf(".");
        const ext = dotIdx >= 0 ? f.name.slice(dotIdx).toLowerCase() : "";
        if (!allowed.includes(ext)) {
          message.warning(`文件「${f.name}」不符合允许的格式（仅支持 ${allowed.join(" / ")}）`);
          return;
        }
      }
    }

    setUploading(true);
    try {
      const uploaded: UploadedAttachment[] = [];
      for (const f of files) {
        const res = await uploadAttachment(f, sessionUid || undefined);
        uploaded.push(res);
      }
      setAttachments((prev) => [...prev, ...uploaded]);
      message.success(`已上传 ${uploaded.length} 个业务文件`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "上传文件失败");
    } finally {
      setUploading(false);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  };

  const onFileInputChange = (e: ChangeEvent<HTMLInputElement>) => {
    if (e.target.files?.length) {
      void handleUploadFiles(e.target.files);
    }
  };

  const onDropFiles = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragOver(false);
    if (e.dataTransfer.files?.length) {
      void handleUploadFiles(e.dataTransfer.files);
    }
  };

  const handleRunSubmit = async () => {
    if (!app) return;
    if (app.require_file_upload && attachments.length === 0) {
      message.warning(app.upload_hint || "请先上传至少一个业务文件后再执行");
      return;
    }

    let formValues: Record<string, unknown> = {};
    try {
      formValues = await form.validateFields();
    } catch {
      return;
    }

    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;

    setLive({
      ...createInitialLiveRunState(),
      status: "streaming",
    });

    try {
      await streamAgUiRun({
        endpoint: `/api/v1/apps/${encodeURIComponent(app.code)}/runs`,
        payload: {
          inputs: formValues,
          extra_note: extraNote.trim() || undefined,
          attachment_uids: attachments.map((a) => a.attachment_uid),
          idempotency_key: createClientId("app_req"),
        },
        signal: ctrl.signal,
        onSessionUid: (suid) => setSessionUid(suid),
        onRunUid: (ruid) => setLive((prev) => ({ ...prev, runUid: ruid })),
        onEvent: (ev, evId) => {
          setLive((prev) => reduceAgUiEvent(prev, ev, evId));
        },
      });
      void loadHistory();
      setApp((prev) => (prev ? { ...prev, run_count: prev.run_count + 1 } : prev));
    } catch (err) {
      if (ctrl.signal.aborted) {
        setLive((prev) => ({ ...prev, status: "idle" }));
        return;
      }
      const msg = err instanceof Error ? err.message : "轻应用执行失败";
      setLive((prev) => ({ ...prev, status: "error", errorMessage: msg }));
      message.error(msg);
    }
  };

  const handleStopRun = async () => {
    abortRef.current?.abort();
    if (live.runUid) {
      try {
        await request(`/api/v1/runs/${live.runUid}/cancel`, { method: "POST" });
      } catch {
        // 忽略已结束运行取消报错
      }
    }
    setLive((prev) => ({ ...prev, status: "idle" }));
    message.info("已停止本次执行");
  };

  const handleResumeInterrupt = async (
    interruptUid: string,
    toolCallId: string | null,
    payload: Record<string, unknown>,
    status: "resolved" | "cancelled",
  ) => {
    if (!app || !sessionUid) return;
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setResuming(true);
    setLive((prev) => ({ ...prev, status: "streaming", errorMessage: null }));
    try {
      await streamAgUiRun({
        endpoint: `/api/v1/apps/${encodeURIComponent(app.code)}/runs`,
        payload: {
          session_uid: sessionUid,
          run_id: live.runUid || undefined,
          resume: [
            {
              interruptId: interruptUid,
              toolCallId,
              status,
              payload,
            },
          ],
        },
        signal: ctrl.signal,
        onSessionUid: (suid) => setSessionUid(suid),
        onRunUid: (ruid) => setLive((prev) => ({ ...prev, runUid: ruid })),
        onEvent: (ev, evId) => {
          setLive((prev) => reduceAgUiEvent(prev, ev, evId));
        },
      });
      void loadHistory();
    } catch (err) {
      if (!ctrl.signal.aborted) {
        const msg = err instanceof Error ? err.message : "恢复执行失败";
        setLive((prev) => ({ ...prev, status: "error", errorMessage: msg }));
        message.error(msg);
      }
    } finally {
      setResuming(false);
    }
  };

  const handleResetForm = () => {
    abortRef.current?.abort();
    setAttachments([]);
    setExtraNote("");
    setSessionUid(null);
    setLive(createInitialLiveRunState());
    if (app) {
      const defaults: Record<string, unknown> = {};
      for (const f of app.form_schema || []) {
        defaults[f.key] = f.default_value ?? (f.field_type === "switch" ? false : undefined);
      }
      form.resetFields();
      form.setFieldsValue(defaults);
    }
  };

  const allPlanTasks = useMemo(() => {
    return Object.values(live.plans).flatMap((p) => p.tasks || []);
  }, [live.plans]);

  const planProgress = useMemo(() => {
    if (allPlanTasks.length === 0) return null;
    const done = allPlanTasks.filter((t) => t.state === "completed").length;
    return { done, total: allPlanTasks.length, percent: Math.round((done / allPlanTasks.length) * 100) };
  }, [allPlanTasks]);

  const cleanResultMarkdown = useMemo(() => sanitizeAssistantMarkdown(live.contentText || ""), [live.contentText]);

  const handleCopyResult = async () => {
    if (!cleanResultMarkdown.trim()) return;
    const ok = await copyToClipboard(cleanResultMarkdown);
    if (ok) {
      setCopiedMd(true);
      setTimeout(() => setCopiedMd(false), 1800);
    }
  };

  if (loading) {
    return (
      <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center" }}>
        <Spin />
      </div>
    );
  }

  if (loadError || !app) {
    return (
      <div className="yp-page-scroll">
        <div className="yp-page-container">
          <Button icon={<ArrowLeft size={14} />} onClick={() => navigate("/apps")} style={{ marginBottom: 16 }}>
            返回轻应用门户
          </Button>
          <Alert type="error" showIcon message={loadError || "未找到该业务轻应用"} />
        </div>
      </div>
    );
  }

  const isRunning = live.status === "streaming";
  const acceptAttr = (app.allowed_extensions || []).join(",");

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        {/* 顶栏导航 */}
        <div className="yp-page-header" style={{ alignItems: "center" }}>
          <div style={{ minWidth: 0, flex: 1 }}>
            <div style={{ marginBottom: 8 }}>
              <Button size="small" type="text" icon={<ArrowLeft size={13} />} onClick={() => navigate("/apps")} style={{ paddingInline: 4 }}>
                返回轻应用门户
              </Button>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <h1 className="yp-page-title">{app.name}</h1>
              <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                {app.target_name}
              </Tag>
              {!app.is_enabled ? <Tag color="default">已停用（仅管理者预览）</Tag> : null}
            </div>
            {app.description ? <p className="yp-page-subtitle">{app.description}</p> : null}
          </div>

          <Space size={8} wrap>
            <Button icon={<History size={14} />} onClick={() => setHistoryOpen(true)}>
              我的执行记录 ({historyRuns.length})
            </Button>
            {sessionUid ? (
              <Button
                icon={<ArrowUpRight size={14} />}
                onClick={() => navigate(`/chat?session=${encodeURIComponent(sessionUid)}`)}
              >
                转入对话追问
              </Button>
            ) : null}
            {app.can_manage ? (
              <Button icon={<Pencil size={14} />} onClick={() => navigate(`/apps?edit=${encodeURIComponent(app.code)}`)}>
                编辑应用
              </Button>
            ) : null}
          </Space>
        </div>

        {/* 双栏业务运行台：左输入表单 + 右结果与产物 */}
        <div className="yp-app-runner-grid">
          {/* 左侧：输入与文件上传 */}
          <div className="yp-panel yp-app-runner-form-col">
            <div style={{ fontSize: 15, fontWeight: 650, marginBottom: 14, display: "flex", alignItems: "center", gap: 6 }}>
              <Sparkles size={16} />
              <span>业务参数输入</span>
            </div>

            {app.allow_file_upload ? (
              <div style={{ marginBottom: 16 }}>
                <div style={{ fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
                  业务文件上传
                  {app.require_file_upload ? <span style={{ color: "#dc2626", marginLeft: 4 }}>*</span> : null}
                </div>
                <div
                  className={`yp-app-upload-dropzone${dragOver ? " is-over" : ""}`}
                  onClick={() => !isRunning && fileInputRef.current?.click()}
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragOver(true);
                  }}
                  onDragLeave={() => setDragOver(false)}
                  onDrop={onDropFiles}
                >
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    accept={acceptAttr || undefined}
                    style={{ display: "none" }}
                    onChange={onFileInputChange}
                  />
                  {uploading ? (
                    <Spin size="small" />
                  ) : (
                    <>
                      <Upload size={20} style={{ color: "var(--yp-color-brand)", marginBottom: 6 }} />
                      <div style={{ fontSize: 13, fontWeight: 500 }}>点击或拖拽上传业务文件</div>
                      <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)", marginTop: 4 }}>
                        {app.upload_hint || "支持 Excel、CSV、Word、PDF、图片与文本文件"}
                        {app.allowed_extensions.length > 0 ? `（限定：${app.allowed_extensions.join(" / ")}）` : ""}
                      </div>
                    </>
                  )}
                </div>

                {attachments.length > 0 ? (
                  <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 6 }}>
                    {attachments.map((att) => (
                      <div key={att.attachment_uid} className="yp-app-uploaded-chip">
                        <Space size={6} style={{ minWidth: 0 }}>
                          <Paperclip size={13} style={{ flexShrink: 0 }} />
                          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontSize: 12.5 }}>
                            {att.filename}
                          </span>
                          <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                            {(att.size_bytes / 1024).toFixed(1)} KB
                          </span>
                        </Space>
                        <Button
                          size="small"
                          type="text"
                          disabled={isRunning}
                          icon={<X size={13} />}
                          onClick={() =>
                            setAttachments((prev) => prev.filter((x) => x.attachment_uid !== att.attachment_uid))
                          }
                        />
                      </div>
                    ))}
                  </div>
                ) : null}
              </div>
            ) : null}

            <Form form={form} layout="vertical" disabled={isRunning}>
              {(app.form_schema || []).map((field) => {
                const rules = field.required ? [{ required: true, message: `请填写${field.label}` }] : undefined;
                if (field.field_type === "switch") {
                  return (
                    <Form.Item
                      key={field.key}
                      name={field.key}
                      label={field.label}
                      extra={field.help_text || undefined}
                      valuePropName="checked"
                    >
                      <Switch />
                    </Form.Item>
                  );
                }
                if (field.field_type === "number") {
                  return (
                    <Form.Item
                      key={field.key}
                      name={field.key}
                      label={field.label}
                      extra={field.help_text || undefined}
                      rules={rules}
                    >
                      <InputNumber
                        style={{ width: "100%" }}
                        min={field.min_value ?? undefined}
                        max={field.max_value ?? undefined}
                        placeholder={field.placeholder || undefined}
                      />
                    </Form.Item>
                  );
                }
                if (field.field_type === "select" || field.field_type === "multi_select") {
                  return (
                    <Form.Item
                      key={field.key}
                      name={field.key}
                      label={field.label}
                      extra={field.help_text || undefined}
                      rules={rules}
                    >
                      <Select
                        mode={field.field_type === "multi_select" ? "multiple" : undefined}
                        allowClear
                        placeholder={field.placeholder || `请选择${field.label}`}
                        options={(field.options || []).map((opt) => ({ value: opt, label: opt }))}
                      />
                    </Form.Item>
                  );
                }
                if (field.field_type === "textarea") {
                  return (
                    <Form.Item
                      key={field.key}
                      name={field.key}
                      label={field.label}
                      extra={field.help_text || undefined}
                      rules={rules}
                    >
                      <Input.TextArea rows={3} placeholder={field.placeholder || undefined} />
                    </Form.Item>
                  );
                }
                return (
                  <Form.Item
                    key={field.key}
                    name={field.key}
                    label={field.label}
                    extra={field.help_text || undefined}
                    rules={rules}
                  >
                    <Input placeholder={field.placeholder || undefined} />
                  </Form.Item>
                );
              })}
            </Form>

            <Collapse
              ghost
              size="small"
              style={{ marginBottom: 14 }}
              items={[
                {
                  key: "extra",
                  label: <span style={{ fontSize: 12.5, color: "var(--yp-color-text-muted)" }}>补充要求（可选）</span>,
                  children: (
                    <Input.TextArea
                      rows={2}
                      disabled={isRunning}
                      value={extraNote}
                      onChange={(e) => setExtraNote(e.target.value)}
                      placeholder="如有临时补充约束或重点关注项，可在此填写..."
                    />
                  ),
                },
              ]}
            />

            <Space style={{ width: "100%", justifyContent: "space-between" }}>
              <Button icon={<RotateCcw size={14} />} disabled={isRunning} onClick={handleResetForm}>
                清空重置
              </Button>
              {isRunning ? (
                <Button danger type="primary" icon={<Square size={13} />} onClick={() => void handleStopRun()}>
                  停止执行
                </Button>
              ) : (
                <Button
                  type="primary"
                  size="large"
                  icon={<Play size={15} />}
                  loading={uploading}
                  onClick={() => void handleRunSubmit()}
                >
                  {app.submit_button_text || "开始执行"}
                </Button>
              )}
            </Space>
          </div>

          {/* 右侧：实时执行进度、交互确认与交付产物 */}
          <div className="yp-panel yp-app-runner-result-col">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, marginBottom: 14, flexWrap: "wrap" }}>
              <Space size={8}>
                <FileText size={16} />
                <span style={{ fontSize: 15, fontWeight: 650 }}>执行结果与交付产物</span>
                {live.status === "streaming" ? (
                  <Tag color="processing">正在执行中...</Tag>
                ) : live.status === "waiting_resume" ? (
                  <Tag color="gold">等待你的确认</Tag>
                ) : live.status === "completed" ? (
                  <Tag color="green">执行完成</Tag>
                ) : live.status === "error" ? (
                  <Tag color="red">执行异常</Tag>
                ) : null}
              </Space>

              {cleanResultMarkdown.trim() ? (
                <Button size="small" icon={copiedMd ? <Check size={13} /> : <Copy size={13} />} onClick={() => void handleCopyResult()}>
                  {copiedMd ? "已复制" : "复制结论"}
                </Button>
              ) : null}
            </div>

            {/* 计划进度条与步骤动态 */}
            {app.show_execution_steps && (planProgress || live.toolCalls.length > 0 || live.subagents.length > 0) ? (
              <div className="yp-app-progress-box">
                {planProgress ? (
                  <div style={{ marginBottom: live.toolCalls.length > 0 ? 10 : 0 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12.5, marginBottom: 4 }}>
                      <span>任务执行步骤（{planProgress.done}/{planProgress.total}）</span>
                      <span className="yp-mono">{planProgress.percent}%</span>
                    </div>
                    <Progress percent={planProgress.percent} size="small" status={isRunning ? "active" : undefined} />
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
                      {allPlanTasks.map((t) => (
                        <Tag
                          key={t.task_uid}
                          color={t.state === "completed" ? "green" : t.state === "in_progress" ? "processing" : t.state === "failed" ? "red" : "default"}
                          style={{ marginInlineEnd: 0 }}
                        >
                          {t.title}
                        </Tag>
                      ))}
                    </div>
                  </div>
                ) : null}

                {live.toolCalls.length > 0 || live.subagents.length > 0 ? (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                    <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)", display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <Wrench size={12} />
                      <span>已调用能力：</span>
                    </span>
                    {live.toolCalls.map((tc) => (
                      <Tag
                        key={tc.toolCallId}
                        color={tc.state === "running" ? "processing" : "default"}
                        style={{ marginInlineEnd: 0, fontSize: 11.5 }}
                      >
                        {tc.toolCallName}
                      </Tag>
                    ))}
                    {live.subagents.map((sa) => (
                      <Tag
                        key={sa.subagentRunId}
                        color={sa.state === "running" ? "blue" : sa.state === "failed" ? "red" : "green"}
                        style={{ marginInlineEnd: 0, fontSize: 11.5 }}
                      >
                        专家 · {sa.agentName}
                      </Tag>
                    ))}
                  </div>
                ) : null}
              </div>
            ) : null}

            {/* 错误提示 */}
            {live.errorMessage ? (
              <Alert type="error" showIcon message={live.errorMessage} style={{ marginBottom: 14 }} />
            ) : null}

            {/* 人机确认 / 高危工具审批内联卡片 */}
            {live.interrupts.length > 0 ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 12, marginBottom: 16 }}>
                {live.interrupts.map((intr) =>
                  intr.kind === "user_input" ? (
                    <AskUserInterruptCard
                      key={intr.interrupt_uid}
                      interrupt={intr}
                      submitting={resuming}
                      onSubmit={(intrUid, tcId, payload: AskUserSubmitPayload, st) =>
                        void handleResumeInterrupt(intrUid, tcId, payload as unknown as Record<string, unknown>, st)
                      }
                    />
                  ) : (
                    <div key={intr.interrupt_uid} className="yp-app-approval-card">
                      <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, marginBottom: 6 }}>
                        <ShieldAlert size={16} style={{ color: "#d97706" }} />
                        <span>{intr.title}</span>
                      </div>
                      {intr.prompt_text ? (
                        <div style={{ fontSize: 13, color: "var(--yp-color-text-secondary)", marginBottom: 10 }}>
                          {intr.prompt_text}
                        </div>
                      ) : null}
                      <Space>
                        <Button
                          type="primary"
                          size="small"
                          loading={resuming}
                          icon={<CheckCircle2 size={13} />}
                          onClick={() =>
                            void handleResumeInterrupt(intr.interrupt_uid, intr.tool_call_id || null, { approved: true }, "resolved")
                          }
                        >
                          批准继续执行
                        </Button>
                        <Button
                          danger
                          size="small"
                          loading={resuming}
                          icon={<XCircle size={13} />}
                          onClick={() =>
                            void handleResumeInterrupt(intr.interrupt_uid, intr.tool_call_id || null, { approved: false, reason: "业务用户取消操作" }, "resolved")
                          }
                        >
                          拒绝
                        </Button>
                      </Space>
                    </div>
                  ),
                )}
              </div>
            ) : null}

            {/* 高亮置顶展示本次生成的报告/表格/图表产物 */}
            {live.artifacts.length > 0 ? (
              <div style={{ marginBottom: 16 }}>
                <TurnArtifactCards
                  artifacts={live.artifacts}
                  onOpen={(art) => setPreviewArt(art)}
                  label={`生成的交付产物 (${live.artifacts.length}) — 点击在线预览或下载`}
                />
              </div>
            ) : null}

            {/* 结论正文渲染 */}
            {cleanResultMarkdown.trim() ? (
              <div className="yp-markdown-body">
                <MarkdownWithCitations
                  content={cleanResultMarkdown}
                  citations={live.citations}
                  onOpenCitation={(cite) => {
                    message.info(`参考文档：${cite.doc_title || cite.filename}${cite.section_title ? ` · ${cite.section_title}` : ""}`);
                  }}
                  onInternalRouteClick={(path) => navigate(path)}
                />
              </div>
            ) : isRunning ? (
              <div style={{ padding: "48px 0", textAlign: "center", color: "var(--yp-color-text-muted)" }}>
                <Spin />
                <div style={{ marginTop: 12, fontSize: 13 }}>
                  {live.currentStep ? `正在处理：${live.currentStep}` : "智能体正在执行业务分析，请稍候..."}
                </div>
              </div>
            ) : (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="在左侧上传文件或填写业务参数，点击执行后将在此实时呈现进度、结论与可下载报告"
                style={{ padding: "64px 0" }}
              />
            )}
          </div>
        </div>
      </div>

      {/* 我的执行历史抽屉 */}
      <Drawer
        title={`我的历史执行记录 · ${app.name}`}
        open={historyOpen}
        width={520}
        onClose={() => setHistoryOpen(false)}
      >
        {historyLoading ? (
          <div style={{ padding: 40, textAlign: "center" }}>
            <Spin />
          </div>
        ) : historyRuns.length === 0 ? (
          <Empty description="你还没有运行过此轻应用" style={{ marginTop: 48 }} />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {historyRuns.map((item) => (
              <div key={item.run_uid} className="yp-app-history-card">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                  <StatusBadge value={item.state} />
                  <span className="yp-mono" style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>
                    {item.create_time}
                  </span>
                </div>
                {item.output_summary ? (
                  <div style={{ fontSize: 12.5, color: "var(--yp-color-text-secondary)", marginBottom: 8, lineHeight: 1.55 }}>
                    {item.output_summary}
                  </div>
                ) : item.error_message ? (
                  <div style={{ fontSize: 12.5, color: "#dc2626", marginBottom: 8 }}>{item.error_message}</div>
                ) : null}
                {item.artifacts.length > 0 ? (
                  <div style={{ marginBottom: 8 }}>
                    <TurnArtifactCards artifacts={item.artifacts} onOpen={(art) => setPreviewArt(art)} label="产物" />
                  </div>
                ) : null}
                <Button
                  size="small"
                  type="link"
                  style={{ paddingInline: 0 }}
                  icon={<ArrowUpRight size={13} />}
                  onClick={() => navigate(`/chat?session=${encodeURIComponent(item.session_uid)}`)}
                >
                  打开完整执行会话
                </Button>
              </div>
            ))}
          </div>
        )}
      </Drawer>

      <Suspense fallback={null}>
        <ArtifactPreviewDrawer artifact={previewArt} onClose={() => setPreviewArt(null)} />
      </Suspense>
    </div>
  );
}
