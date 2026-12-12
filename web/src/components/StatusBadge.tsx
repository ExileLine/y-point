import { Tag } from "antd";

const COLOR_MAP: Record<string, string> = {
  completed: "success",
  published: "success",
  ready: "success",
  active: "success",
  healthy: "success",
  callable: "success",
  approved: "success",
  resolved: "success",

  queued: "processing",
  running: "processing",
  in_progress: "processing",
  pending: "processing",
  streaming: "processing",
  indexing: "processing",

  waiting_resume: "warning",
  waiting_approval: "warning",
  requires_approval: "warning",
  draft: "warning",
  degraded: "warning",
  incomplete: "warning",
  repaired: "warning",
  empty: "warning",

  failed: "error",
  timed_out: "error",
  rejected: "error",
  expired: "error",
  unreachable: "error",
  misconfigured: "error",
  error: "error",
};

const LABEL_MAP: Record<string, string> = {
  completed: "已完成",
  published: "已发布",
  draft: "草稿",
  archived: "已归档",
  queued: "排队中",
  running: "运行中",
  waiting_resume: "等待审批",
  failed: "失败",
  cancelled: "已取消",
  timed_out: "已超时",
  pending: "待执行",
  in_progress: "进行中",
  healthy: "健康",
  degraded: "降级",
  unreachable: "不可达",
  unknown: "未知",
  callable: "可调用",
  requires_approval: "需审批",
  disabled: "已停用",
  ready: "就绪",
  active: "启用",
};

/** 遵循前端规范的 5 档状态语义标签，未知值按原文 + default 展示。 */
export function StatusBadge({ value }: { value: string | null | undefined }) {
  const key = value || "unknown";
  return <Tag color={COLOR_MAP[key] || "default"}>{LABEL_MAP[key] || key}</Tag>;
}
