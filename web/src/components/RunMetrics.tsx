import { useEffect, useState } from "react";
import { Button, Modal, Tooltip } from "antd";
import { Clock3, Gauge } from "lucide-react";
import type { RunMetrics as Metrics, SessionRun } from "../api";
import { request } from "../api";
import ContextBudgetNotice from "./ContextBudgetNotice";
import { elapsedLabel, serverTime } from "./chat-format";

function Snapshot({ agentId, runId, label }: { agentId: number; runId: string; label: string }) {
  const [snapshot, setSnapshot] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  async function load() {
    setLoading(true);
    try {
      const data = await request<{ content: string | null }>(`/agents/${agentId}/prompts/runs/${runId}`, { cache: "no-store" });
      setSnapshot(data.content || "（空指令）");
    } catch (e) { setSnapshot(e instanceof Error ? e.message : "读取失败"); } finally { setLoading(false); }
  }
  return <><Button type="link" size="small" loading={loading} onClick={() => void load()}>{label}</Button>
    <Modal open={snapshot !== null} title={label} onCancel={() => setSnapshot(null)} footer={null}><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{snapshot}</pre></Modal></>;
}

export default function RunMetrics({ metrics, run, active = false, ownedAgent, runId }: { metrics?: Metrics | null; run?: SessionRun | null; active?: boolean; ownedAgent?: number; runId?: string }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active, run?.id]);
  const elapsed = metrics?.elapsed_ms ?? (active && run ? Math.max(0, now - serverTime(run.create_time)) : null);
  const tokens = metrics?.total_tokens ?? ((run?.reported_total_tokens || 0) > 0 ? run!.reported_total_tokens : null);
  if (!metrics && !run) return null;
  const version = metrics?.prompt_version ?? run?.prompt_version;
  const label = version != null ? `系统指令 v${version}` : "系统指令 · 历史快照";
  return <><ContextBudgetNotice budget={metrics?.context_budget ?? run?.context_budget} /><div className="run-metrics" aria-label="本轮统计">
    {ownedAgent && runId ? <Snapshot key={runId} agentId={ownedAgent} runId={runId} label={label} /> : <span>{label}</span>}
    <Tooltip title="从提交到结束的总耗时，包含排队、模型生成、工具调用和审批等待"><span><Clock3 size={13} aria-hidden="true" />{active ? "已用时" : "本轮耗时"} {elapsed !== null && Number.isFinite(elapsed) ? elapsedLabel(elapsed) : "未知"}</span></Tooltip>
    <Tooltip title="本轮所有模型调用和摘要累计已报告的 Token；上游未报告或失败请求的用量可能缺失，不等于供应商账单"><span><Gauge size={13} aria-hidden="true" />{tokens !== null && tokens !== undefined ? `${tokens.toLocaleString("zh-CN")} Token · 已报告` : "Token 未报告"}</span></Tooltip>
    {run && <Tooltip title="按本轮执行配置中的模型价格快照和已报告用量估算。供应商未报告的用量可能缺失。">
      <span>{run.cost_currency && run.estimated_cost != null && tokens != null ? `估算费用 ${run.estimated_cost} ${run.cost_currency}` : "估算费用未提供"}</span>
    </Tooltip>}
  </div></>;
}
