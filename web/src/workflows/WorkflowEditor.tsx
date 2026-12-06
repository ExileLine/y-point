import { useRef, useState } from "react";
import { Alert, App, Button, Form, Input, Modal, Select, Tag } from "antd";
import { ArrowDown, ArrowLeft, ArrowUp, Play, Plus, Trash2 } from "lucide-react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { createClientId } from "../browser-compat";
import { PageHeader } from "../components/ResourcePage";
import { useResourceQuery } from "../hooks/useResourceQuery";
import { LoadError } from "../runs/SessionDirectory";
import { executeWorkflow, getWorkflow, listWorkflowAgents, publishWorkflow, saveWorkflow, type Draft, type WorkflowDetail } from "./workflow-api";

function RunWorkflow({ workflow, names, onClose }: {
  workflow: WorkflowDetail & { published: NonNullable<WorkflowDetail["published"]> };
  names: Map<number, string>; onClose: () => void;
}) {
  const navigate = useNavigate();
  const [form] = Form.useForm<{ input: string }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const retry = useRef<{ input: string; id: string }>();
  const submitting = useRef(false);

  async function run({ input }: { input: string }) {
    if (submitting.current) return;
    const text = input.trim();
    if (retry.current?.input !== text) retry.current = { input: text, id: createClientId() };
    submitting.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await executeWorkflow(workflow.id, workflow.published.version, text, retry.current.id);
      navigate("/chat/" + encodeURIComponent(result.thread_id) + "?turn=" + result.turn);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "派发失败");
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return <Modal open title={`运行 ${workflow.published.name} · v${workflow.published.version}`}
    onCancel={onClose} closable={!busy} maskClosable={!busy} keyboard={!busy} cancelButtonProps={{ disabled: busy }}
    okText="运行 Workflow" cancelText="取消" confirmLoading={busy} onOk={() => form.submit()}>
    <ol className="workflow-run-steps">{workflow.published.steps.map((step, i) =>
      <li key={i}><strong>{names.get(step.agent_id) ?? `Agent #${step.agent_id}`}</strong><p>{step.task}</p></li>)}</ol>
    {error && <Alert showIcon type="error" message={error} />}
    <Form form={form} layout="vertical" disabled={busy} onFinish={run}>
      <Form.Item name="input" label="本次执行输入" rules={[{ required: true, whitespace: true, message: "请输入本次执行的需求" }]}>
        <Input.TextArea autoFocus rows={4} maxLength={28000} />
      </Form.Item>
    </Form>
  </Modal>;
}

