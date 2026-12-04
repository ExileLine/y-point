import { useEffect, useRef, useState } from "react";
import { Alert, Button, Empty, Skeleton, Tag, Typography } from "antd";
import { Download, RefreshCw } from "lucide-react";
import { ApiError, getWorkerStatus, type WorkerStatus } from "./api";
import { elapsedLabel, serverTime } from "./components/chat-format";
import { PageHeader } from "./components/ResourcePage";
import { pollVisible } from "./run-diagnostics";
import "./styles/run-monitor.css";

const QUEUE_ALERT_SECONDS = 60;

function timeLabel(value: string | null | undefined) {
  return value ? new Date(serverTime(value)).toLocaleString("zh-CN", { hour12: false }) : "—";
}

function exportStatus(status: WorkerStatus) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(status, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "y-point-worker-status.json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function RunMonitor() {
  const [status, setStatus] = useState<WorkerStatus | null>(null);
  const [loadedAt, setLoadedAt] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [denied, setDenied] = useState(false);
  const refresh = useRef<() => void>();

  useEffect(() => {
    const poll = pollVisible(async signal => {
      setLoading(true);
      try {
        const result = await getWorkerStatus(signal);
        if (!signal.aborted) {
          setStatus(result);
          setLoadedAt(new Date().toISOString());
          setError("");
        }
      } catch (failure) {
        if (signal.aborted) return;
        if (failure instanceof ApiError && [401, 403].includes(failure.status)) {
          setStatus(null);
          setLoadedAt(undefined);
          setDenied(true);
          setLoading(false);
          setError("需要管理员权限才能查看运行监控");
          poll.stop();
        } else setError(failure instanceof Error ? failure.message : "状态查询失败");
      } finally {
        if (!signal.aborted) setLoading(false);
      }
    }, 10000);
    refresh.current = poll.refresh;
    return () => { refresh.current = undefined; poll.stop(); };
  }, []);

  const queueAlert = status && status.queued_runs > 0 && !status.worker_available;
  const waitAlert = status?.oldest_queued_seconds != null && status.oldest_queued_seconds >= QUEUE_ALERT_SECONDS;
  const windowAvailable = Boolean(status?.window_started_at && status.window_ended_at);
  const noSamples = windowAvailable && status?.run_sample_count === 0 && status.tool_sample_count === 0;
  const percent = status?.run_failure_rate == null ? "—" : new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 }).format(status.run_failure_rate);

  return <div className="run-monitor resource-page">
    <PageHeader title="运行监控" actions={<>
      <Button icon={<RefreshCw size={16} />} loading={loading} disabled={denied} onClick={() => refresh.current?.()}>刷新</Button>
      <Button icon={<Download size={16} />} disabled={!status || Boolean(error)} onClick={() => { if (status) exportStatus(status); }}>导出 JSON</Button>
    </>} />
    {error && <Alert showIcon type={status ? "warning" : "error"} message={status ? "数据未更新，显示上次结果" : error}
      description={status ? <>{error}{loadedAt && <div>上次更新 <time dateTime={loadedAt}>{timeLabel(loadedAt)}</time></div>}</> : undefined} action={!denied && <Button aria-label="重试" onClick={() => refresh.current?.()}>重试</Button>} />}
    {!status && loading && <Skeleton active aria-label="正在载入运行监控" />}
    {status && <>
      {queueAlert && <Alert showIcon type="error" message="有运行正在排队，但无可用执行器" />}
      {waitAlert && <Alert showIcon type="warning" message="最老排队已达到 60 秒" />}
      <section className="run-monitor-panel" aria-labelledby="run-queue-title">
        <div className="run-monitor-panel-heading">
          <Typography.Title id="run-queue-title" level={4}>队列与执行器</Typography.Title>
          <Tag color={status.worker_available ? "success" : "warning"}>{status.worker_available ? "执行器可用" : "执行器不可用"}</Tag>
        </div>
        <dl className="run-monitor-grid">
          <div><dt>排队运行</dt><dd>{status.queued_runs}</dd></div>
          <div><dt>最老排队</dt><dd>{status.oldest_queued_seconds == null ? "—" : elapsedLabel(status.oldest_queued_seconds * 1000)}</dd></div>
          <div><dt>活跃执行器</dt><dd>{status.active_workers}</dd></div>
          <div><dt>租约过期运行</dt><dd>{status.expired_running_runs}</dd></div>
        </dl>
        <Typography.Text type="secondary">最近心跳 {timeLabel(status.latest_heartbeat_at)} · 可用性按 20 秒心跳阈值判定</Typography.Text>
      </section>
      <section className="run-monitor-panel" aria-labelledby="run-metrics-title">
        <Typography.Title id="run-metrics-title" level={4}>最近 15 分钟</Typography.Title>
        {windowAvailable ? <>
          <Typography.Text type="secondary">{timeLabel(status.window_started_at)} 至 {timeLabel(status.window_ended_at)}（不含结束时刻）</Typography.Text>
          {noSamples ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="窗口内暂无样本 · 0 次运行 · 0 次工具调用" /> : <dl className="run-monitor-grid run-monitor-window">
            <div><dt>运行失败率</dt><dd>{percent}</dd><small>{status.run_sample_count ?? "—"} 次运行样本</small></div>
            <div><dt>平均工具耗时</dt><dd>{status.avg_tool_duration_ms == null ? "—" : elapsedLabel(status.avg_tool_duration_ms)}</dd><small>{status.tool_sample_count ?? "—"} 次工具调用样本</small></div>
          </dl>}
        </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前服务端未提供窗口汇总" />}
      </section>
    </>}
  </div>;
}
