import { App as AntdApp, Button, Form, Input, Tooltip } from "antd";
import { ArrowRight, Bot, FileText, Moon, ShieldCheck, Sparkles, Sun, Terminal } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { ApiError, markAuthenticatedSession, request, type UserProfile } from "../api";
import { BrandLogo } from "../components/BrandLogo";
import { useTheme } from "../ThemeProvider";

const RUNTIME_CAPS = ["PydanticAI", "AG-UI SSE", "OpenSandbox", "pgvector", "Vision OCR"];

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
      markAuthenticatedSession(data.user);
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

  const toggleTheme = () => {
    setPreference(resolvedTheme === "dark" ? "light" : "dark");
  };

  return (
    <div className="yp-login-split">
      <section className="yp-login-stage" aria-label="Y-Point 运行时概览">
        <div className="yp-login-stage-top">
          <BrandLogo size={30} />
          <span className="yp-login-version yp-mono">v2.0</span>
        </div>

        <div className="yp-login-stage-main">
          <h1 className="yp-login-hero-title">多 Agent 协同与容器沙箱运行时</h1>
          <p className="yp-login-hero-desc">
            任务拆解、专家委派、长文档 OCR 检索与可治理脚本沙箱，统一收敛于一处透明可控的自托管工作台。
          </p>

          <div className="yp-login-preview" aria-hidden="true">
            <div className="yp-login-preview-bar">
              <span className="yp-login-preview-title">Q4 区域仓履约 SLA 专项复盘</span>
              <span className="yp-status-pill is-success">
                <span className="yp-status-dot" />
                <span className="yp-mono">AG-UI SSE · 4.82s</span>
              </span>
            </div>

            <div className="yp-login-preview-trace">
              <Sparkles size={13} style={{ color: "var(--yp-color-brand)", flexShrink: 0 }} />
              <span>思考与执行过程</span>
              <span className="yp-turn-trace-tag">思考</span>
              <span className="yp-turn-trace-tag">步骤 3/3</span>
              <span className="yp-turn-trace-tag">工具 × 4</span>
            </div>

            <div className="yp-login-timeline">
              <div className="yp-login-step">
                <span className="yp-login-step-icon is-brand">
                  <Bot size={14} />
                </span>
                <div className="yp-login-step-body">
                  <div className="yp-login-step-head">
                    <span>协调主 Agent · 任务拆解与委派</span>
                    <span className="yp-mono yp-login-step-meta">Y-Point 协调助手</span>
                  </div>
                  <div className="yp-login-step-desc">
                    自动匹配技能包 fulfillment-sla-review，委派「供应链履约分析专家」核验 18,420 单
                  </div>
                </div>
              </div>

              <div className="yp-login-step">
                <span className="yp-login-step-icon is-success">
                  <Terminal size={14} />
                </span>
                <div className="yp-login-step-body">
                  <div className="yp-login-step-head">
                    <span>pgvector 混合检索 · OpenSandbox 隔离执行</span>
                    <span className="yp-mono yp-login-step-meta">python:3.12-slim · 1,480 ms</span>
                  </div>
                  <div className="yp-login-step-desc">
                    命中《2026 履约考核制度》第 4.2 条并完成容器脚本归因校验（exit_code=0）
                  </div>
                </div>
              </div>

              <div className="yp-login-step">
                <span className="yp-login-step-icon is-cyan">
                  <FileText size={14} />
                </span>
                <div className="yp-login-step-body">
                  <div className="yp-login-step-head">
                    <span>Canvas 报告产物交付</span>
                    <span className="yp-mono yp-login-step-meta">MD · 2.3 KB</span>
                  </div>
                  <div className="yp-login-step-desc">
                    Q4_华东华南履约SLA专项复盘报告.md · 支持右侧无遮罩分栏对照审阅
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div className="yp-login-stage-foot">
          <div className="yp-login-caps">
            {RUNTIME_CAPS.map((cap) => (
              <span key={cap} className="yp-runtime-pill">
                <span className="yp-runtime-pill-dot" aria-hidden="true" />
                <span>{cap}</span>
              </span>
            ))}
          </div>
          <div className="yp-login-stage-note">
            <ShieldCheck size={13} />
            <span>Self-Hosted · Fernet 凭据加密 · 内置可观测看板</span>
          </div>
        </div>
      </section>

      <main className="yp-login-auth">
        <div className="yp-login-auth-top">
          <div className="yp-login-mobile-brand">
            <BrandLogo size={28} />
          </div>
          <Tooltip title={resolvedTheme === "dark" ? "切换到浅色主题" : "切换到深色主题"}>
            <button
              type="button"
              className="yp-login-theme-btn"
              aria-label="切换主题"
              onClick={toggleTheme}
            >
              {resolvedTheme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
              <span>{resolvedTheme === "dark" ? "浅色" : "深色"}</span>
            </button>
          </Tooltip>
        </div>

        <div className="yp-login-form-wrap">
          <div className="yp-login-form-head">
            <h2 className="yp-login-form-title">登录工作台</h2>
            <p className="yp-login-form-sub">输入管理员或成员账号进入 Y-Point。</p>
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
            <Button
              htmlType="submit"
              block
              size="large"
              loading={submitting}
              className="yp-login-submit-btn"
            >
              <span>进入工作台</span>
              {!submitting ? <ArrowRight size={15} /> : null}
            </Button>
          </Form>

          <div className="yp-login-hint">
            <span>本地开发默认账号</span>
            <button type="button" className="yp-login-fill-btn yp-mono" onClick={handleFillDevAccount}>
              admin / admin123
            </button>
          </div>
        </div>
      </main>
    </div>
  );
}
