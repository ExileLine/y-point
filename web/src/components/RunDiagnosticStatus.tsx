import type { RunDiagnosticPhase, SessionRun } from "../api";
import { terminalRunStates } from "../run-diagnostics";
import { elapsedLabel, serverTime } from "./chat-format";

const phases: Record<RunDiagnosticPhase, string> = {
  queued: "排队中",
  waiting_for_approval: "等待你确认",
  waiting_for_model: "等待模型响应",
  model_responding: "模型响应中",
  executing_tool: "正在执行工具",
  cancelling: "正在取消",
  executor_lease_expired: "本轮执行租约已过期，等待系统处理",
  terminal: "",
  unknown: "执行中，暂无法判断当前阶段",
};

export default function RunDiagnosticStatus({ run }: { run: SessionRun }) {
  const details = run.diagnostics;
  const phase = terminalRunStates.has(run.state) ? "terminal" : run.state === "queued" ? "queued"
    : run.state === "waiting_for_approval" ? "waiting_for_approval" : run.state === "cancel_requested" ? "cancelling"
      : run.state === "running" ? details?.phase || "unknown" : "unknown";
  const elapsed = details?.phase_started_at && details.phase === phase
    ? serverTime(details.observed_at) - serverTime(details.phase_started_at) : null;
  const queueWait = details?.queue_wait_ms;
  const reason = details?.reason_code === "queue_deadline_reached" && phase === "queued" ? "已到排队截止时间，等待系统处理"
    : details?.reason_code === "lease_expired" && phase === "cancelling" ? "执行租约已过期，等待系统处理" : null;

  return <>
    {phases[phase] && <span role="status">{phases[phase]}</span>}
    {phase === "queued" && typeof queueWait === "number" && <span>已等待 {elapsedLabel(queueWait)}</span>}
    {phase !== "queued" && phase !== "terminal" && elapsed !== null && Number.isFinite(elapsed) && <span>当前阶段 {elapsedLabel(elapsed)}</span>}
    {phase !== "queued" && typeof queueWait === "number" && <span>排队耗时 {elapsedLabel(queueWait)}</span>}
    {reason && <span>{reason}</span>}
  </>;
}
