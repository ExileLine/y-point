import {
  App as AntdApp,
  Button,
  Empty,
  Input,
  Pagination,
  Popconfirm,
  Space,
  Spin,
  Switch,
  Tag,
  Tooltip,
} from "antd";
import {
  AlertTriangle,
  Archive,
  ArchiveRestore,
  ArrowUpRight,
  Bell,
  CheckCheck,
  ChevronDown,
  ChevronUp,
  Eye,
  MailOpen,
  Play,
  RefreshCw,
  Share2,
  ShieldAlert,
  Sparkles,
  UsersRound,
  XCircle,
} from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { useNavigate } from "react-router-dom";
import remarkGfm from "remark-gfm";

import {
  ApiError,
  fetchInboxItems,
  markAllInboxRead,
  notifyInboxUpdated,
  request,
  resolveInboxInterrupt,
  triggerScheduledTask,
  updateInboxItemsState,
  type ArtifactMeta,
  type InboxItem,
  type InboxSummary,
  type InboxTabKey,
} from "../api";
import { AskUserInterruptCard } from "../components/AskUserInterruptCard";
import { copyToClipboard, TurnArtifactCards } from "../components/chat/ChatMarkdown";
import { StatusBadge } from "../components/StatusBadge";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { sanitizeAssistantMarkdown } from "../utils/sanitize";

const ArtifactPreviewDrawer = lazy(() => import("../components/ArtifactPreviewDrawer"));

const DEFAULT_SUMMARY: InboxSummary = {
  pending_actions: 0,
  unread_deliveries: 0,
  unread_alerts: 0,
  unread_total: 0,
  badge_total: 0,
  has_urgent: false,
};

