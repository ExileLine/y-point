import { useEffect, useState } from "react";
import { Alert, Button, Tag } from "antd";
import { listRunMemoryRetrievals, type MemoryRetrieval } from "../memory-api";

const statusLabel = {
  hit: "已向模型提供",
  no_match: "没有找到相关记忆",
  unavailable: "记忆或引用当前不可用",
  not_used: "本次检索未向模型提供记忆",
};

export default function RunMemoryEvidence({ runId, refreshKey }: { runId: string; refreshKey: string }) {
  const [rows, setRows] = useState<MemoryRetrieval[]>([]);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let loading = false;
    let timer: number | undefined;

    async function load() {
      if (loading || document.visibilityState === "hidden") return;
      loading = true;
      try {
        const found: MemoryRetrieval[] = [];
        let after = 0;
        let page: MemoryRetrieval[];
        do {
          page = await listRunMemoryRetrievals(runId, after, controller.signal);
          found.push(...page);
          if (page.length === 50 && page[49].sequence <= after) throw new Error("检索记录游标无效");
          after = page.at(-1)?.sequence ?? after;
        } while (page.length === 50);
        if (!controller.signal.aborted && document.visibilityState === "visible") {
          setRows(found);
          setError(false);
        }
      } catch {
        if (!controller.signal.aborted && document.visibilityState === "visible") {
          setRows([]);
          setError(true);
        }
      } finally { loading = false; }
    }

    function checkVisibility() {
      window.clearInterval(timer);
      if (document.visibilityState === "visible") {
        void load();
        timer = window.setInterval(() => void load(), 5000);
      } else {
        setRows([]);
      }
    }

    checkVisibility();
    window.addEventListener("focus", load);
    document.addEventListener("visibilitychange", checkVisibility);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", load);
      document.removeEventListener("visibilitychange", checkVisibility);
    };
  }, [runId, refreshKey, retry]);

  if (error) return <Alert type="warning" showIcon message="个人记忆检索记录暂时无法读取"
    action={<Button size="small" aria-label="重试读取个人记忆检索记录" onClick={() => setRetry(value => value + 1)}>重试</Button>} />;
  if (!rows.length) return null;
  return <ul className="run-activity-timeline" aria-label="本轮个人记忆检索记录">
    {rows.map(row => <li key={row.call_id} data-memory-call-id={row.call_id}>
      <span className="run-activity-source">{row.mode === "automatic" ? `自动注入 · ${statusLabel[row.status]}` : statusLabel[row.status]}</span>
      {row.references.map(ref => <p key={ref.id} className="run-activity-summary">
        <span>{ref.title} · v{ref.version}</span>{" "}<Tag>{ref.source === "manual" ? "手动录入" : "从历史提炼"}</Tag>
        <Tag>{ref.scope === "agent" ? "指定 Agent" : "我的所有 Agent"}</Tag>
      </p>)}
    </li>)}
  </ul>;
}
