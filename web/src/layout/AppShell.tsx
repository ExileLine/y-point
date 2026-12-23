import { App as AntdApp, Button, Drawer, Dropdown, Form, Input, Modal, Tooltip, type MenuProps } from "antd";
import {
  Activity,
  BookOpen,
  Bot,
  ChevronLeft,
  ChevronRight,
  ChevronsUpDown,
  Clock,
  Cpu,
  Inbox,
  KeyRound,
  LayoutGrid,
  Library,
  Lock,
  LogOut,
  Menu,
  MessageSquare,
  Moon,
  Search,
  ShieldCheck,
  Sparkles,
  Sun,
  Users,
  UsersRound,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";

import {
  ApiError,
  changeMyPassword,
  clearAuthenticatedSession,
  fetchInboxSummary,
  getCachedUser,
  INBOX_UPDATED_EVENT,
  markAuthenticatedSession,
  request,
  type InboxSummary,
  type UserProfile,
} from "../api";
import { BrandLogo } from "../components/BrandLogo";
import { CommandPalette } from "../components/CommandPalette";
import { useTheme } from "../ThemeProvider";

interface NavGroup {
  label: string;
  items: Array<{ to: string; label: string; icon: LucideIcon; adminOnly?: boolean }>;
}

interface ChangePasswordFormValues {
  current_password: string;
  new_password: string;
  confirm_password: string;
}

const NAV_GROUPS: NavGroup[] = [
  {
    label: "工作区",
    items: [
      { to: "/chat", label: "对话", icon: MessageSquare },
      { to: "/inbox", label: "收件箱", icon: Inbox },
      { to: "/apps", label: "轻应用", icon: LayoutGrid },
      { to: "/teams", label: "智能体团队", icon: UsersRound },
      { to: "/workshop", label: "长文工坊", icon: Library },
      { to: "/automations", label: "定时任务", icon: Clock },
      { to: "/runs", label: "运行记录", icon: Activity },
    ],
  },
  {
    label: "能力资产",
    items: [
      { to: "/agents", label: "Agent 管理", icon: Bot },
      { to: "/models", label: "模型管理", icon: Cpu },
      { to: "/tools", label: "工具与 MCP", icon: Wrench },
      { to: "/skills", label: "技能 Skills", icon: Sparkles },
      { to: "/knowledge-bases", label: "知识库", icon: BookOpen },
    ],
  },
  {
    label: "系统与开发",
    items: [
      { to: "/sandbox", label: "沙箱治理", icon: ShieldCheck },
      { to: "/api-keys", label: "API Keys", icon: KeyRound },
      { to: "/users", label: "用户管理", icon: Users, adminOnly: true },
    ],
  },
];

const SIDEBAR_STORAGE_KEY = "yp.sidebar.collapsed";

function readSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

export function AppShell() {
  const navigate = useNavigate();
  const location = useLocation();
  const { resolvedTheme, setPreference } = useTheme();
  const { message } = AntdApp.useApp();
  const [user, setUser] = useState<UserProfile | null>(() => getCachedUser());
  const [inboxSummary, setInboxSummary] = useState<InboxSummary | null>(null);
  const [collapsed, setCollapsed] = useState<boolean>(() => readSidebarCollapsed());
  const [cmdOpen, setCmdOpen] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [pwdModalOpen, setPwdModalOpen] = useState(false);
  const [pwdSubmitting, setPwdSubmitting] = useState(false);
  const [pwdForm] = Form.useForm<ChangePasswordFormValues>();

  const isAdmin = Boolean(user?.is_admin);
  const visibleNavGroups = useMemo(
    () =>
      NAV_GROUPS.map((group) => ({
        ...group,
        items: group.items.filter((item) => !item.adminOnly || isAdmin),
      })).filter((group) => group.items.length > 0),
    [isAdmin],
  );

  const toggleCollapsed = () => {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SIDEBAR_STORAGE_KEY, next ? "1" : "0");
      } catch {
        // 忽略受限存储环境异常
      }
      return next;
    });
  };

  useEffect(() => {
    let active = true;
    request<UserProfile>("/api/v1/auth/me")
      .then((profile) => {
        if (active) {
          markAuthenticatedSession(profile);
          setUser(profile);
        }
      })
      .catch(() => {
        // 401 已由 request() 统一跳转登录页
      });
    return () => {
      active = false;
    };
  }, []);

  const refreshInboxBadge = useCallback(async () => {
    try {
      const data = await fetchInboxSummary();
      setInboxSummary(data);
    } catch {
      // 忽略网络瞬断
    }
  }, []);

  useEffect(() => {
    void refreshInboxBadge();
  }, [location.pathname, refreshInboxBadge]);

  useEffect(() => {
    const onUpdated = (ev: Event) => {
      const detail = (ev as CustomEvent<InboxSummary | undefined>).detail;
      if (detail && typeof detail.badge_total === "number") {
        setInboxSummary(detail);
      } else {
        void refreshInboxBadge();
      }
    };
    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        void refreshInboxBadge();
      }
    };
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void refreshInboxBadge();
      }
    }, 30_000);
    window.addEventListener(INBOX_UPDATED_EVENT, onUpdated);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener(INBOX_UPDATED_EVENT, onUpdated);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [refreshInboxBadge]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmdOpen((prev) => !prev);
      } else if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === "o") {
        e.preventDefault();
        navigate("/chat?new=1");
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [navigate]);

  const handleLogout = async () => {
    try {
      await request("/api/v1/auth/logout", { method: "POST" });
    } catch {
      // 忽略退出异常，强制清理本地令牌
    }
    clearAuthenticatedSession();
    message.success("已退出登录");
    navigate("/login", { replace: true });
  };

  const toggleTheme = () => {
    setPreference(resolvedTheme === "dark" ? "light" : "dark");
  };

  const handleOpenChangePwd = () => {
    pwdForm.resetFields();
    setMobileNavOpen(false);
    setPwdModalOpen(true);
  };

  const handleChangePassword = async (values: ChangePasswordFormValues) => {
    setPwdSubmitting(true);
    try {
      const res = await changeMyPassword(values.current_password, values.new_password);
      if (res?.user) {
        markAuthenticatedSession(res.user);
        setUser(res.user);
      }
      message.success("密码已更新，其他设备会话已自动失效");
      setPwdModalOpen(false);
      pwdForm.resetFields();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "修改密码失败");
    } finally {
      setPwdSubmitting(false);
    }
  };

  const displayName = user?.nickname || user?.username || "管理员";
  const avatarInitial = displayName.trim().slice(0, 1).toUpperCase() || "A";

  const accountMenuItems: MenuProps["items"] = [
    {
      key: "change-password",
      icon: <Lock size={14} />,
      label: "修改密码",
      onClick: handleOpenChangePwd,
    },
    { type: "divider" },
    {
      key: "logout",
      icon: <LogOut size={14} />,
      label: "退出登录",
      danger: true,
      onClick: () => void handleLogout(),
    },
  ];

  return (
    <div className="yp-app-shell">
      <aside className={`yp-sidebar${collapsed ? " collapsed" : ""}`} aria-label="主导航">
        <Tooltip placement="right" title={collapsed ? "展开导航栏" : "收起导航栏"}>
          <button
            type="button"
            className="yp-sidebar-edge-toggle"
            aria-label={collapsed ? "展开导航栏" : "收起导航栏"}
            onClick={toggleCollapsed}
          >
            {collapsed ? <ChevronRight size={14} /> : <ChevronLeft size={14} />}
          </button>
        </Tooltip>

        <div className="yp-sidebar-header">
          <BrandLogo size={collapsed ? 25 : 27} showWordmark={!collapsed} />
        </div>

        <div className="yp-sidebar-cmd-wrap">
          {collapsed ? (
            <Tooltip placement="right" title="快捷命令 (⌘K)">
              <button
                type="button"
                className="yp-sidebar-cmd-btn collapsed"
                aria-label="打开快捷命令"
                onClick={() => setCmdOpen(true)}
              >
                <Search size={15} />
              </button>
            </Tooltip>
          ) : (
            <button
              type="button"
              className="yp-sidebar-cmd-btn"
              onClick={() => setCmdOpen(true)}
            >
              <span style={{ display: "inline-flex", alignItems: "center", gap: 7 }}>
                <Search size={14} />
                <span>快速跳转</span>
              </span>
              <kbd className="yp-cmd-kbd">⌘K</kbd>
            </button>
          )}
        </div>

        <nav className="yp-sidebar-nav">
          {visibleNavGroups.map((group, groupIdx) => (
            <div key={group.label} className="yp-nav-group">
              {!collapsed ? (
                <div className="yp-nav-group-label">{group.label}</div>
              ) : groupIdx > 0 ? (
                <div className="yp-nav-divider" />
              ) : null}
              {group.items.map((item) => {
                const Icon = item.icon;
                const isInboxItem = item.to === "/inbox";
                const badgeCount = isInboxItem ? inboxSummary?.badge_total || 0 : 0;
                const badgeUrgent = Boolean(isInboxItem && inboxSummary?.has_urgent);
                const tooltipTitle =
                  isInboxItem && badgeCount > 0
                    ? `${item.label}（${badgeCount} 项待处理${badgeUrgent ? `，含 ${inboxSummary?.pending_actions} 项待拍板` : ""}）`
                    : item.label;
                const link = (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    className={({ isActive }) => `yp-nav-item${isActive ? " active" : ""}`}
                  >
                    <Icon size={16} />
                    {!collapsed ? <span style={{ flex: 1 }}>{item.label}</span> : null}
                    {badgeCount > 0 ? (
                      collapsed ? (
                        <span className={`yp-nav-badge-dot${badgeUrgent ? " is-urgent" : ""}`} />
                      ) : (
                        <span className={`yp-nav-badge yp-mono${badgeUrgent ? " is-urgent" : ""}`}>
                          {badgeCount > 99 ? "99+" : badgeCount}
                        </span>
                      )
                    ) : null}
                  </NavLink>
                );
                return collapsed ? (
                  <Tooltip key={item.to} placement="right" title={tooltipTitle}>
                    {link}
                  </Tooltip>
                ) : (
                  link
                );
              })}
            </div>
          ))}
        </nav>

        <div className="yp-sidebar-footer">
          {!collapsed ? (
            <>
              <Dropdown menu={{ items: accountMenuItems }} trigger={["click"]} placement="topLeft">
                <button
                  type="button"
                  className="yp-sidebar-user-btn"
                  title={`${displayName} (@${user?.username || "admin"})`}
                  aria-label="账号菜单"
                >
                  <span className="yp-user-avatar" aria-hidden="true">
                    {avatarInitial}
                  </span>
                  <div className="yp-sidebar-user-text">
                    <div className="yp-sidebar-user-name">{displayName}</div>
                    <div className="yp-sidebar-user-handle">{user?.username || "admin"}</div>
                  </div>
                  <ChevronsUpDown size={13} className="yp-sidebar-user-caret" aria-hidden="true" />
                </button>
              </Dropdown>
              <div style={{ display: "flex", alignItems: "center", flexShrink: 0 }}>
                <Tooltip placement="top" title={resolvedTheme === "dark" ? "切换浅色主题" : "切换深色主题"}>
                  <Button
                    type="text"
                    size="small"
                    aria-label="切换主题"
                    icon={resolvedTheme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
                    onClick={toggleTheme}
                  />
                </Tooltip>
              </div>
            </>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 4 }}>
              <Tooltip placement="right" title="修改密码">
                <Button
                  type="text"
                  size="small"
                  aria-label="修改密码"
                  icon={<Lock size={15} />}
                  onClick={handleOpenChangePwd}
                />
              </Tooltip>
              <Tooltip placement="right" title={resolvedTheme === "dark" ? "切换浅色主题" : "切换深色主题"}>
                <Button
                  type="text"
                  size="small"
                  aria-label="切换主题"
                  icon={resolvedTheme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
                  onClick={toggleTheme}
                />
              </Tooltip>
              <Tooltip placement="right" title="退出登录">
                <Button
                  type="text"
                  size="small"
                  aria-label="退出登录"
                  icon={<LogOut size={15} />}
                  onClick={handleLogout}
                />
              </Tooltip>
            </div>
          )}
        </div>
      </aside>
      <main className="yp-main-area">
        <header className="yp-mobile-topbar">
          <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
            <Button
              type="text"
              size="small"
              aria-label="打开主导航"
              icon={<Menu size={18} />}
              onClick={() => setMobileNavOpen(true)}
            />
            <BrandLogo size={22} />
          </div>
          <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
            <Button
              type="text"
              size="small"
              aria-label="打开快捷命令"
              icon={<Search size={16} />}
              onClick={() => setCmdOpen(true)}
            />
            <Button
              type="text"
              size="small"
              aria-label="切换主题"
              icon={resolvedTheme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
              onClick={toggleTheme}
            />
          </div>
        </header>
        <Outlet />
      </main>

      <Drawer
        placement="left"
        width={248}
        open={mobileNavOpen}
        onClose={() => setMobileNavOpen(false)}
        title={<BrandLogo size={24} />}
        styles={{ body: { padding: 0, display: "flex", flexDirection: "column" } }}
      >
        <nav className="yp-sidebar-nav" style={{ padding: 12 }}>
          {visibleNavGroups.map((group) => (
            <div key={group.label} className="yp-nav-group">
              <div className="yp-nav-group-label">{group.label}</div>
              {group.items.map((item) => {
                const Icon = item.icon;
                const isInboxItem = item.to === "/inbox";
                const badgeCount = isInboxItem ? inboxSummary?.badge_total || 0 : 0;
                const badgeUrgent = Boolean(isInboxItem && inboxSummary?.has_urgent);
                return (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    className={({ isActive }) => `yp-nav-item${isActive ? " active" : ""}`}
                    onClick={() => setMobileNavOpen(false)}
                  >
                    <Icon size={16} />
                    <span style={{ flex: 1 }}>{item.label}</span>
                    {badgeCount > 0 ? (
                      <span className={`yp-nav-badge yp-mono${badgeUrgent ? " is-urgent" : ""}`}>
                        {badgeCount > 99 ? "99+" : badgeCount}
                      </span>
                    ) : null}
                  </NavLink>
                );
              })}
            </div>
          ))}
        </nav>
        <div className="yp-sidebar-footer">
          <Dropdown menu={{ items: accountMenuItems }} trigger={["click"]} placement="topLeft">
            <button
              type="button"
              className="yp-sidebar-user-btn"
              title={`${displayName} (@${user?.username || "admin"})`}
              aria-label="账号菜单"
            >
              <span className="yp-user-avatar" aria-hidden="true">
                {avatarInitial}
              </span>
              <div className="yp-sidebar-user-text">
                <div className="yp-sidebar-user-name">{displayName}</div>
                <div className="yp-sidebar-user-handle">{user?.username || "admin"}</div>
              </div>
              <ChevronsUpDown size={13} className="yp-sidebar-user-caret" aria-hidden="true" />
            </button>
          </Dropdown>
          <div style={{ display: "inline-flex", alignItems: "center", flexShrink: 0 }}>
            <Button
              type="text"
              size="small"
              aria-label="切换主题"
              icon={resolvedTheme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
              onClick={toggleTheme}
            />
          </div>
        </div>
      </Drawer>

      <Modal
        open={pwdModalOpen}
        title="修改登录密码"
        okText="保存新密码"
        cancelText="取消"
        confirmLoading={pwdSubmitting}
        onCancel={() => setPwdModalOpen(false)}
        onOk={() => pwdForm.submit()}
        destroyOnHidden
        width={420}
      >
        <Form<ChangePasswordFormValues>
          form={pwdForm}
          layout="vertical"
          onFinish={(values) => void handleChangePassword(values)}
          style={{ marginTop: 12 }}
        >
          <Form.Item
            name="current_password"
            label="当前密码"
            rules={[{ required: true, message: "请输入当前密码" }]}
          >
            <Input.Password placeholder="请输入当前密码" autoComplete="current-password" />
          </Form.Item>
          <Form.Item
            name="new_password"
            label="新密码"
            rules={[
              { required: true, message: "请输入新密码" },
              { min: 8, message: "新密码至少 8 位字符" },
              {
                validator: (_, val: string | undefined) => {
                  if (!val) return Promise.resolve();
                  const byteLen = new TextEncoder().encode(val).length;
                  if (byteLen > 72) return Promise.reject(new Error("密码 UTF-8 字节长度不能超过 72"));
                  return Promise.resolve();
                },
              },
            ]}
          >
            <Input.Password placeholder="至少 8 位字符" autoComplete="new-password" />
          </Form.Item>
          <Form.Item
            name="confirm_password"
            label="确认新密码"
            dependencies={["new_password"]}
            rules={[
              { required: true, message: "请再次输入新密码" },
              ({ getFieldValue }) => ({
                validator(_, value) {
                  if (!value || getFieldValue("new_password") === value) {
                    return Promise.resolve();
                  }
                  return Promise.reject(new Error("两次输入的新密码不一致"));
                },
              }),
            ]}
          >
            <Input.Password placeholder="请再次输入新密码" autoComplete="new-password" />
          </Form.Item>
        </Form>
      </Modal>

      <CommandPalette open={cmdOpen} isAdmin={isAdmin} onClose={() => setCmdOpen(false)} />
    </div>
  );
}