function formatDurationMs(ms?: number | null): string | null {
  if (!ms || ms <= 0) return null;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

function formatActionSubtype(subtype?: string): { label: string; color: string } {
  if (subtype === "sop_confirmation") return { label: "SOP 阶段确认", color: "purple" };
  if (subtype === "user_question") return { label: "提问待确认", color: "blue" };
  if (subtype === "tool_approval") return { label: "高风险审批", color: "orange" };
  return { label: "待批拍板", color: "gold" };
}

function formatTriggerLabel(trigger?: string | null, scheduleType?: string | null): string {
  if (trigger === "workshop") return "长文工坊";
  if (trigger === "published_app") return "业务轻应用";
  if (scheduleType === "webhook" || trigger === "webhook") return "Webhook 事件";
  if (scheduleType === "interval") return "周期巡检";
  if (scheduleType === "date") return "定时单次";
  if (trigger === "scheduled" || scheduleType === "cron") return "定时早报";
  return "对话运行";
}

function formatInterruptStateLabel(state?: string): { label: string; color: string } {
  if (state === "approved") return { label: "已批准", color: "green" };
  if (state === "rejected") return { label: "已拒绝", color: "red" };
  if (state === "resolved") return { label: "已提交答复", color: "blue" };
  if (state === "cancelled") return { label: "已跳过/取消", color: "default" };
  return { label: state || "已处理", color: "default" };
}

export default function InboxPage() {
  const { message } = AntdApp.useApp();
  const navigate = useNavigate();

  const [tab, setTab] = useState<InboxTabKey>("all");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [search, setSearch] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const debouncedSearch = useDebouncedValue(search, 300);
  const prevDebouncedRef = useRef(debouncedSearch.trim());

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [items, setItems] = useState<InboxItem[]>([]);
  const [total, setTotal] = useState(0);
  const [summary, setSummary] = useState<InboxSummary>(DEFAULT_SUMMARY);
  const [loading, setLoading] = useState(true);

  const [resolvingUid, setResolvingUid] = useState<string | null>(null);
  const [cancellingRunUid, setCancellingRunUid] = useState<string | null>(null);
  const [retryingTaskUid, setRetryingTaskUid] = useState<string | null>(null);
  const [markingAll, setMarkingAll] = useState(false);
  const [expandedKeys, setExpandedKeys] = useState<Record<string, boolean>>({});
  const [previewArt, setPreviewArt] = useState<ArtifactMeta | null>(null);

  useEffect(() => {
    const trimmed = debouncedSearch.trim();
    if (trimmed === prevDebouncedRef.current) return;
    prevDebouncedRef.current = trimmed;
    setAppliedQuery((cur) => {
      if (cur === trimmed) return cur;
      setPage(1);
      return trimmed;
    });
  }, [debouncedSearch]);

  const loadInbox = useCallback(
    async (opts?: { silent?: boolean }) => {
      if (!opts?.silent) setLoading(true);
      try {
        const res = await fetchInboxItems({
          tab,
          unread_only: tab === "archived" ? false : unreadOnly,
          q: appliedQuery || undefined,
          page,
          page_size: pageSize,
        });
        if (res.items.length === 0 && res.total > 0 && page > 1) {
          setPage(Math.max(1, Math.ceil(res.total / pageSize)));
          return;
        }
        setItems(res.items);
        setTotal(res.total);
        setSummary(res.summary);
        notifyInboxUpdated(res.summary);
      } catch (err) {
        message.error(err instanceof ApiError ? err.message : "加载收件箱失败");
      } finally {
        if (!opts?.silent) setLoading(false);
      }
    },
    [appliedQuery, message, page, pageSize, tab, unreadOnly],
  );

  useEffect(() => {
    void loadInbox();
  }, [loadInbox]);

  const handleResolveInterrupt = async (
    interruptUid: string,
    payload: Record<string, unknown>,
    status: "resolved" | "cancelled" = "resolved",
  ) => {
    setResolvingUid(interruptUid);
    try {
      const res = await resolveInboxInterrupt(interruptUid, payload, status);
      notifyInboxUpdated(res.summary);
      message.success(
        res.resumed_in_background
          ? "已提交批复，Agent 已在后台恢复继续执行"
          : "已提交批复，该会话尚有其他待确认事项",
      );
      await loadInbox({ silent: true });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "提交批复失败");
    } finally {
      setResolvingUid(null);
    }
  };

  const handleCancelPendingRun = async (rootRunUid: string) => {
    setCancellingRunUid(rootRunUid);
    try {
      await request(`/api/v1/runs/${rootRunUid}/cancel`, { method: "POST" });
      message.info("已取消该运行实例");
      await loadInbox({ silent: true });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "取消运行失败");
    } finally {
      setCancellingRunUid(null);
    }
  };

  const handleItemStateChange = async (
    itemKey: string,
    patch: { is_read?: boolean; is_archived?: boolean },
    successHint?: string,
  ) => {
    try {
      const res = await updateInboxItemsState({ item_keys: [itemKey], ...patch });
      setSummary(res.summary);
      notifyInboxUpdated(res.summary);
      if (successHint) message.success(successHint);
      await loadInbox({ silent: true });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "更新事项状态失败");
    }
  };

  const handleToggleExpand = (item: InboxItem) => {
    const nextOpen = !expandedKeys[item.item_key];
    setExpandedKeys((prev) => ({ ...prev, [item.item_key]: nextOpen }));
    if (nextOpen && !item.is_read && item.category !== "pending_action") {
      void updateInboxItemsState({ item_keys: [item.item_key], is_read: true })
        .then((res) => {
          setItems((prev) =>
            prev.map((row) => (row.item_key === item.item_key ? { ...row, is_read: true } : row)),
          );
          setSummary(res.summary);
          notifyInboxUpdated(res.summary);
        })
        .catch(() => {
          // 静默忽略展开自动已读失败
        });
    }
  };

  const handleMarkAllRead = async () => {
    const cat: "all" | "automation_delivery" | "run_alert" =
      tab === "automation_delivery" || tab === "run_alert" ? tab : "all";
    setMarkingAll(true);
    try {
      const res = await markAllInboxRead({ category: cat, archive: false });
      setSummary(res.summary);
      notifyInboxUpdated(res.summary);
      message.success(res.updated_count > 0 ? `已将 ${res.updated_count} 条未读事项标记为已读` : "当前没有未读的早报或告警");
      await loadInbox({ silent: true });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "操作失败");
    } finally {
      setMarkingAll(false);
    }
  };

  const handleRetryScheduledTask = async (item: InboxItem) => {
    if (!item.scheduled_task_uid) return;
    setRetryingTaskUid(item.scheduled_task_uid);
    try {
      const res = await triggerScheduledTask(item.scheduled_task_uid);
      message.success(`已重新触发「${item.task_name || "自动化任务"}」，运行号 ${res.run_uid}`);
      if (!item.is_read) {
        void updateInboxItemsState({ item_keys: [item.item_key], is_read: true }).then((st) => {
          setSummary(st.summary);
          notifyInboxUpdated(st.summary);
        });
      }
      await loadInbox({ silent: true });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "重新试跑失败");
    } finally {
      setRetryingTaskUid(null);
    }
  };

  const handleCopyShareLink = async (item: InboxItem) => {
    if (!item.share) return;
    const url = item.share.share_url.startsWith("http")
      ? item.share.share_url
      : `${window.location.origin}${item.share.share_path}`;
    const ok = await copyToClipboard(url);
    if (ok) {
      message.success("已复制免登录公开报告链接");
    } else {
      message.warning("复制失败，请手动打开公开报告页复制地址");
    }
  };

  const tabOptions: Array<{ key: InboxTabKey; label: string; count?: number; urgent?: boolean }> = [
    { key: "all", label: "全部待办", count: summary.badge_total, urgent: summary.has_urgent },
    { key: "pending_action", label: "待批拍板", count: summary.pending_actions, urgent: summary.pending_actions > 0 },
    { key: "automation_delivery", label: "自动化早报", count: summary.unread_deliveries },
    { key: "run_alert", label: "异常告警", count: summary.unread_alerts, urgent: summary.unread_alerts > 0 },
    { key: "archived", label: "已处理与归档" },
  ];

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">收件箱</h1>
            <p className="yp-page-subtitle">
              一站汇聚跨会话待批审批、SOP 阶段确认、定时任务早报交付与异常告警，支持原地批复并后台恢复运行。
            </p>
          </div>
          <Space size={10} wrap>
            {tab !== "archived" ? (
              <Space size={6} style={{ fontSize: 12.5, color: "var(--yp-color-text-secondary)" }}>
                <Switch
                  size="small"
                  checked={unreadOnly}
                  onChange={(checked) => {
                    setUnreadOnly(checked);
                    setPage(1);
                  }}
                />
                <span>仅看未读</span>
              </Space>
            ) : null}
            <Button
              icon={<CheckCheck size={14} />}
              loading={markingAll}
              disabled={summary.unread_total === 0}
              onClick={() => void handleMarkAllRead()}
            >
              全部标为已读
            </Button>
            <Button icon={<RefreshCw size={14} />} onClick={() => void loadInbox()}>
              刷新
            </Button>
          </Space>
        </div>

        <div className="yp-inbox-kpi-strip">
          <button
            type="button"
            className={`yp-inbox-kpi-card${summary.pending_actions > 0 ? " is-urgent" : ""}${tab === "pending_action" ? " is-active" : ""}`}
            onClick={() => {
              setTab("pending_action");
              setPage(1);
            }}
          >
            <span className="yp-inbox-kpi-label">
              <ShieldAlert size={14} />
              <span>待批拍板</span>
            </span>
            <span className="yp-inbox-kpi-value yp-mono">{summary.pending_actions}</span>
            <span className="yp-inbox-kpi-desc">高危工具审批 · 提问确认 · SOP 关卡</span>
          </button>
          <button
            type="button"
            className={`yp-inbox-kpi-card${tab === "automation_delivery" ? " is-active" : ""}`}
            onClick={() => {
              setTab("automation_delivery");
              setPage(1);
            }}
          >
            <span className="yp-inbox-kpi-label">
              <Sparkles size={14} />
              <span>未读自动化早报</span>
            </span>
            <span className="yp-inbox-kpi-value yp-mono">{summary.unread_deliveries}</span>
            <span className="yp-inbox-kpi-desc">近 30 天定时与 Webhook 交付产物</span>
          </button>
          <button
            type="button"
            className={`yp-inbox-kpi-card${summary.unread_alerts > 0 ? " is-danger" : ""}${tab === "run_alert" ? " is-active" : ""}`}
            onClick={() => {
              setTab("run_alert");
              setPage(1);
            }}
          >
            <span className="yp-inbox-kpi-label">
              <AlertTriangle size={14} />
              <span>未读异常告警</span>
            </span>
            <span className="yp-inbox-kpi-value yp-mono">{summary.unread_alerts}</span>
            <span className="yp-inbox-kpi-desc">近 14 天失败或超时的运行提醒</span>
          </button>
        </div>

        <div className="yp-panel">
          <div className="yp-inbox-toolbar">
            <div className="yp-inbox-tabs" role="tablist" aria-label="收件箱分类">
              {tabOptions.map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  role="tab"
                  aria-selected={tab === opt.key}
                  className={`yp-inbox-tab${tab === opt.key ? " active" : ""}`}
                  onClick={() => {
                    setTab(opt.key);
                    setPage(1);
                  }}
                >
                  <span>{opt.label}</span>
                  {typeof opt.count === "number" && opt.count > 0 ? (
                    <span className={`yp-inbox-tab-count yp-mono${opt.urgent ? " is-urgent" : ""}`}>
                      {opt.count > 99 ? "99+" : opt.count}
                    </span>
                  ) : null}
                </button>
              ))}
            </div>
            <Input.Search
              allowClear
              placeholder="搜索标题、会话、Agent、任务名或错误信息"
              style={{ width: 290, maxWidth: "100%" }}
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
          </div>

          {loading ? (
            <div style={{ padding: "56px 0", textAlign: "center" }}>
              <Spin />
            </div>
          ) : items.length === 0 ? (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={
                tab === "pending_action"
                  ? "当前没有卡在等待您拍板或审批的事项"
                  : tab === "archived"
                    ? "暂无已处理或已归档的记录"
                    : unreadOnly
                      ? "所有收件箱事项均已读"
                      : "收件箱清空如洗，暂无新事项"
              }
              style={{ padding: "48px 0" }}
            />
          ) : (
            <div className="yp-inbox-list">
              {items.map((item) => {
                if (item.category === "pending_action") {
                  const intr = item.interrupt;
                  const subtypeMeta = formatActionSubtype(item.action_subtype);
                  const resolvedMeta = item.is_resolved ? formatInterruptStateLabel(item.interrupt_state) : null;
                  const reqArgs = intr?.request_payload?.arguments;
                  const hasArgs = reqArgs && Object.keys(reqArgs).length > 0;
                  const reqToolName = intr?.request_payload?.tool_name;
                  return (
                    <div
                      key={item.item_key}
                      className={`yp-inbox-card is-pending${item.is_resolved ? " is-resolved" : ""}`}
                    >
                      <div className="yp-inbox-card-head">
                        <Space size={8} wrap>
                          <Tag color={subtypeMeta.color} style={{ marginInlineEnd: 0 }}>
                            {subtypeMeta.label}
                          </Tag>
                          {resolvedMeta ? (
                            <Tag color={resolvedMeta.color} style={{ marginInlineEnd: 0 }}>
                              {resolvedMeta.label}
                            </Tag>
                          ) : (
                            <span className="yp-inbox-live-pill">等待拍板</span>
                          )}
                          <span className="yp-inbox-card-title">{item.title}</span>
                        </Space>
                        <Space size={8}>
                          <span className="yp-inbox-time yp-mono">{item.created_at}</span>
                          <Button
                            size="small"
                            type="text"
                            icon={<ArrowUpRight size={13} />}
                            onClick={() => navigate(`/chat?session=${encodeURIComponent(item.session_uid)}`)}
                          >
                            前往原对话
                          </Button>
                        </Space>
                      </div>

                      <div className="yp-inbox-card-meta">
                        <span>会话：{item.session_title}</span>
                        <span>·</span>
                        <span>Agent：{item.agent_name}</span>
                        {item.team_name ? (
                          <>
                            <span>·</span>
                            <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                              <UsersRound size={12} />
                              {item.team_name}
                            </span>
                          </>
                        ) : null}
                      </div>

                      {!item.is_resolved && intr ? (
                        intr.kind === "user_input" ? (
                          <div style={{ marginTop: 10 }}>
                            <AskUserInterruptCard
                              interrupt={intr}
                              submitting={resolvingUid === intr.interrupt_uid}
                              onSubmit={(uid, _tcId, payload, status) =>
                                void handleResolveInterrupt(uid, { ...payload }, status)
                              }
                            />
                            <div style={{ marginTop: 8, display: "flex", justifyContent: "flex-end" }}>
                              <Popconfirm
                                title="确定直接取消这次挂起的运行吗？"
                                okText="确认取消"
                                cancelText="返回"
                                onConfirm={() => void handleCancelPendingRun(item.root_run_uid)}
                              >
                                <Button
                                  size="small"
                                  type="text"
                                  danger
                                  icon={<XCircle size={13} />}
                                  loading={cancellingRunUid === item.root_run_uid}
                                >
                                  取消本次运行
                                </Button>
                              </Popconfirm>
                            </div>
                          </div>
                        ) : (
                          <div className="yp-inbox-approval-body">
                            <div style={{ fontSize: 13, color: "var(--yp-color-text)" }}>
                              {intr.prompt_text || item.summary || "该操作需要您的人工审批确认后方可执行。"}
                            </div>
                            {reqToolName ? (
                              <div className="yp-inbox-tool-line">
                                <span style={{ color: "var(--yp-color-text-muted)" }}>目标工具：</span>
                                <code className="yp-mono">{reqToolName}</code>
                              </div>
                            ) : null}
                            {hasArgs ? (
                              <pre className="yp-inbox-args-pre">{JSON.stringify(reqArgs, null, 2)}</pre>
                            ) : null}
                            <div className="yp-inbox-card-actions">
                              <Space size={8} wrap>
                                <Button
                                  type="primary"
                                  size="small"
                                  loading={resolvingUid === intr.interrupt_uid}
                                  onClick={() =>
                                    void handleResolveInterrupt(intr.interrupt_uid, { approved: true }, "resolved")
                                  }
                                >
                                  批准并继续
                                </Button>
                                <Button
                                  danger
                                  size="small"
                                  loading={resolvingUid === intr.interrupt_uid}
                                  onClick={() =>
                                    void handleResolveInterrupt(intr.interrupt_uid, { approved: false }, "resolved")
                                  }
                                >
                                  拒绝执行
                                </Button>
                                <Popconfirm
                                  title="确定直接取消这次挂起的运行吗？"
                                  okText="确认取消"
                                  cancelText="返回"
                                  onConfirm={() => void handleCancelPendingRun(item.root_run_uid)}
                                >
                                  <Button
                                    size="small"
                                    type="text"
                                    loading={cancellingRunUid === item.root_run_uid}
                                  >
                                    取消本次运行
                                  </Button>
                                </Popconfirm>
                              </Space>
                            </div>
                          </div>
                        )
                      ) : (
                        <div className="yp-inbox-summary-text">
                          {intr?.resolution_payload && typeof intr.resolution_payload.answer_text === "string"
                            ? `批复记录：${intr.resolution_payload.answer_text}`
                            : item.summary || "该待办已处理完毕。"}
                        </div>
                      )}
                    </div>
                  );
                }

                if (item.category === "automation_delivery") {
                  const expanded = Boolean(expandedKeys[item.item_key]);
                  const durLabel = formatDurationMs(item.duration_ms);
                  return (
                    <div
                      key={item.item_key}
                      className={`yp-inbox-card is-delivery${!item.is_read ? " is-unread" : ""}`}
                    >
                      <div className="yp-inbox-card-head">
                        <Space size={8} wrap>
                          {!item.is_read ? <span className="yp-inbox-unread-dot" aria-label="未读" /> : null}
                          <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                            {formatTriggerLabel(item.trigger_type, item.schedule_trigger_type)}
                          </Tag>
                          <span className="yp-inbox-card-title">{item.title}</span>
                        </Space>
                        <span className="yp-inbox-time yp-mono">{item.created_at}</span>
                      </div>

                      <div className="yp-inbox-card-meta">
                        <span>Agent：{item.agent_name}</span>
                        {item.team_name ? (
                          <>
                            <span>·</span>
                            <span>团队：{item.team_name}</span>
                          </>
                        ) : null}
                        {item.model_display_name ? (
                          <>
                            <span>·</span>
                            <span className="yp-mono">{item.model_display_name}</span>
                          </>
                        ) : null}
                        {durLabel ? (
                          <>
                            <span>·</span>
                            <span className="yp-mono">{durLabel}</span>
                          </>
                        ) : null}
                        {item.total_tokens ? (
                          <>
                            <span>·</span>
                            <span className="yp-mono">{item.total_tokens.toLocaleString()} tok</span>
                          </>
                        ) : null}
                      </div>

                      {expanded ? (
                        <div className="yp-inbox-report-body yp-markdown">
                          <ReactMarkdown remarkPlugins={[remarkGfm]}>
                            {sanitizeAssistantMarkdown(item.full_markdown || item.summary || "")}
                          </ReactMarkdown>
                        </div>
                      ) : (
                        <div
                          className="yp-inbox-summary-text is-clickable"
                          onClick={() => handleToggleExpand(item)}
                        >
                          {item.summary || "任务已执行完成，点击展开查看完整报告。"}
                        </div>
                      )}

                      {item.artifacts.length > 0 ? (
                        <div style={{ marginTop: 10 }}>
                          <TurnArtifactCards
                            artifacts={item.artifacts}
                            onOpen={(art) => setPreviewArt(art)}
                            label={`交付产物 (${item.artifacts.length})`}
                          />
                        </div>
                      ) : null}

                      <div className="yp-inbox-card-actions">
                        <Space size={6} wrap>
                          <Button
                            size="small"
                            icon={expanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                            onClick={() => handleToggleExpand(item)}
                          >
                            {expanded ? "收起全文" : "展开全文"}
                          </Button>
                          <Button
                            size="small"
                            type="primary"
                            ghost
                            icon={<ArrowUpRight size={13} />}
                            onClick={() => navigate(`/chat?session=${encodeURIComponent(item.session_uid)}`)}
                          >
                            进入会话追问
                          </Button>
                          {item.workshop_project_uid ? (
                            <Button
                              size="small"
                              icon={<ArrowUpRight size={13} />}
                              onClick={() => navigate(`/workshop?project=${encodeURIComponent(item.workshop_project_uid!)}`)}
                            >
                              打开长文工坊
                            </Button>
                          ) : null}
                          {item.share ? (
                            <Tooltip title="复制免登录只读报告链接">
                              <Button
                                size="small"
                                icon={<Share2 size={13} />}
                                onClick={() => void handleCopyShareLink(item)}
                              >
                                复制公开报告
                              </Button>
                            </Tooltip>
                          ) : null}
                        </Space>
                        <Space size={4}>
                          {!item.is_archived ? (
                            <Tooltip title={item.is_read ? "标为未读" : "标为已读"}>
                              <Button
                                size="small"
                                type="text"
                                icon={item.is_read ? <Bell size={13} /> : <MailOpen size={13} />}
                                onClick={() =>
                                  void handleItemStateChange(item.item_key, { is_read: !item.is_read })
                                }
                              >
                                {item.is_read ? "未读" : "已读"}
                              </Button>
                            </Tooltip>
                          ) : null}
                          <Tooltip title={item.is_archived ? "移回收件箱" : "归档隐藏"}>
                            <Button
                              size="small"
                              type="text"
                              icon={item.is_archived ? <ArchiveRestore size={13} /> : <Archive size={13} />}
                              onClick={() =>
                                void handleItemStateChange(
                                  item.item_key,
                                  { is_archived: !item.is_archived },
                                  item.is_archived ? "已移回收件箱" : "已归档",
                                )
                              }
                            >
                              {item.is_archived ? "恢复" : "归档"}
                            </Button>
                          </Tooltip>
                        </Space>
                      </div>
                    </div>
                  );
                }

                // run_alert 异常告警卡片
                return (
                  <div
                    key={item.item_key}
                    className={`yp-inbox-card is-alert${!item.is_read ? " is-unread" : ""}`}
                  >
                    <div className="yp-inbox-card-head">
                      <Space size={8} wrap>
                        {!item.is_read ? <span className="yp-inbox-unread-dot is-danger" aria-label="未读" /> : null}
                        <StatusBadge value={item.run_state || "failed"} />
                        {item.failure_code ? (
                          <Tag color="red" className="yp-mono" style={{ marginInlineEnd: 0 }}>
                            {item.failure_code}
                          </Tag>
                        ) : null}
                        <span className="yp-inbox-card-title">{item.title}</span>
                      </Space>
                      <span className="yp-inbox-time yp-mono">{item.created_at}</span>
                    </div>

                    <div className="yp-inbox-card-meta">
                      <span>来源：{formatTriggerLabel(item.trigger_type, item.schedule_trigger_type)}</span>
                      <span>·</span>
                      <span>会话：{item.session_title}</span>
                      <span>·</span>
                      <span>Agent：{item.agent_name}</span>
                    </div>

                    <div className="yp-inbox-alert-box">
                      <AlertTriangle size={14} style={{ flexShrink: 0, marginTop: 2 }} />
                      <span>{item.summary}</span>
                    </div>

                    <div className="yp-inbox-card-actions">
                      <Space size={6} wrap>
                        {item.can_retry_task && item.scheduled_task_uid ? (
                          <Button
                            size="small"
                            type="primary"
                            icon={<Play size={13} />}
                            loading={retryingTaskUid === item.scheduled_task_uid}
                            onClick={() => void handleRetryScheduledTask(item)}
                          >
                            重新试跑任务
                          </Button>
                        ) : null}
                        {item.workshop_project_uid ? (
                          <Button
                            size="small"
                            type="primary"
                            icon={<ArrowUpRight size={13} />}
                            onClick={() => navigate(`/workshop?project=${encodeURIComponent(item.workshop_project_uid!)}`)}
                          >
                            前往工坊断点续跑
                          </Button>
                        ) : null}
                        <Button
                          size="small"
                          icon={<ArrowUpRight size={13} />}
                          onClick={() => navigate(`/chat?session=${encodeURIComponent(item.session_uid)}`)}
                        >
                          前往会话排查
                        </Button>
                        <Button
                          size="small"
                          type="text"
                          icon={<Eye size={13} />}
                          onClick={() => navigate("/runs")}
                        >
                          运行记录
                        </Button>
                      </Space>
                      <Space size={4}>
                        {!item.is_archived ? (
                          <Button
                            size="small"
                            type="text"
                            icon={item.is_read ? <Bell size={13} /> : <MailOpen size={13} />}
                            onClick={() =>
                              void handleItemStateChange(item.item_key, { is_read: !item.is_read })
                            }
                          >
                            {item.is_read ? "未读" : "已读"}
                          </Button>
                        ) : null}
                        <Button
                          size="small"
                          type="text"
                          icon={item.is_archived ? <ArchiveRestore size={13} /> : <Archive size={13} />}
                          onClick={() =>
                            void handleItemStateChange(
                              item.item_key,
                              { is_archived: !item.is_archived },
                              item.is_archived ? "已移回收件箱" : "已归档",
                            )
                          }
                        >
                          {item.is_archived ? "恢复" : "归档"}
                        </Button>
                      </Space>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {total > pageSize ? (
            <div style={{ marginTop: 18, display: "flex", justifyContent: "flex-end" }}>
              <Pagination
                current={page}
                pageSize={pageSize}
                total={total}
                showSizeChanger
                pageSizeOptions={[10, 20, 50]}
                showTotal={(t) => `共 ${t} 条`}
                onChange={(p, ps) => {
                  setPage(ps !== pageSize ? 1 : p);
                  setPageSize(ps);
                }}
              />
            </div>
          ) : null}
        </div>
      </div>

      <Suspense fallback={null}>
        <ArtifactPreviewDrawer artifact={previewArt} onClose={() => setPreviewArt(null)} />
      </Suspense>
    </div>
  );
}
