import { useRef, useState } from "react";
import { Alert, Button, Form, Input, Space } from "antd";
import { login, type User } from "./api";
import "./styles/login.css";

type Credentials = { identifier: string; password: string };

export default function Login({ onSuccess }: { onSuccess: (user: User) => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [passwordVisible, setPasswordVisible] = useState(false);
  const submitting = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);

  async function submit(values: Credentials) {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError("");
    try {
      onSuccess(await login(values.identifier, values.password));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "登录失败，请重试。");
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <main className="login-page">
      <a className="skip-link" href="#login-title" onClick={(event) => {
        event.preventDefault();
        heading.current?.focus();
      }}>跳转到主内容</a>
      <section className="login-panel" aria-labelledby="login-title" aria-busy={busy}>
        <header className="login-heading">
          <div className="login-brand">
            <img src="/brand-icon.png" alt="" className="login-icon" />
            <img src="/brand-wordmark.png" alt="Y-Point" className="brand-wordmark login-wordmark" />
          </div>
          <h1 id="login-title" ref={heading} tabIndex={-1}>登录</h1>
          <p>进入你的 Agent 工作区。</p>
        </header>
        {error && <Alert type="error" showIcon message={error} className="login-error" />}
        <Form<Credentials> layout="vertical" onFinish={submit} requiredMark={false} disabled={busy} scrollToFirstError={{ focus: true }}>
          <Form.Item name="identifier" label="用户名或邮箱" rules={[
            { required: true, message: "请输入用户名或邮箱" },
            { min: 3, max: 256, message: "用户名或邮箱应为 3 至 256 个字符" },
          ]}>
            <Input autoComplete="username" />
          </Form.Item>
          <Form.Item label="密码" htmlFor="login-password">
            <Space.Compact block>
              <Form.Item name="password" noStyle rules={[{ required: true, message: "请输入密码" }]}>
                <Input id="login-password" type={passwordVisible ? "text" : "password"} autoComplete="current-password" />
              </Form.Item>
              <Button htmlType="button" aria-label={passwordVisible ? "隐藏密码" : "显示密码"}
                onClick={() => setPasswordVisible(value => !value)}>
                {passwordVisible ? "隐藏" : "显示"}
              </Button>
            </Space.Compact>
          </Form.Item>
          <Button type="primary" htmlType="submit" block loading={busy}>登录</Button>
        </Form>
      </section>
    </main>
  );
}
