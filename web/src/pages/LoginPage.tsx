import { App as AntdApp, Button, Form, Input } from "antd";
import { Moon, Sun } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { ApiError, request, setAuthToken, type UserProfile } from "../api";
import { BrandLogo } from "../components/BrandLogo";
import { useTheme } from "../ThemeProvider";

export default function LoginPage() {
  const navigate = useNavigate();
  const { message } = AntdApp.useApp();
  const { resolvedTheme, setPreference } = useTheme();
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm<{ username: string; password: string }>();

  const handleFinish = async (values: { username: string; password: string }) => {
    setSubmitting(true);
    try {
      const data = await request<{ token: string; user: UserProfile }>("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify(values),
      });
      setAuthToken(data.token);
      message.success("登录成功");
      navigate("/chat", { replace: true });
    } catch (err) {
      const text = err instanceof ApiError ? err.message : "登录失败，请检查服务是否启动";
      message.error(text);
    } finally {
      setSubmitting(false);
    }
  };

  const handleFillDevAccount = () => {
    form.setFieldsValue({ username: "admin", password: "admin123" });
    message.info("已填充本地开发默认账号");
  };

  return (
    <div className="yp-login-page">
      <div className="yp-login-box">
        <div className="yp-login-head">
          <div style={{ width: "100%", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <BrandLogo size={34} />
            <Button
              type="text"
              size="small"
              aria-label="切换主题"
              icon={resolvedTheme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
              onClick={() => setPreference(resolvedTheme === "dark" ? "light" : "dark")}
            />
          </div>
          <p className="yp-page-subtitle">轻量自托管多 Agent 协同与脚本沙箱运行平台</p>
        </div>

        <Form
          form={form}
          layout="vertical"
          initialValues={{ username: "admin", password: "" }}
          onFinish={handleFinish}
          requiredMark={false}
        >
          <Form.Item
            label="用户名"
            name="username"
            rules={[{ required: true, message: "请输入用户名" }]}
          >
            <Input placeholder="输入管理员用户名" autoComplete="username" size="large" />
          </Form.Item>
          <Form.Item
            label="密码"
            name="password"
            rules={[{ required: true, message: "请输入密码" }]}
          >
            <Input.Password placeholder="输入密码" autoComplete="current-password" size="large" />
          </Form.Item>
          <Button type="primary" htmlType="submit" block size="large" loading={submitting} style={{ marginTop: 4 }}>
            进入工作台
          </Button>
        </Form>

        <div className="yp-login-hint">
          <span>本地开发默认账号</span>
          <button type="button" className="yp-login-fill-btn yp-mono" onClick={handleFillDevAccount}>
            admin / admin123
          </button>
        </div>
      </div>
    </div>
  );
}
