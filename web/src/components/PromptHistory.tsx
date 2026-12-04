import { useEffect, useState } from "react";
import { Alert, Button, Card, Drawer, Empty, Input, Select, Space, Tag } from "antd";
import { request } from "../api";

type Version = { version: number; digest: string; saved_at: string; editor_id: number | null; content: string; diff: string };
type Answer = { version: number; answer: string; elapsed_ms: number; total_tokens: number | null; automatic_pass: boolean | null; manual_pass?: boolean; error: string | null };
type Report = {
  id: string; base: number; candidate: number; revision: number; saved_at: string; model_id: number; model_name: string;
  temperature: string; thinking_mode: string; max_output_tokens: number; tool_fixture?: string; suite: string;
  samples: { label: string; question: string; fixture?: unknown; expected: string; answers: Answer[] }[];
};
const errorText = (e: unknown) => e instanceof Error ? e.message : "请求失败";

export function HistoryPanel({ agentId, latest }: { agentId: number; latest: number }) {
  const root = `/agents/${agentId}/prompts`;
  const [base, setBase] = useState(Math.max(1, latest - 1));
  const [candidate, setCandidate] = useState(latest);
  const [version, setVersion] = useState<Version>();
  const [reports, setReports] = useState<Report[]>([]);
  const [page, setPage] = useState(1);
  const [more, setMore] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [samples, setSamples] = useState([{ question: "", expected_contains: "" }]);
  function editSample(index: number, field: "question" | "expected_contains", value: string) {
    setSamples(current => current.map((item, i) => i === index ? { ...item, [field]: value } : item));
  }
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal, cache: "no-store" as const };
    setError(""); setVersion(undefined); setReports([]);
    void Promise.all([
      request<Version>(`${root}/versions/${candidate}?base=${base}`, options),
      request<{ items: Report[]; has_more: boolean }>(`${root}/evaluations?page=${page}`, options),
    ]).then(([record, history]) => {
      if (!controller.signal.aborted) { setVersion(record); setReports(history.items); setMore(history.has_more); }
    }).catch(e => { if (!controller.signal.aborted) setError(errorText(e)); });
    return () => controller.abort();
  }, [root, candidate, base, page, refresh]);

  async function evaluate() {
    setBusy(true); setError("");
    try {
      const inputs = samples.map(item => ({ question: item.question.trim(), expected_contains: item.expected_contains.trim() || null }));
      await request<Report>(`${root}/evaluations`, { method: "POST", body: JSON.stringify({ base, candidate, samples: inputs }) });
      setPage(1); setRefresh(n => n + 1);
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }
  async function review(report: Report, sample: number, answer: Answer, passed: boolean) {
    setBusy(true); setError("");
    try {
      const updated = await request<Report>(`${root}/evaluations/${report.id}/review`, {
        method: "PUT", body: JSON.stringify({ sample, version: answer.version, expected_revision: report.revision, passed }),
      });
      setReports(current => current.map(item => item.id === updated.id ? updated : item));
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }
  const choices = Array.from({ length: latest }, (_, index) => ({ value: latest - index, label: `v${latest - index}` }));
  return <div className="prompt-history">
    <Space wrap>
      <label>基准版本 <Select aria-label="基准版本" disabled={busy} value={base} options={choices} onChange={setBase} /></label>
      <label>对比版本 <Select aria-label="对比版本" disabled={busy} value={candidate} options={choices} onChange={setCandidate} /></label>
    </Space>
    {error && <Alert type="error" message={error} action={<Button onClick={() => setRefresh(n => n + 1)}>刷新</Button>} />}
    {version && <section>
      <h4>系统指令 v{version.version}</h4>
      <p>{version.saved_at.replace("T", " ")} · {version.editor_id == null ? "迁移基线" : `修改人 #${version.editor_id}`} · SHA-256 <code title={version.digest}>{version.digest.slice(0, 12)}</code></p>
      <pre>{version.content || "（空指令）"}</pre>
      {base !== candidate && <details open><summary>逐行差异</summary><pre>{version.diff || "两版内容相同"}</pre></details>}
    </section>}
    <section><h4>自定义评测样本</h4>
      {samples.map((item, i) => <div key={i}>
        <label>样本 {i + 1} 输入<Input.TextArea disabled={busy} maxLength={4000} value={item.question} onChange={e => editSample(i, "question", e.target.value)} /></label>
        <label>回答应包含的文本（可选）<Input disabled={busy} maxLength={500} value={item.expected_contains} onChange={e => editSample(i, "expected_contains", e.target.value)} /></label>
      </div>)}
      <Button disabled={busy} onClick={() => setSamples(items => items.length === 1 ? [...items, { question: "", expected_contains: "" }] : items.slice(0, 1))}>
        {samples.length === 1 ? "添加第二个样本" : "移除第二个样本"}
      </Button>
      <p>两个版本使用相同输入，共调用默认模型 {samples.length * 2} 次。</p>
      <Button type="primary" disabled={!version || base === candidate || samples.some(item => !item.question.trim())} loading={busy} onClick={() => void evaluate()}>运行对比评测</Button>
    </section>
    <section><h4>评测报告</h4>
      {version && !reports.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无评测报告" />}
      {reports.map(report => <details key={report.id} open={reports[0].id === report.id}>
        <summary>v{report.base} 与 v{report.candidate} · {report.saved_at.replace("T", " ")}</summary>
        <p>{report.model_name}（#{report.model_id}） · 温度 {report.temperature} · 思考 {report.thinking_mode} · 输出上限 {report.max_output_tokens} Token</p>
        {report.tool_fixture && <p>{report.suite} · {report.tool_fixture}</p>}
        {report.samples.map((sample, index) => <section key={sample.label}>
          <h4>{sample.label} · {sample.question}</h4><p>通过条件：{sample.expected}</p>
          {sample.fixture != null && <details><summary>固定工具结果</summary><pre>{JSON.stringify(sample.fixture, null, 2)}</pre></details>}
          <div className="prompt-answers">{sample.answers.map(answer => <Card size="small" title={`v${answer.version}`} key={answer.version}>
            <Tag>{answer.error ?? (answer.automatic_pass == null ? "需人工判读" : answer.automatic_pass ? "包含预期文本" : "缺少预期文本")}</Tag>
            <p>{answer.elapsed_ms} ms · {answer.total_tokens == null ? "Token 未报告" : `${answer.total_tokens} Token`}</p>
            <pre>{answer.answer}</pre>
            {!answer.error && <Space wrap>
              {answer.manual_pass != null && <Tag>人工{answer.manual_pass ? "通过" : "未通过"}</Tag>}
              <Button size="small" disabled={busy} onClick={() => void review(report, index, answer, true)}>判为通过</Button>
              <Button size="small" disabled={busy} onClick={() => void review(report, index, answer, false)}>判为未通过</Button>
            </Space>}
          </Card>)}</div>
        </section>)}
      </details>)}
      {(page > 1 || more) && <Space><Button disabled={busy || page === 1} onClick={() => setPage(page - 1)}>上一页</Button>
        <Button disabled={busy || !more} onClick={() => setPage(page + 1)}>下一页</Button></Space>}
    </section>
  </div>;
}

export default function PromptHistory({ agentId, latest }: { agentId: number; latest: number }) {
  const [open, setOpen] = useState(false);
  return <><Button size="small" onClick={() => setOpen(true)}>版本历史与评测 · v{latest}</Button>
    <Drawer title="系统指令版本与评测" width="min(880px, 100vw)" open={open} onClose={() => setOpen(false)}>
      {open && <HistoryPanel key={agentId} agentId={agentId} latest={latest} />}
    </Drawer></>;
}