export default function WorkflowEditor({ initial }: { initial: WorkflowDetail | null }) {
  const { message, modal } = App.useApp();
  const navigate = useNavigate();
  const { state } = useLocation();
  const [form] = Form.useForm<Draft>();
  const [saved, setSaved] = useState(initial);
  const [dirty, setDirty] = useState(false);
  const [action, setAction] = useState<"save" | "publish" | "load" | null>(null);
  const [error, setError] = useState("");
  const [runOpen, setRunOpen] = useState(false);
  const runButton = useRef<HTMLButtonElement>(null);
  const submitting = useRef(false);
  const agents = useResourceQuery(listWorkflowAgents, []);
  const names = new Map(agents.data.map(agent => [agent.id, agent.name]));
  const watchedSteps = Form.useWatch("steps", form) ?? saved?.steps ?? [];
  const missing = new Set(watchedSteps.map(step => step?.agent_id).filter(id => id && !names.has(id)));
  const options = [
    ...agents.data.map(agent => ({ value: agent.id, label: agent.name, disabled: false })),
    ...Array.from(missing, id => ({ value: id, label: `Agent #${id}（当前不可用）`, disabled: true })),
  ];
  const returnTo = "/workflows" + (typeof state?.directorySearch === "string" && state.directorySearch.startsWith("?") ? state.directorySearch : "");

  async function commit(kind: NonNullable<typeof action>, operation: () => Promise<WorkflowDetail>) {
    if (submitting.current) return;
    submitting.current = true;
    setAction(kind);
    setError("");
    try {
      const record = await operation();
      setSaved(record);
      form.setFieldsValue({ name: record.name, steps: record.steps, delivery_contract: record.delivery_contract });
      setDirty(false);
      if (!saved) navigate("/workflows/" + record.id, { replace: true, state });
      if (kind !== "load") message.success({ key: "workflow-update", content: kind === "save" ? "草稿已保存" : `已发布 v${record.published_version}` });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "操作失败");
    } finally {
      submitting.current = false;
      setAction(null);
    }
  }

  function reload() {
    if (!saved) return;
    const load = () => commit("load", () => getWorkflow(saved.id));
    if (dirty) modal.confirm({ title: "重新读取已保存草稿？", content: "本次编辑将被丢弃。", okText: "重新读取", cancelText: "继续编辑", onOk: load });
    else void load();
  }

  return <>
    <PageHeader title={saved?.name ?? "新建 Workflow"} actions={
      <Link to={returnTo} className="trace-link" onClick={event => {
        if (!dirty) return;
        event.preventDefault();
        modal.confirm({ title: "离开当前草稿？", content: "本次编辑将被丢弃。", okText: "离开", cancelText: "继续编辑", onOk: () => navigate(returnTo) });
      }}><ArrowLeft size={15} aria-hidden />Workflow 目录</Link>
    } />
    {error && <Alert showIcon type="error" message={error} action={saved && <Button size="small" loading={action === "load"} onClick={reload}>重新读取</Button>} />}
    <div className="workflow-layout">
      <Form<Draft> className="workflow-form" form={form} layout="vertical" disabled={action !== null}
        initialValues={{ name: saved?.name, steps: saved?.steps ?? [{}], delivery_contract: saved?.delivery_contract ?? "general" }}
        onValuesChange={() => setDirty(true)}
        onFinish={draft => commit("save", () => saveWorkflow(draft, saved))}
        scrollToFirstError={{ focus: true }}>
        <Form.Item name="name" label="Workflow 名称" rules={[{ required: true, whitespace: true, message: "请输入名称" }]}>
          <Input maxLength={128} />
        </Form.Item>
        <Form.Item name="delivery_contract" label="交付契约">
          <Select options={[
            { value: "general", label: "通用交付" },
            { value: "reconciliation", label: "财务对账" },
          ]} />
        </Form.Item>
        <h2>执行步骤</h2>
        {agents.error && <LoadError error={agents.error} retry={agents.refresh} />}
        <Form.List name="steps">{(fields, { add, move, remove }) => <>
          <ol className="workflow-steps">
            {fields.map((field, index) => <li key={field.key}>
              <header className="workflow-step-heading">
                <h3>第 {index + 1} 步</h3>
                <div>
                  <Button type="text" size="small" aria-label={`上移第 ${index + 1} 步`} icon={<ArrowUp size={16} />}
                    disabled={index === 0} onClick={() => move(index, index - 1)} />
                  <Button type="text" size="small" aria-label={`下移第 ${index + 1} 步`} icon={<ArrowDown size={16} />}
                    disabled={index === fields.length - 1} onClick={() => move(index, index + 1)} />
                  <Button type="text" size="small" aria-label={`移除第 ${index + 1} 步`} icon={<Trash2 size={16} />}
                    disabled={fields.length === 1} onClick={() => remove(index)} />
                </div>
              </header>
              <Form.Item name={[field.name, "agent_id"]} label="Agent" rules={[{ required: true, message: "请选择 Agent" }]}>
                <Select aria-label={`第 ${index + 1} 步 Agent`} showSearch optionFilterProp="label" options={options} loading={agents.loading} disabled={!!agents.error} />
              </Form.Item>
              <Form.Item name={[field.name, "task"]} label="任务指令" rules={[{ required: true, whitespace: true, message: "请输入任务指令" }]}>
                <Input.TextArea rows={2} maxLength={2000} />
              </Form.Item>
            </li>)}
          </ol>
          <div className="workflow-actions">
            <Button icon={<Plus size={16} />} disabled={fields.length >= 20} onClick={() => add({})}>添加步骤</Button>
            <Button type="primary" htmlType="submit" loading={action === "save"} disabled={!!agents.error || agents.loading || (saved !== null && !dirty)}>
              保存草稿
            </Button>
          </div>
        </>}</Form.List>
      </Form>
      <aside className="workflow-release" aria-label="发布与运行">
        <h2>发布与运行</h2>
        <dl className="trace-detail-fields">
          <dt>草稿</dt><dd>{saved ? "v" + saved.version : "尚未保存"} {dirty && <Tag>有改动</Tag>}</dd>
          <dt>发布版本</dt><dd>{saved?.published ? "v" + saved.published.version : "尚未发布"}</dd>
        </dl>
        {dirty && <p className="trace-muted">保存本次编辑后可发布。</p>}
        {saved?.published && saved.version !== saved.published.version &&
          <p className="trace-muted">运行使用发布版本 v{saved.published.version}。</p>}
        {saved?.budget_warning && <Alert type="warning" showIcon message={saved.budget_warning} />}
        <div className="workflow-actions">
          <Button loading={action === "publish"} disabled={action !== null || !saved || dirty || saved.published_version === saved.version}
            onClick={() => saved && void commit("publish", () => publishWorkflow(saved.id, saved.version))}>发布草稿</Button>
          <Button ref={runButton} type="primary" icon={<Play size={15} />} disabled={!saved?.published || action !== null} onClick={() => setRunOpen(true)}>
            运行发布版
          </Button>
        </div>
      </aside>
    </div>
    {runOpen && saved?.published && <RunWorkflow workflow={{ ...saved, published: saved.published }} names={names} onClose={() => {
      setRunOpen(false);
      requestAnimationFrame(() => runButton.current?.focus());
    }} />}
  </>;
}
