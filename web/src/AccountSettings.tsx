import { useState } from "react";
import { Alert, Button, Card, Form, Input } from "antd";
import { changePassword } from "./api";
import "./styles/memories.css";

type PasswordFields = { current: string; password: string; confirmation: string };

export default function AccountSettings() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit({ current, password }: PasswordFields) {
    setBusy(true);
    setError("");
    try {
      await changePassword(current, password);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "密码修改失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="memory-page">
      <Card title="修改密码">
        <Form<PasswordFields> className="memory-stack" layout="vertical" onFinish={submit} disabled={busy}>
          {error && <Alert type="error" showIcon message={error} />}
          <Form.Item name="current" label="当前密码" rules={[{ required: true }]}>
            <Input.Password autoComplete="current-password" />
          </Form.Item>
          <Form.Item name="password" label="新密码" rules={[{ required: true }, { min: 12 }]}
            extra="至少 12 位，包含大写字母、小写字母和数字。修改后所有会话将退出。">
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <Form.Item name="confirmation" label="确认新密码" dependencies={["password"]}
            rules={[{ required: true }, ({ getFieldValue }) => ({
              validator: (_, value) => value === getFieldValue("password") ? Promise.resolve() : Promise.reject(new Error("两次输入的密码不一致")),
            })]}>
            <Input.Password autoComplete="new-password" />
          </Form.Item>
          <div><Button type="primary" htmlType="submit" loading={busy}>修改并重新登录</Button></div>
        </Form>
      </Card>
    </div>
  );
}
