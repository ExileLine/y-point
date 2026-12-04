import { useState } from "react";
import { Alert, Button, Form, Input, Radio } from "antd";
import { changePassword } from "./api";
import { useThemePreference } from "./ThemeProvider";
import { PageHeader } from "./components/ResourcePage";
import { newPasswordRules } from "./components/password-rules";
import "./styles/account-settings.css";

type PasswordFields = { current: string; password: string; confirmation: string };

export default function AccountSettings() {
  const { preference, setPreference } = useThemePreference();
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
    <div className="account-settings resource-page">
      <PageHeader title="个人设置" />
      <section className="resource-surface account-section" aria-labelledby="appearance-heading">
        <h2 id="appearance-heading">外观</h2>
        <Radio.Group name="theme" aria-label="外观" value={preference}
          options={[{ label: "跟随系统", value: "system" }, { label: "浅色", value: "light" }, { label: "深色", value: "dark" }]}
          onChange={(event) => setPreference(event.target.value)} />
      </section>
      <section className="resource-surface account-section" aria-labelledby="security-heading">
        <h2 id="security-heading">修改密码</h2>
        <Form<PasswordFields> className="account-password-form" layout="vertical" onFinish={submit} disabled={busy}>
          {error && <Alert type="error" showIcon message={error} />}
          <Form.Item name="current" label="当前密码" rules={[{ required: true }]}>
            <Input.Password autoComplete="current-password" />
          </Form.Item>
          <Form.Item name="password" label="新密码" rules={newPasswordRules}
            extra="至少 12 个字符，包含大小写字母和数字。修改后所有会话将退出。">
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
      </section>
    </div>
  );
}
