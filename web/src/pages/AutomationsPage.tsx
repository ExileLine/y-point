import {
  App as AntdApp,
  Button,
  Checkbox,
  Drawer,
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
  Activity,
  Bell,
  Bot,
  Clock,
  Copy,
  ExternalLink,
  History,
  KeyRound,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Send,
  Trash2,
  UsersRound,
  Webhook,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import {
  ApiError,
  createScheduledTask,
  deleteScheduledTask,
  fetchAgentTeams,
  fetchAutomationStatus,
  fetchScheduledTaskRuns,
  fetchScheduledTasks,
  isEmbeddingModel,
  request,
  rotateAutomationInboundToken,
  testScheduledTaskWebhook,
  triggerScheduledTask,
  updateScheduledTask,
  type AgentItem,
  type AgentTeamItem,
  type AutomationStatus,
  type ModelConfigItem,
  type PaginatedResult,
  type RunSummaryItem,
  type ScheduledSessionMode,
  type ScheduledTaskItem,
  type ScheduledTaskPayload,
  type ScheduledTriggerType,
  type WebhookChannelType,
  type WebhookNotifyPolicy,
} from "../api";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

const CRON_PRESETS: Array<{ label: string; expr: string }> = [
  { label: "每天 08:30", expr: "30 8 * * *" },
  { label: "工作日 09:00", expr: "0 9 * * 1-5" },
  { label: "每周五 17:00", expr: "0 17 * * 5" },
  { label: "每小时整点", expr: "0 * * * *" },
  { label: "每 30 分钟", expr: "*/30 * * * *" },
];

const WEBHOOK_CHANNEL_LABELS: Record<string, { label: string; color: string }> = {
  none: { label: "不推送", color: "default" },
  feishu: { label: "飞书机器人", color: "blue" },
  wecom: { label: "企业微信", color: "green" },
  dingtalk: { label: "钉钉机器人", color: "cyan" },
  slack: { label: "Slack", color: "purple" },
  custom: { label: "自定义 Webhook", color: "geekblue" },
};

const NOTIFY_POLICY_LABELS: Record<string, string> = {
  always: "每次推送",
  on_error: "仅异常推送",
  on_keyword: "命中关键词推送",
};

interface AutomationFormValues {
  name: string;
  description?: string;
  agent_uid: string;
  team_uid?: string | null;
  model_uid?: string | null;
  extra_subagent_uids?: string[];
  prompt: string;
  thinking_mode: "disabled" | "auto" | "enabled";
  enable_web_search: boolean;
  session_mode: ScheduledSessionMode;
  trigger_type: ScheduledTriggerType;
  cron_expression?: string;
  interval_minutes?: number;
  run_at?: string;
  timezone: string;
  inbound_secret?: string;
  clear_inbound_secret?: boolean;
  webhook_type: WebhookChannelType;
  webhook_url?: string;
  webhook_secret?: string;
  clear_webhook_secret?: boolean;
  notify_policy: WebhookNotifyPolicy;
  notify_keywords?: string[];
  apply_model_to_subagents?: boolean;
  auto_share_on_notify?: boolean;
  share_expires_in_days?: number | null;
  is_enabled: boolean;
}

function formatScheduleBadge(task: ScheduledTaskItem): string {
  if (task.trigger_type === "webhook") {
    return "外部事件 · Webhook";
  }
  if (task.trigger_type === "cron") {
    return `Cron · ${task.cron_expression || "-"}`;
  }
  if (task.trigger_type === "interval") {
    return `每 ${task.interval_minutes || "-"} 分钟`;
  }
  return `单次 · ${task.run_at || "-"}`;
}

function renderRunStatePill(state: string | null | undefined, isRunningNow?: boolean) {
  if (isRunningNow || state === "running" || state === "queued") {
    return (
      <span className="yp-status-pill is-info">
        <span className="yp-status-dot" aria-hidden="true" />
        <span>执行中</span>
      </span>
    );
  }
  if (state === "completed") {
    return (
      <span className="yp-status-pill is-success">
        <span className="yp-status-dot" aria-hidden="true" />
        <span>成功</span>
      </span>
    );
  }
  if (state === "failed" || state === "timed_out") {
    return (
      <span className="yp-status-pill is-error">
        <span className="yp-status-dot" aria-hidden="true" />
        <span>{state === "timed_out" ? "超时" : "失败"}</span>
      </span>
    );
  }
  if (state === "cancelled") {
    return (
      <span className="yp-status-pill is-warning">
        <span className="yp-status-dot" aria-hidden="true" />
        <span>已取消</span>
      </span>
    );
  }
  return (
    <span className="yp-status-pill is-default">
      <span className="yp-status-dot" aria-hidden="true" />
      <span>尚未运行</span>
    </span>
  );
}

function renderNotifyPill(status: string | null | undefined, err: string | null | undefined) {
  if (!status) return null;
  if (status === "sent") {
    return (
      <Tag color="success" style={{ marginInlineEnd: 0, fontSize: 11 }}>
        推送成功
      </Tag>
    );
  }
  if (status === "failed") {
    return (
      <Tooltip title={err || "Webhook 推送失败"}>
        <Tag color="error" style={{ marginInlineEnd: 0, fontSize: 11 }}>
          推送失败
        </Tag>
      </Tooltip>
    );
  }
  if (status === "skipped") {
    return (
      <Tag style={{ marginInlineEnd: 0, fontSize: 11 }}>
        策略跳过推送
      </Tag>
    );
  }
  return null;
}

export default function AutomationsPage() {
  const navigate = useNavigate();
  const { message } = AntdApp.useApp();

  const [status, setStatus] = useState<AutomationStatus | null>(null);
  const [tasks, setTasks] = useState<ScheduledTaskItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [agents, setAgents] = useState<AgentItem[]>([]);
  const [teams, setTeams] = useState<AgentTeamItem[]>([]);
  const [models, setModels] = useState<ModelConfigItem[]>([]);
  const [hookModalTask, setHookModalTask] = useState<ScheduledTaskItem | null>(null);
  const [rotatingHookUid, setRotatingHookUid] = useState<string | null>(null);

  const [searchText, setSearchText] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const debouncedSearch = useDebouncedValue(searchText, 300);
  const prevSearchRef = useRef("");

  const [modalOpen, setModalOpen] = useState(false);
  const [editingTask, setEditingTask] = useState<ScheduledTaskItem | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm<AutomationFormValues>();

  const [triggeringUid, setTriggeringUid] = useState<string | null>(null);
  const [testingWebhookUid, setTestingWebhookUid] = useState<string | null>(null);
  const [togglingUid, setTogglingUid] = useState<string | null>(null);

  const [runsDrawerTask, setRunsDrawerTask] = useState<ScheduledTaskItem | null>(null);
  const [runsLoading, setRunsLoading] = useState(false);
  const [taskRuns, setTaskRuns] = useState<RunSummaryItem[]>([]);

  const watchedTriggerType = Form.useWatch("trigger_type", form) || "cron";
  const watchedWebhookType = Form.useWatch("webhook_type", form) || "none";
  const watchedNotifyPolicy = Form.useWatch("notify_policy", form) || "always";
  const watchedAgentUid = Form.useWatch("agent_uid", form);
  const watchedModelUid = Form.useWatch("model_uid", form);
  const watchedAutoShare = Boolean(Form.useWatch("auto_share_on_notify", form));

  useEffect(() => {
    const trimmed = debouncedSearch.trim();
    if (trimmed === prevSearchRef.current) return;
    prevSearchRef.current = trimmed;
    setAppliedQuery(trimmed);
  }, [debouncedSearch]);

  const loadData = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      try {
        const [st, list] = await Promise.all([
          fetchAutomationStatus(),
          fetchScheduledTasks(appliedQuery || undefined),
        ]);
        setStatus(st);
        setTasks(list);
      } catch (err) {
        if (!silent) {
          message.error(err instanceof ApiError ? err.message : "加载定时自动化任务失败");
        }
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [appliedQuery, message],
  );

  const loadMetaOptions = useCallback(async () => {
    const [agResult, modResult, teamResult] = await Promise.allSettled([
      request<PaginatedResult<AgentItem>>("/api/v1/agents?page=1&page_size=100"),
      request<PaginatedResult<ModelConfigItem>>("/api/v1/llm/models?page=1&page_size=100"),
      fetchAgentTeams({ page_size: 100 }),
    ]);
    if (agResult.status === "fulfilled") {
      setAgents((agResult.value.items || []).filter((a) => a.is_enabled));
    } else {
      const err = agResult.reason;
      message.error(err instanceof ApiError ? err.message : "加载可用 Agent 列表失败");
    }
    if (modResult.status === "fulfilled") {
      setModels((modResult.value.items || []).filter((m) => m.is_enabled && !isEmbeddingModel(m)));
    } else {
      const err = modResult.reason;
      message.error(err instanceof ApiError ? err.message : "加载可用模型列表失败");
    }
    if (teamResult.status === "fulfilled") {
      setTeams((teamResult.value.items || []).filter((t) => t.is_enabled));
    }
  }, [message]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    void loadMetaOptions();
  }, [loadMetaOptions]);

  const hasRunningTask = useMemo(() => tasks.some((t) => t.is_running_now), [tasks]);

  useEffect(() => {
    if (!hasRunningTask) return;
    const timer = window.setInterval(() => {
      void loadData(true);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasRunningTask, loadData]);

  const agentNameMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const a of agents) {
      map.set(a.agent_uid, a.name);
    }
    return map;
  }, [agents]);

  const kpis = useMemo(() => {
    const total = tasks.length;
    const enabled = tasks.filter((t) => t.is_enabled).length;
    const totalRuns = tasks.reduce((acc, t) => acc + (t.run_count || 0), 0);
    const failed = tasks.filter(
      (t) => t.last_run_state === "failed" || t.last_run_state === "timed_out" || t.last_notify_status === "failed",
    ).length;
    return { total, enabled, totalRuns, failed };
  }, [tasks]);

  const openCreateModal = () => {
    if (agents.length === 0 || models.length === 0) {
      void loadMetaOptions();
    }
    setEditingTask(null);
    form.resetFields();
    const defaultAgent = agents.find((a) => a.is_default) || agents[0];
    form.setFieldsValue({
      name: "",
      description: "",
      agent_uid: defaultAgent?.agent_uid,
      team_uid: null,
      model_uid: null,
      apply_model_to_subagents: true,
      extra_subagent_uids: [],
      prompt: "",
      thinking_mode: "auto",
      enable_web_search: true,
      session_mode: "new_session",
      trigger_type: "cron",
      cron_expression: "30 8 * * *",
      interval_minutes: 60,
      run_at: "",
      timezone: "Asia/Shanghai",
      inbound_secret: "",
      clear_inbound_secret: false,
      webhook_type: "none",
      webhook_url: "",
      webhook_secret: "",
      clear_webhook_secret: false,
      notify_policy: "always",
      notify_keywords: [],
      auto_share_on_notify: false,
      share_expires_in_days: 7,
      is_enabled: true,
    });
    setModalOpen(true);
  };

  const openEditModal = (task: ScheduledTaskItem) => {
    if (agents.length === 0 || models.length === 0) {
      void loadMetaOptions();
    }
    setEditingTask(task);
    form.resetFields();
    form.setFieldsValue({
      name: task.name,
      description: task.description || "",
      agent_uid: task.agent_uid,
      team_uid: task.team_uid || null,
      model_uid: task.model_uid || null,
      apply_model_to_subagents: task.apply_model_to_subagents !== false,
      extra_subagent_uids: task.extra_subagent_uids || [],
      prompt: task.prompt,
      thinking_mode: (task.thinking_mode as "disabled" | "auto" | "enabled") || "auto",
      enable_web_search: Boolean(task.enable_web_search),
      session_mode: (task.session_mode as ScheduledSessionMode) || "new_session",
      trigger_type: (task.trigger_type as ScheduledTriggerType) || "cron",
      cron_expression: task.cron_expression || "30 8 * * *",
      interval_minutes: task.interval_minutes || 60,
      run_at: task.run_at || "",
      timezone: task.timezone || "Asia/Shanghai",
      inbound_secret: "",
      clear_inbound_secret: false,
      webhook_type: (task.webhook_type as WebhookChannelType) || "none",
      webhook_url: "",
      webhook_secret: "",
      clear_webhook_secret: false,
      notify_policy: (task.notify_policy as WebhookNotifyPolicy) || "always",
      notify_keywords: task.notify_keywords || [],
      auto_share_on_notify: Boolean(task.auto_share_on_notify),
      share_expires_in_days: task.share_expires_in_days ?? 7,
      is_enabled: Boolean(task.is_enabled),
    });
    setModalOpen(true);
  };

  const handleSubmitModal = async () => {
    try {
      const values = await form.validateFields();
      setSubmitting(true);

      const payload: ScheduledTaskPayload = {
        name: values.name.trim(),
        description: (values.description || "").trim(),
        agent_uid: values.agent_uid,
        team_uid: values.team_uid || null,
        model_uid: values.model_uid || null,
        apply_model_to_subagents: values.apply_model_to_subagents !== false,
        extra_subagent_uids: (values.extra_subagent_uids || []).filter((uid) => uid !== values.agent_uid),
        prompt: values.prompt.trim(),
        thinking_mode: values.thinking_mode || "auto",
        enable_web_search: Boolean(values.enable_web_search),
        session_mode: values.session_mode || "new_session",
        trigger_type: values.trigger_type,
        cron_expression: values.trigger_type === "cron" ? (values.cron_expression || "").trim() : null,
        interval_minutes: values.trigger_type === "interval" ? Number(values.interval_minutes || 60) : null,
        run_at: values.trigger_type === "date" ? (values.run_at || "").trim() : null,
        timezone: (values.timezone || "Asia/Shanghai").trim() || "Asia/Shanghai",
        webhook_type: values.webhook_type || "none",
        notify_policy: values.notify_policy || "always",
        notify_keywords: values.notify_policy === "on_keyword" ? values.notify_keywords || [] : [],
        auto_share_on_notify: values.webhook_type !== "none" ? Boolean(values.auto_share_on_notify) : false,
        share_expires_in_days:
          values.webhook_type !== "none" && values.auto_share_on_notify
            ? (values.share_expires_in_days ?? 7)
            : 7,
        is_enabled: Boolean(values.is_enabled),
      };

      const cleanInboundSecret = (values.inbound_secret || "").trim();
      if (values.trigger_type === "webhook") {
        if (cleanInboundSecret) {
          payload.inbound_secret = cleanInboundSecret;
        } else if (editingTask && values.clear_inbound_secret) {
          payload.clear_inbound_secret = true;
        }
      }

      const cleanUrl = (values.webhook_url || "").trim();
      const cleanSecret = (values.webhook_secret || "").trim();
      if (values.webhook_type !== "none") {
        if (cleanUrl) {
          payload.webhook_url = cleanUrl;
        }
        if (cleanSecret) {
          payload.webhook_secret = cleanSecret;
        } else if (editingTask && values.clear_webhook_secret) {
          payload.clear_webhook_secret = true;
        }
      } else {
        payload.webhook_url = "";
        payload.clear_webhook_secret = true;
      }

      if (editingTask) {
        const updated = await updateScheduledTask(editingTask.task_uid, payload);
        message.success("自动化任务已更新并同步");
        if (updated.trigger_type === "webhook" && updated.inbound_webhook_path && !editingTask.inbound_webhook_path) {
          setHookModalTask(updated);
        }
      } else {
        const created = await createScheduledTask(payload);
        message.success(
          created.trigger_type === "webhook"
            ? "外部事件触发任务已创建，已生成专属回调地址"
            : "定时任务已创建并加入调度队列",
        );
        if (created.trigger_type === "webhook" && created.inbound_webhook_path) {
          setHookModalTask(created);
        }
      }

      setModalOpen(false);
      setEditingTask(null);
      await loadData();
    } catch (err) {
      if (err && typeof err === "object" && "errorFields" in err) {
        return;
      }
      message.error(err instanceof ApiError ? err.message : "保存定时任务失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleToggleEnabled = async (task: ScheduledTaskItem, checked: boolean) => {
    setTogglingUid(task.task_uid);
    try {
      await updateScheduledTask(task.task_uid, { is_enabled: checked });
      message.success(checked ? `已启用「${task.name}」调度` : `已暂停「${task.name}」调度`);
      await loadData(true);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "更新调度状态失败");
    } finally {
      setTogglingUid(null);
    }
  };

  const handleDelete = async (task: ScheduledTaskItem) => {
    try {
      await deleteScheduledTask(task.task_uid);
      message.success(`已删除定时任务「${task.name}」`);
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除定时任务失败");
    }
  };

  const handleTriggerNow = async (task: ScheduledTaskItem) => {
    setTriggeringUid(task.task_uid);
    try {
      const res = await triggerScheduledTask(task.task_uid, false);
      message.success(`已触发执行（Run ${res.run_uid.slice(0, 12)}），执行完成后将自动更新摘要与推送状态`);
      await loadData(true);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "触发定时任务失败");
    } finally {
      setTriggeringUid(null);
    }
  };

  const handleTestWebhook = async (task: ScheduledTaskItem) => {
    setTestingWebhookUid(task.task_uid);
    try {
      const res = await testScheduledTaskWebhook(task.task_uid);
      if (res.ok) {
        const ch = res.channel || task.webhook_type;
        message.success(`群机器人测试消息发送成功（${WEBHOOK_CHANNEL_LABELS[ch]?.label || ch}）`);
      } else {
        message.warning(res.error || "群机器人测试推送未通过");
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "测试 Webhook 推送失败");
    } finally {
      setTestingWebhookUid(null);
    }
  };

  const handleRotateInboundToken = async (task: ScheduledTaskItem) => {
    setRotatingHookUid(task.task_uid);
    try {
      const updated = await rotateAutomationInboundToken(task.task_uid);
      setHookModalTask(updated);
      message.success("回调令牌已重置，旧回调地址已立即失效");
      await loadData(true);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "重置回调令牌失败");
    } finally {
      setRotatingHookUid(null);
    }
  };

  const copyText = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      message.success(`已复制${label}`);
    } catch {
      message.warning(`复制${label}失败，请手动选中复制`);
    }
  };

  const openRunsDrawer = async (task: ScheduledTaskItem) => {
    setRunsDrawerTask(task);
    setTaskRuns([]);
    setRunsLoading(true);
    try {
      const runs = await fetchScheduledTaskRuns(task.task_uid, 30);
      setTaskRuns(runs);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载任务执行历史失败");
    } finally {
      setRunsLoading(false);
    }
  };

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">定时自动化任务（Automations）</h1>
            <p className="yp-page-subtitle">
              配置无人值守的自动化 Agent / 智能体团队任务，支持 Cron / 固定间隔 / 单次定时与外部事件（Inbound Webhook）触发，并自动推送至飞书、企微、钉钉、Slack 或自定义 Webhook。
            </p>
          </div>
          <Space size={8} wrap>
            <Tooltip
              title={
                status?.scheduler_running
                  ? `后台 APScheduler 正在运行，当前挂载 ${status.active_jobs_count} 个定时任务（${status.timezone}）`
                  : "后端调度器尚未运行（可开启 SCHEDULER_ENABLED=True 或独立启动 python -m app.tasks.scheduler），当前仍可手动点击「立即运行」试跑"
              }
            >
              <span className={`yp-status-pill ${status?.scheduler_running ? "is-success" : "is-warning"}`}>
                <span className="yp-status-dot" aria-hidden="true" />
                <span>
                  {status?.scheduler_running
                    ? `调度器运行中 · ${status.active_jobs_count} 个作业`
                    : "调度器未启用"}
                </span>
              </span>
            </Tooltip>
            <Button
              icon={<RefreshCw size={14} />}
              loading={loading}
              onClick={() => {
                void loadData();
                void loadMetaOptions();
              }}
            >
              刷新
            </Button>
            <Button type="primary" icon={<Plus size={14} />} onClick={openCreateModal}>
              新建定时任务
            </Button>
          </Space>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
          <div className="yp-kpi-grid">
            <div className="yp-kpi-card">
              <div className="yp-kpi-label">
                <span>定时任务总数</span>
                <Clock size={14} style={{ color: "var(--yp-color-text-muted)" }} />
              </div>
              <div className="yp-kpi-value">{kpis.total}</div>
              <div className="yp-kpi-sub">支持无人值守安全护栏（禁人工拦截）</div>
            </div>

            <div className="yp-kpi-card">
              <div className="yp-kpi-label">
                <span>已启用调度</span>
                <span className="yp-status-pill is-success">
                  <span className="yp-status-dot" aria-hidden="true" />
                  <span>{kpis.total > 0 ? `${Math.round((kpis.enabled / kpis.total) * 100)}%` : "0%"}</span>
                </span>
              </div>
              <div className="yp-kpi-value">
                {kpis.enabled} / {kpis.total}
              </div>
              <div className="yp-kpi-bar">
                <div
                  className="yp-kpi-bar-fill is-success"
                  style={{ width: `${kpis.total > 0 ? Math.round((kpis.enabled / kpis.total) * 100) : 0}%` }}
                />
              </div>
              <div className="yp-kpi-sub">自动同步至 APScheduler 内存作业</div>
            </div>

            <div className="yp-kpi-card">
              <div className="yp-kpi-label">
                <span>累计自动执行</span>
                <Activity size={14} style={{ color: "var(--yp-color-text-muted)" }} />
              </div>
              <div className="yp-kpi-value">{kpis.totalRuns} 次</div>
              <div className="yp-kpi-sub">每次运行完整落库并保留产物与运行树</div>
            </div>

            <div className="yp-kpi-card">
              <div className="yp-kpi-label">
                <span>最近异常 / 推送失败</span>
                {kpis.failed > 0 ? (
                  <span className="yp-status-pill is-warning">
                    <span className="yp-status-dot" aria-hidden="true" />
                    <span>需关注</span>
                  </span>
                ) : null}
              </div>
              <div className="yp-kpi-value">{kpis.failed}</div>
              <div className="yp-kpi-sub">含最近执行失败、超时或群推送失败</div>
            </div>
          </div>

          <div className="yp-section-card">
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 10,
                marginBottom: 14,
              }}
            >
              <div style={{ fontWeight: 500, fontSize: 14 }}>自动化任务清单</div>
              <Input.Search
                allowClear
                placeholder="搜索任务名称、说明或 Prompt 指令"
                style={{ width: 280 }}
                value={searchText}
                onChange={(e) => {
                  const v = e.target.value;
                  setSearchText(v);
                  if (!v.trim() && appliedQuery) {
                    setAppliedQuery("");
                  }
                }}
                onSearch={(v) => setAppliedQuery(v.trim())}
              />
            </div>

            {loading ? (
              <div style={{ display: "flex", justifyContent: "center", padding: "48px 0" }}>
                <Spin />
              </div>
            ) : tasks.length === 0 ? (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={appliedQuery ? "没有匹配的定时任务" : "还没有配置定时自动化任务"}
                style={{ padding: "36px 0" }}
              >
                {!appliedQuery ? (
                  <Button type="primary" icon={<Plus size={14} />} onClick={openCreateModal}>
                    创建第一个定时任务
                  </Button>
                ) : null}
              </Empty>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {tasks.map((task) => {
                  const whInfo = WEBHOOK_CHANNEL_LABELS[task.webhook_type] || WEBHOOK_CHANNEL_LABELS.none;
                  return (
                    <div
                      key={task.task_uid}
                      style={{
                        border: "1px solid var(--yp-color-border)",
                        borderRadius: "var(--yp-radius-lg)",
                        background: "var(--yp-color-surface-subtle)",
                        padding: "14px 16px",
                        display: "flex",
                        flexDirection: "column",
                        gap: 10,
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          flexWrap: "wrap",
                          alignItems: "flex-start",
                          justifyContent: "space-between",
                          gap: 12,
                        }}
                      >
                        <div style={{ flex: 1, minWidth: 260, display: "flex", flexDirection: "column", gap: 6 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <span style={{ fontWeight: 600, fontSize: 14.5, color: "var(--yp-color-text)" }}>
                              {task.name}
                            </span>
                            {renderRunStatePill(task.last_run_state, task.is_running_now)}
                            {renderNotifyPill(task.last_notify_status, task.last_notify_error)}
                            <Tag
                              color={task.trigger_type === "webhook" ? "purple" : "default"}
                              className="yp-mono"
                              style={{ marginInlineEnd: 0, fontSize: 11 }}
                            >
                              {formatScheduleBadge(task)}
                            </Tag>
                            {task.team_name ? (
                              <Tag color="geekblue" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                                <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                                  <UsersRound size={11} />
                                  {task.team_name}
                                </span>
                              </Tag>
                            ) : null}
                            <Tag color={whInfo.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                              <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                                <Bell size={11} />
                                {whInfo.label}
                                {task.webhook_type !== "none"
                                  ? ` · ${NOTIFY_POLICY_LABELS[task.notify_policy] || task.notify_policy}`
                                  : ""}
                              </span>
                            </Tag>
                          </div>

                          {task.description ? (
                            <div style={{ fontSize: 12.5, color: "var(--yp-color-text-secondary)" }}>
                              {task.description}
                            </div>
                          ) : null}

                          <div
                            style={{
                              fontSize: 12.5,
                              color: "var(--yp-color-text-secondary)",
                              background: "var(--yp-color-surface)",
                              border: "1px solid var(--yp-color-border)",
                              borderRadius: "var(--yp-radius-md)",
                              padding: "8px 10px",
                              whiteSpace: "pre-wrap",
                              wordBreak: "break-word",
                              maxHeight: 74,
                              overflow: "hidden",
                            }}
                          >
                            {task.prompt}
                          </div>

                          <div
                            style={{
                              display: "flex",
                              flexWrap: "wrap",
                              alignItems: "center",
                              gap: 10,
                              fontSize: 12,
                              color: "var(--yp-color-text-muted)",
                            }}
                          >
                            <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                              <Bot size={13} />
                              <span>Agent：{task.agent_name}</span>
                            </span>
                            {task.extra_subagent_uids.length > 0 ? (
                              <span>
                                协同子 Agent：
                                {task.extra_subagent_uids
                                  .map((uid) => `@${agentNameMap.get(uid) || uid.slice(0, 8)}`)
                                  .join(" ")}
                              </span>
                            ) : null}
                            <span>
                              会话：{task.session_mode === "fixed_session" ? "复用固定长会话" : "每次新建会话"}
                            </span>
                            <span>
                              联网：{task.enable_web_search ? "已开启" : "已关闭"}
                            </span>
                            <span className="yp-mono">
                              {task.trigger_type === "webhook"
                                ? `触发方式：外部 HTTP POST${task.has_inbound_secret ? "（HMAC 验签）" : ""}`
                                : `下次执行：${task.is_enabled ? task.next_run_at || "待调度" : "已暂停"}`}
                            </span>
                            <span className="yp-mono">
                              已执行：{task.run_count} 次{task.last_run_at ? `（最近 ${task.last_run_at}）` : ""}
                            </span>
                            {task.webhook_url_masked ? (
                              <span className="yp-mono">推送目标：{task.webhook_url_masked}</span>
                            ) : null}
                          </div>

                          {task.last_run_summary ? (
                            <div
                              style={{
                                fontSize: 12,
                                color:
                                  task.last_run_state === "failed" || task.last_run_state === "timed_out"
                                    ? "var(--yp-color-error-text)"
                                    : "var(--yp-color-text-secondary)",
                                borderLeft: "2px solid var(--yp-color-border)",
                                paddingLeft: 8,
                                overflow: "hidden",
                                textOverflow: "ellipsis",
                                display: "-webkit-box",
                                WebkitLineClamp: 2,
                                WebkitBoxOrient: "vertical",
                              }}
                            >
                              最近摘要：{task.last_run_summary}
                            </div>
                          ) : null}
                        </div>

                        <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 8 }}>
                          <Space size={8}>
                            <Tooltip title={task.is_enabled ? "暂停定时调度" : "启用定时调度"}>
                              <Switch
                                size="small"
                                checked={task.is_enabled}
                                loading={togglingUid === task.task_uid}
                                disabled={!task.can_manage}
                                onChange={(checked) => void handleToggleEnabled(task, checked)}
                              />
                            </Tooltip>
                            <Button
                              size="small"
                              type="primary"
                              icon={<Play size={12} />}
                              loading={triggeringUid === task.task_uid}
                              disabled={!task.can_manage || task.is_running_now}
                              onClick={() => void handleTriggerNow(task)}
                            >
                              立即运行
                            </Button>
                            {task.trigger_type === "webhook" && task.inbound_webhook_path ? (
                              <Button
                                size="small"
                                icon={<Webhook size={12} />}
                                onClick={() => setHookModalTask(task)}
                              >
                                回调地址
                              </Button>
                            ) : null}
                            {task.webhook_type !== "none" && task.has_webhook_url ? (
                              <Button
                                size="small"
                                icon={<Send size={12} />}
                                loading={testingWebhookUid === task.task_uid}
                                disabled={!task.can_manage}
                                onClick={() => void handleTestWebhook(task)}
                              >
                                测试推送
                              </Button>
                            ) : null}
                          </Space>

                          <Space size={6}>
                            <Button
                              size="small"
                              icon={<History size={12} />}
                              onClick={() => void openRunsDrawer(task)}
                            >
                              执行记录
                            </Button>
                            {task.last_session_uid ? (
                              <Button
                                size="small"
                                icon={<ExternalLink size={12} />}
                                onClick={() => navigate(`/chat?session=${task.last_session_uid}`)}
                              >
                                查看最近对话
                              </Button>
                            ) : null}
                            {task.can_manage ? (
                              <>
                                <Button
                                  size="small"
                                  icon={<Pencil size={12} />}
                                  onClick={() => openEditModal(task)}
                                >
                                  编辑
                                </Button>
                                <Popconfirm
                                  title="确认删除该定时任务？"
                                  description="删除后将立即从调度器注销，历史运行记录与对话仍保留。"
                                  okText="删除"
                                  cancelText="取消"
                                  okButtonProps={{ danger: true }}
                                  onConfirm={() => void handleDelete(task)}
                                >
                                  <Button size="small" danger icon={<Trash2 size={12} />} />
                                </Popconfirm>
                              </>
                            ) : null}
                          </Space>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      </div>

      <Modal
        title={editingTask ? `编辑定时任务 · ${editingTask.name}` : "新建定时自动化任务"}
        open={modalOpen}
        width={760}
        destroyOnHidden
        okText={editingTask ? "保存修改" : "创建任务"}
        cancelText="取消"
        confirmLoading={submitting}
        onOk={() => void handleSubmitModal()}
        onCancel={() => {
          setModalOpen(false);
          setEditingTask(null);
        }}
      >
        <Form form={form} layout="vertical" style={{ marginTop: 12 }}>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Form.Item
              name="name"
              label="任务名称"
              rules={[{ required: true, message: "请输入任务名称" }]}
            >
              <Input placeholder="例如：每日 AI 行业早报 / 竞品价格巡检" maxLength={128} />
            </Form.Item>
            <Form.Item name="description" label="任务说明（可选）">
              <Input placeholder="简述该自动化任务的用途与产出" maxLength={300} />
            </Form.Item>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Form.Item
              name="agent_uid"
              label="执行 Agent"
              rules={[{ required: true, message: "请选择执行 Agent" }]}
            >
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="选择目标 Agent"
                options={agents.map((a) => ({
                  value: a.agent_uid,
                  label: `${a.name} (${a.code})`,
                }))}
              />
            </Form.Item>
            <Form.Item name="model_uid" label="指定模型（留空跟随 Agent 默认模型）">
              <Select
                allowClear
                showSearch
                optionFilterProp="label"
                placeholder="跟随 Agent 默认模型"
                options={models.map((m) => ({
                  value: m.model_uid,
                  label: `${m.display_name} (${m.model_code})`,
                }))}
              />
            </Form.Item>
          </div>

          {watchedModelUid ? (
            <Form.Item
              name="apply_model_to_subagents"
              valuePropName="checked"
              style={{ marginTop: -8, marginBottom: 14 }}
            >
              <Checkbox>指定模型时同步覆盖团队成员与协同子 Agent 模型</Checkbox>
            </Form.Item>
          ) : null}

          <Form.Item
            name="team_uid"
            label="绑定智能体团队（可选，按团队 SOP / 门下省质检协作执行）"
            extra="选择团队后，任务触发时将按该团队配置的协作模式（自由协调 / 顺序接力 SOP / 并行+门下省质检）运行。"
          >
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="留空则按下方单个 Agent 执行"
              onChange={(val) => {
                if (val) {
                  const matched = teams.find((t) => t.team_uid === val);
                  if (matched?.coordinator_agent_uid) {
                    form.setFieldValue("agent_uid", matched.coordinator_agent_uid);
                  }
                }
              }}
              options={teams.map((t) => ({
                value: t.team_uid,
                label: `${t.name}（${t.members.length} 位成员）`,
              }))}
            />
          </Form.Item>

          <Form.Item name="extra_subagent_uids" label="指定协同子 Agent（可选，相当于默认 @ 指定）">
            <Select
              mode="multiple"
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="可选：为该定时任务固定挂载协同子 Agent"
              options={agents
                .filter((a) => a.agent_uid !== watchedAgentUid)
                .map((a) => ({
                  value: a.agent_uid,
                  label: `@${a.name} (${a.code})`,
                }))}
            />
          </Form.Item>

          <Form.Item
            name="prompt"
            label="自动执行指令（Prompt）"
            rules={[{ required: true, message: "请输入定时触发时发送给 Agent 的指令" }]}
            extra="提示：定时任务运行在无人值守模式，系统会自动禁用 ask_user 人工反问与高风险人工审批拦截，确保定时流畅完成。"
          >
            <Input.TextArea
              rows={4}
              placeholder="例如：联网检索过去 24 小时 AI Agent 开源生态最重要 5 条动态，提炼核心亮点与链接，输出结构化中文早报。"
            />
          </Form.Item>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 12 }}>
            <Form.Item name="thinking_mode" label="深度思考模式">
              <Select
                options={[
                  { value: "auto", label: "自动 (auto)" },
                  { value: "enabled", label: "开启深度思考 (enabled)" },
                  { value: "disabled", label: "关闭 (disabled)" },
                ]}
              />
            </Form.Item>
            <Form.Item name="session_mode" label="会话复用策略">
              <Select
                options={[
                  { value: "new_session", label: "每次新建独立会话（推荐）" },
                  { value: "fixed_session", label: "复用固定长会话（保留上下文）" },
                ]}
              />
            </Form.Item>
            <Form.Item name="enable_web_search" label="开启内置联网搜索" valuePropName="checked">
              <Switch checkedChildren="开启" unCheckedChildren="关闭" />
            </Form.Item>
          </div>

          <div
            style={{
              padding: 12,
              borderRadius: "var(--yp-radius-md)",
              border: "1px solid var(--yp-color-border)",
              background: "var(--yp-color-surface-subtle)",
              marginBottom: 16,
            }}
          >
            <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>调度触发规则</div>
            <Form.Item name="trigger_type" style={{ marginBottom: 12 }}>
              <Segmented
                options={[
                  { label: "Cron 表达式", value: "cron" },
                  { label: "固定间隔（分钟）", value: "interval" },
                  { label: "单次指定时间", value: "date" },
                  { label: "外部事件（Webhook）", value: "webhook" },
                ]}
              />
            </Form.Item>

            {watchedTriggerType === "cron" ? (
              <>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 10 }}>
                  {CRON_PRESETS.map((p) => (
                    <Button
                      key={p.expr}
                      size="small"
                      onClick={() => form.setFieldValue("cron_expression", p.expr)}
                    >
                      {p.label}（{p.expr}）
                    </Button>
                  ))}
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr", gap: 12 }}>
                  <Form.Item
                    name="cron_expression"
                    label="5 段标准 Cron（分 时 日 月 周）"
                    rules={[{ required: true, message: "请输入 5 段 Cron 表达式" }]}
                    style={{ marginBottom: 0 }}
                  >
                    <Input className="yp-mono" placeholder="30 8 * * *" />
                  </Form.Item>
                  <Form.Item name="timezone" label="时区" style={{ marginBottom: 0 }}>
                    <Input placeholder="Asia/Shanghai" />
                  </Form.Item>
                </div>
              </>
            ) : null}

            {watchedTriggerType === "interval" ? (
              <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr", gap: 12 }}>
                <Form.Item
                  name="interval_minutes"
                  label="执行间隔（分钟，1 ~ 10080）"
                  rules={[{ required: true, message: "请输入间隔分钟数" }]}
                  style={{ marginBottom: 0 }}
                >
                  <InputNumber min={1} max={10080} style={{ width: "100%" }} />
                </Form.Item>
                <Form.Item name="timezone" label="时区" style={{ marginBottom: 0 }}>
                  <Input placeholder="Asia/Shanghai" />
                </Form.Item>
              </div>
            ) : null}

            {watchedTriggerType === "date" ? (
              <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr", gap: 12 }}>
                <Form.Item
                  name="run_at"
                  label="单次执行时间（YYYY-MM-DD HH:MM:SS）"
                  rules={[{ required: true, message: "请输入执行时间" }]}
                  style={{ marginBottom: 0 }}
                >
                  <Input className="yp-mono" placeholder="2026-12-31 09:00:00" />
                </Form.Item>
                <Form.Item name="timezone" label="时区" style={{ marginBottom: 0 }}>
                  <Input placeholder="Asia/Shanghai" />
                </Form.Item>
              </div>
            ) : null}

            {watchedTriggerType === "webhook" ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <div style={{ fontSize: 12, color: "var(--yp-color-text-secondary)", lineHeight: 1.6 }}>
                  保存后系统将生成专属高熵回调地址（<code>POST /api/v1/hooks/tasks/&lt;token&gt;</code>），外部 CI / GitHub /
                  监控告警推送的 JSON 事件体将自动注入任务上下文（限 64 KB、单任务 20 次/分钟限流）。
                </div>
                <Form.Item
                  name="inbound_secret"
                  label="HMAC-SHA256 验签密钥（可选，兼容 X-YPoint-Signature 与 GitHub X-Hub-Signature-256）"
                  style={{ marginBottom: editingTask?.has_inbound_secret ? 4 : 0 }}
                >
                  <Input.Password
                    placeholder={
                      editingTask?.has_inbound_secret ? "已保存验签密钥，留空保持不变" : "留空则仅凭高熵 URL Token 鉴权"
                    }
                  />
                </Form.Item>
                {editingTask?.has_inbound_secret ? (
                  <Form.Item name="clear_inbound_secret" valuePropName="checked" style={{ marginBottom: 0 }}>
                    <Checkbox>清除已保存的 HMAC 验签密钥</Checkbox>
                  </Form.Item>
                ) : null}
              </div>
            ) : null}
          </div>

          <div
            style={{
              padding: 12,
              borderRadius: "var(--yp-radius-md)",
              border: "1px solid var(--yp-color-border)",
              background: "var(--yp-color-surface-subtle)",
              marginBottom: 16,
            }}
          >
            <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 10 }}>群机器人 Webhook 推送（可选）</div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
              <Form.Item name="webhook_type" label="推送通道">
                <Select
                  options={[
                    { value: "none", label: "不推送（仅保存对话与运行记录）" },
                    { value: "feishu", label: "飞书群机器人（Interactive Card + HMAC 加签）" },
                    { value: "wecom", label: "企业微信群机器人（Markdown）" },
                    { value: "dingtalk", label: "钉钉群机器人（Markdown + HMAC 加签）" },
                    { value: "slack", label: "Slack Incoming Webhook（Blocks）" },
                    { value: "custom", label: "自定义 JSON Webhook（X-YPoint-Signature）" },
                  ]}
                />
              </Form.Item>
              {watchedWebhookType !== "none" ? (
                <Form.Item name="notify_policy" label="推送触发条件">
                  <Select
                    options={[
                      { value: "always", label: "每次执行完成都推送" },
                      { value: "on_error", label: "仅执行失败 / 超时时告警推送" },
                      { value: "on_keyword", label: "仅当结果命中关键词时推送" },
                    ]}
                  />
                </Form.Item>
              ) : null}
            </div>

            {watchedWebhookType !== "none" ? (
              <>
                <Form.Item
                  name="webhook_url"
                  label="Webhook 地址（加密存储，强制公网 SSRF 校验）"
                  rules={[
                    {
                      required: !editingTask || !editingTask.has_webhook_url,
                      message: "请输入群机器人 Webhook URL",
                    },
                  ]}
                >
                  <Input
                    placeholder={
                      editingTask?.has_webhook_url
                        ? `留空保留当前已配置地址（${editingTask.webhook_url_masked || "已配置"}）`
                        : "https://open.feishu.cn/open-apis/bot/v2/hook/..."
                    }
                  />
                </Form.Item>

                <Form.Item
                  name="webhook_secret"
                  label="签名密钥 Secret（可选，飞书/钉钉加签或自定义 HMAC）"
                  style={{ marginBottom: editingTask?.has_webhook_secret ? 6 : 12 }}
                >
                  <Input.Password
                    placeholder={
                      editingTask?.has_webhook_secret ? "已保存密钥，留空保持不变" : "如机器人开启了签名校验请填写"
                    }
                  />
                </Form.Item>

                {editingTask?.has_webhook_secret ? (
                  <Form.Item name="clear_webhook_secret" valuePropName="checked" style={{ marginBottom: 12 }}>
                    <Checkbox>清除已保存的签名密钥</Checkbox>
                  </Form.Item>
                ) : null}

                {watchedNotifyPolicy === "on_keyword" ? (
                  <Form.Item
                    name="notify_keywords"
                    label="触发推送的关键词列表（命中任意一个即推送，回车添加）"
                    rules={[{ required: true, message: "请至少填写一个关键词" }]}
                    style={{ marginBottom: 12 }}
                  >
                    <Select mode="tags" tokenSeparators={[",", "，", " "]} placeholder="例如：告警、异常、降价、故障" />
                  </Form.Item>
                ) : null}

                <div style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: 12, alignItems: "center" }}>
                  <Form.Item
                    name="auto_share_on_notify"
                    valuePropName="checked"
                    style={{ marginBottom: 0 }}
                    extra="开启后推送消息将附带免登录只读报告分享链接与产物下载入口（需配置 PUBLIC_BASE_URL 生成完整外链）"
                  >
                    <Checkbox>自动生成免登录报告分享链接随群消息推送</Checkbox>
                  </Form.Item>
                  {watchedAutoShare ? (
                    <Form.Item name="share_expires_in_days" label="有效期（天）" style={{ marginBottom: 0, width: 120 }}>
                      <InputNumber min={1} max={365} placeholder="7" style={{ width: "100%" }} />
                    </Form.Item>
                  ) : null}
                </div>
              </>
            ) : null}
          </div>

          <Form.Item name="is_enabled" label="启用自动调度" valuePropName="checked" style={{ marginBottom: 0 }}>
            <Switch checkedChildren="已启用" unCheckedChildren="已暂停" />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={Boolean(hookModalTask)}
        onCancel={() => setHookModalTask(null)}
        footer={null}
        width={680}
        title={
          <Space size={8}>
            <Webhook size={16} style={{ color: "var(--yp-color-brand)" }} />
            <span>外部事件回调地址 · {hookModalTask?.name}</span>
          </Space>
        }
      >
        {hookModalTask && hookModalTask.inbound_webhook_path ? (() => {
          const fullHookUrl = `${window.location.origin}${hookModalTask.inbound_webhook_path}`;
          const sampleBody = '{"event":"alert","service":"order-api","message":"P95 latency > 1200ms"}';
          const curlExample = hookModalTask.has_inbound_secret
            ? `BODY='${sampleBody}'\nSIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac '<YOUR_SECRET>' | awk '{print $2}')\ncurl -X POST '${fullHookUrl}' \\\n  -H 'Content-Type: application/json' \\\n  -H 'X-Event-Type: alert' \\\n  -H "X-YPoint-Signature: sha256=$SIG" \\\n  -d "$BODY"`
            : `curl -X POST '${fullHookUrl}' \\\n  -H 'Content-Type: application/json' \\\n  -H 'X-Event-Type: alert' \\\n  -d '${sampleBody}'`;
          return (
            <div style={{ display: "flex", flexDirection: "column", gap: 14, marginTop: 10 }}>
              <div>
                <div style={{ fontSize: 12.5, fontWeight: 500, marginBottom: 6 }}>
                  POST 回调 URL（默认后台异步执行并返回 HTTP 202，可加 <code>?wait=true</code> 同步等待结果）
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  <Input readOnly className="yp-mono" value={fullHookUrl} />
                  <Button icon={<Copy size={13} />} onClick={() => void copyText(fullHookUrl, "回调地址")}>
                    复制
                  </Button>
                </div>
              </div>

              <div>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 6 }}>
                  <span style={{ fontSize: 12.5, fontWeight: 500 }}>快速测试 cURL 示例</span>
                  <Button size="small" icon={<Copy size={12} />} onClick={() => void copyText(curlExample, "cURL 示例")}>
                    复制命令
                  </Button>
                </div>
                <pre
                  className="yp-mono"
                  style={{
                    margin: 0,
                    padding: 12,
                    borderRadius: "var(--yp-radius-md)",
                    background: "var(--yp-color-surface-subtle)",
                    border: "1px solid var(--yp-color-border)",
                    fontSize: 12,
                    overflowX: "auto",
                    whiteSpace: "pre-wrap",
                    wordBreak: "break-all",
                  }}
                >
                  {curlExample}
                </pre>
              </div>

              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 12,
                  paddingTop: 8,
                  borderTop: "1px solid var(--yp-color-border)",
                  flexWrap: "wrap",
                }}
              >
                <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  {hookModalTask.has_inbound_secret
                    ? "已启用 HMAC-SHA256 签名校验（支持 X-YPoint-Signature / X-Hub-Signature-256）"
                    : "当前未配置 HMAC 密钥，请妥善保管回调 URL 令牌"}
                </span>
                {hookModalTask.can_manage ? (
                  <Popconfirm
                    title="确认重置回调令牌？"
                    description="重置后将生成全新回调地址，旧地址将立即返回 404。"
                    okText="重置"
                    cancelText="取消"
                    okButtonProps={{ danger: true }}
                    onConfirm={() => void handleRotateInboundToken(hookModalTask)}
                  >
                    <Button
                      size="small"
                      danger
                      icon={<KeyRound size={12} />}
                      loading={rotatingHookUid === hookModalTask.task_uid}
                    >
                      重置回调令牌
                    </Button>
                  </Popconfirm>
                ) : null}
              </div>
            </div>
          );
        })() : null}
      </Modal>

      <Drawer
        title={runsDrawerTask ? `执行记录 · ${runsDrawerTask.name}` : "执行记录"}
        open={Boolean(runsDrawerTask)}
        width={680}
        onClose={() => setRunsDrawerTask(null)}
      >
        {runsLoading ? (
          <div style={{ display: "flex", justifyContent: "center", padding: "48px 0" }}>
            <Spin />
          </div>
        ) : taskRuns.length === 0 ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该定时任务暂无运行记录" />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {taskRuns.map((run) => (
              <div
                key={run.run_uid}
                style={{
                  border: "1px solid var(--yp-color-border)",
                  borderRadius: "var(--yp-radius-md)",
                  background: "var(--yp-color-surface-subtle)",
                  padding: 12,
                  display: "flex",
                  flexDirection: "column",
                  gap: 8,
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                  <Space size={8} wrap>
                    {renderRunStatePill(run.state)}
                    <span className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                      {run.run_uid}
                    </span>
                    <span className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                      {run.started_at || "-"}
                    </span>
                  </Space>
                  <Space size={6}>
                    <Button
                      size="small"
                      icon={<ExternalLink size={12} />}
                      onClick={() => navigate(`/chat?session=${run.session_uid}`)}
                    >
                      查看对话
                    </Button>
                    <Button
                      size="small"
                      icon={<Activity size={12} />}
                      onClick={() => navigate(`/runs?run=${encodeURIComponent(run.run_uid)}`)}
                    >
                      运行树
                    </Button>
                  </Space>
                </div>

                <div
                  className="yp-mono"
                  style={{ display: "flex", flexWrap: "wrap", gap: 12, fontSize: 11.5, color: "var(--yp-color-text-muted)" }}
                >
                  <span>Agent：{run.agent_name}</span>
                  <span>模型：{run.model_display_name || run.model_code || "-"}</span>
                  <span>步数：{run.step_count}</span>
                  {run.finished_at ? <span>结束：{run.finished_at}</span> : null}
                </div>

                {run.error_message ? (
                  <div style={{ fontSize: 12, color: "var(--yp-color-error-text)", whiteSpace: "pre-wrap" }}>
                    {run.error_message}
                  </div>
                ) : run.output_summary ? (
                  <div
                    style={{
                      fontSize: 12.5,
                      color: "var(--yp-color-text-secondary)",
                      whiteSpace: "pre-wrap",
                      maxHeight: 160,
                      overflow: "auto",
                      background: "var(--yp-color-surface)",
                      border: "1px solid var(--yp-color-border)",
                      borderRadius: "var(--yp-radius-md)",
                      padding: 8,
                    }}
                  >
                    {run.output_summary}
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        )}
      </Drawer>
    </div>
  );
}
