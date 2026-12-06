import { useEffect, useState } from "react";
import { Alert, Button, Form, Input, InputNumber, Select, Space, Typography } from "antd";
import { request } from "../api";
import { pollVisible } from "../run-diagnostics";

type Field = {
  type: "string" | "integer" | "number" | "boolean" | "array";
  title?: string;
  description?: string;
  enum?: string[];
  oneOf?: Choice[];
  anyOf?: Choice[];
  items?: { enum?: string[]; anyOf?: Choice[] };
};
type Choice = { const: string; title?: string };
type PendingForm = {
  id: string;
  tool_name: string;
  message: string;
  schema: { properties: Record<string, Field>; required: string[] };
};
type Values = Record<string, string | number | boolean | string[]>;
type Action = "accept" | "decline" | "cancel";

function FieldInput({ field, ...control }: { field: Field; value?: Values[string]; onChange?: (value: Values[string] | null) => void }) {
  const source = field.type === "array" ? field.items : field;
  const options = (field.oneOf ?? source?.anyOf)?.map(choice => ({ label: choice.title ?? choice.const, value: choice.const }))
    ?? source?.enum?.map(value => ({ label: value, value }));
  if (field.type === "array") return <Select {...control} mode={options ? "multiple" : "tags"} options={options} />;
  if (options) return <Select {...control} options={options} allowClear />;
  if (field.type === "boolean") return <Select {...control} allowClear options={[{ label: "是", value: true }, { label: "否", value: false }]} />;
  if (field.type === "integer" || field.type === "number") return <InputNumber {...control} value={typeof control.value === "number" ? control.value : undefined} precision={field.type === "integer" ? 0 : undefined} />;
  return <Input {...control} value={typeof control.value === "string" ? control.value : undefined} onChange={event => control.onChange?.(event.target.value)} maxLength={4096} autoComplete="off" />;
}

function McpForm({ item, submit }: { item: PendingForm; submit: (action: Action, values?: Values) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function answer(action: Action, values?: Values) {
    setBusy(true);
    setError("");
    try {
      await submit(action, values);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "提交失败");
    } finally {
      setBusy(false);
    }
  }
  return <Alert type="info" showIcon message={`${item.tool_name} 请求补充信息`} description={
    <Space direction="vertical" size="small">
      <Typography.Text>{item.message}</Typography.Text>
      <Typography.Text type="secondary">请只填写本次任务所需的非敏感信息。</Typography.Text>
      {error && <Alert type="error" showIcon message={error} />}
      <Form layout="vertical" disabled={busy} onFinish={(values: Values) => {
        const populated = Object.fromEntries(Object.entries(values).filter(([, value]) => value != null));
        void answer("accept", populated);
      }}>
        {Object.entries(item.schema.properties).map(([name, field]) => (
          <Form.Item key={name} name={name} label={field.title ?? name} extra={field.description}
            rules={[{ required: item.schema.required.includes(name), message: "此项为必填" }]}>
            <FieldInput field={field} />
          </Form.Item>
        ))}
        <Space wrap>
          <Button type="primary" htmlType="submit" loading={busy}>提交</Button>
          <Button onClick={() => void answer("decline")}>拒绝</Button>
          <Button onClick={() => void answer("cancel")}>取消填写</Button>
        </Space>
      </Form>
    </Space>
  } />;
}

export default function RunMcpForms({ runId }: { runId: string }) {
  const [items, setItems] = useState<PendingForm[]>([]);
  const [error, setError] = useState("");
  const path = `/runs/${encodeURIComponent(runId)}/mcp-forms`;

  useEffect(() => {
    const poll = pollVisible(async signal => {
      try {
        const pending = await request<PendingForm[]>(path, { signal });
        if (signal.aborted) return;
        setItems(pending);
        setError("");
      } catch (failure) {
        if (!signal.aborted) setError(failure instanceof Error ? failure.message : "无法读取 MCP 表单");
      }
    }, 2500);
    return () => poll.stop();
  }, [path]);

  return <>
    {error && <Alert type="warning" showIcon message="MCP 表单暂未更新" description={error} />}
    {items.map(item => <McpForm key={item.id} item={item} submit={async (action, values) => {
      await request(`${path}/${encodeURIComponent(item.id)}`, {
        method: "POST",
        body: JSON.stringify({ action, elicitation_values: values }),
      });
      setItems(current => current.filter(form => form.id !== item.id));
    }} />)}
  </>;
}
