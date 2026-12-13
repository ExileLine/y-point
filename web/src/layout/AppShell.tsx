import { App as AntdApp, Button, Drawer, Tooltip } from "antd";
import {
  Activity,
  BookOpen,
  Bot,
  ChevronLeft,
  ChevronRight,
  Cpu,
  KeyRound,
  LogOut,
  Menu,
  MessageSquare,
  Moon,
  Search,
  ShieldCheck,
  Sparkles,
  Sun,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";

import { request, setAuthToken, type UserProfile } from "../api";
import { BrandLogo } from "../components/BrandLogo";
import { CommandPalette } from "../components/CommandPalette";
import { useTheme } from "../ThemeProvider";

interface NavGroup {
  label: string;
  items: Array<{ to: string; label: string; icon: LucideIcon }>;
}

const NAV_GROUPS: NavGroup[] = [
  {
    label: "工作区",
    items: [
      { to: "/chat", label: "对话", icon: MessageSquare },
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
    label: "开发者",
    items: [
      { to: "/sandbox", label: "沙箱治理", icon: ShieldCheck },
      { to: "/api-keys", label: "API Keys", icon: KeyRound },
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
  const { resolvedTheme, setPreference } = useTheme();
  const { message } = AntdApp.useApp();
  const [user, setUser] = useState<UserProfile | null>(null);
  const [collapsed, setCollapsed] = useState<boolean>(() => readSidebarCollapsed());
  const [cmdOpen, setCmdOpen] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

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
    setAuthToken(null);
    message.success("已退出登录");
    navigate("/login", { replace: true });
  };

  const toggleTheme = () => {
    setPreference(resolvedTheme === "dark" ? "light" : "dark");
  };

  const displayName = user?.nickname || user?.username || "管理员";
  const avatarInitial = displayName.trim().slice(0, 1).toUpperCase() || "A";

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
          {NAV_GROUPS.map((group, groupIdx) => (
            <div key={group.label} className="yp-nav-group">
              {!collapsed ? (
                <div className="yp-nav-group-label">{group.label}</div>
              ) : groupIdx > 0 ? (
                <div className="yp-nav-divider" />
              ) : null}
              {group.items.map((item) => {
                const Icon = item.icon;
                const link = (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    className={({ isActive }) => `yp-nav-item${isActive ? " active" : ""}`}
                  >
                    <Icon size={16} />
                    {!collapsed ? <span>{item.label}</span> : null}
                  </NavLink>
                );
                return collapsed ? (
                  <Tooltip key={item.to} placement="right" title={item.label}>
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
            <div className="yp-sidebar-user">
              <span className="yp-user-avatar" aria-hidden="true">
                {avatarInitial}
              </span>
              <div style={{ minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                <div style={{ fontSize: 13, fontWeight: 500, lineHeight: 1.3 }}>{displayName}</div>
                <div style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)", lineHeight: 1.3 }}>
                  {user?.username || "admin"}
                </div>
              </div>
            </div>
          ) : null}
          <div style={{ display: "flex", flexDirection: collapsed ? "column" : "row", alignItems: "center", gap: 4 }}>
            <Tooltip placement={collapsed ? "right" : "top"} title={resolvedTheme === "dark" ? "切换浅色主题" : "切换深色主题"}>
              <Button
                type="text"
                size="small"
                aria-label="切换主题"
                icon={resolvedTheme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
                onClick={toggleTheme}
              />
            </Tooltip>
            <Tooltip placement={collapsed ? "right" : "top"} title="退出登录">
              <Button
                type="text"
                size="small"
                aria-label="退出登录"
                icon={<LogOut size={15} />}
                onClick={handleLogout}
              />
            </Tooltip>
          </div>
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
          {NAV_GROUPS.map((group) => (
            <div key={group.label} className="yp-nav-group">
              <div className="yp-nav-group-label">{group.label}</div>
              {group.items.map((item) => {
                const Icon = item.icon;
                return (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    className={({ isActive }) => `yp-nav-item${isActive ? " active" : ""}`}
                    onClick={() => setMobileNavOpen(false)}
                  >
                    <Icon size={16} />
                    <span>{item.label}</span>
                  </NavLink>
                );
              })}
            </div>
          ))}
        </nav>
        <div className="yp-sidebar-footer">
          <div className="yp-sidebar-user">
            <span className="yp-user-avatar" aria-hidden="true">
              {avatarInitial}
            </span>
            <div style={{ minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              <div style={{ fontSize: 13, fontWeight: 500, lineHeight: 1.3 }}>{displayName}</div>
              <div style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)", lineHeight: 1.3 }}>
                {user?.username || "admin"}
              </div>
            </div>
          </div>
          <Button
            type="text"
            size="small"
            aria-label="退出登录"
            icon={<LogOut size={15} />}
            onClick={handleLogout}
          />
        </div>
      </Drawer>

      <CommandPalette open={cmdOpen} onClose={() => setCmdOpen(false)} />
    </div>
  );
}
