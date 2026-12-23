import { Input, Modal } from "antd";
import {
  Activity,
  BookOpen,
  Bot,
  Clock,
  Cpu,
  Inbox,
  KeyRound,
  LayoutGrid,
  Library,
  MessageSquare,
  Moon,
  Plus,
  Search,
  ShieldCheck,
  Sparkles,
  Sun,
  Users,
  UsersRound,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ComponentRef, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { useNavigate } from "react-router-dom";

import { getCachedUser, request, type AgentItem, type PaginatedResult, type SessionItem } from "../api";
import { useTheme } from "../ThemeProvider";

interface CommandItem {
  id: string;
  label: string;
  hint?: string;
  group: string;
  keywords: string;
  icon: LucideIcon;
  action: () => void | Promise<void>;
}

interface CommandPaletteProps {
  open: boolean;
  isAdmin?: boolean;
  onClose: () => void;
}

export function CommandPalette({ open, isAdmin, onClose }: CommandPaletteProps) {
  const navigate = useNavigate();
  const { resolvedTheme, setPreference } = useTheme();
  const effectiveIsAdmin = isAdmin ?? Boolean(getCachedUser()?.is_admin);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const [recentSessions, setRecentSessions] = useState<SessionItem[]>([]);
  const [recentAgents, setRecentAgents] = useState<AgentItem[]>([]);
  const inputRef = useRef<ComponentRef<typeof Input> | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const scrollOnKeyRef = useRef(false);

  const items: CommandItem[] = useMemo(() => {
    const base: CommandItem[] = [
      {
        id: "action-new-chat",
        label: "新建对话",
        hint: "⌘⇧O",
        group: "快捷操作",
        keywords: "new chat session 新建 对话 会话",
        icon: Plus,
        action: () => {
          navigate("/chat?new=1");
        },
      },
      {
        id: "action-new-workshop",
        label: "新建长文 / 写书工程",
        hint: "/workshop?new=1",
        group: "快捷操作",
        keywords: "workshop book long document whitepaper docx 写书 长文 工坊 白皮书 手册 合稿",
        icon: Library,
        action: () => {
          navigate("/workshop?new=1");
        },
      },
      {
        id: "action-new-app",
        label: "发布业务轻应用",
        hint: "/apps?new=1",
        group: "快捷操作",
        keywords: "app publish form portal 轻应用 发布 表单 门户 业务工具",
        icon: LayoutGrid,
        action: () => {
          navigate("/apps?new=1");
        },
      },
      {
        id: "action-toggle-theme",
        label: resolvedTheme === "dark" ? "切换到浅色主题" : "切换到深色主题",
        hint: resolvedTheme === "dark" ? "Daylight Paper" : "Obsidian Neutral",
        group: "快捷操作",
        keywords: "theme dark light 主题 浅色 深色 暗黑",
        icon: resolvedTheme === "dark" ? Sun : Moon,
        action: () => {
          setPreference(resolvedTheme === "dark" ? "light" : "dark");
        },
      },
      {
        id: "nav-chat",
        label: "对话工作台",
        hint: "/chat",
        group: "页面导航",
        keywords: "chat 对话 聊天",
        icon: MessageSquare,
        action: () => navigate("/chat"),
      },
      {
        id: "nav-inbox",
        label: "批阅收件箱",
        hint: "/inbox",
        group: "页面导航",
        keywords: "inbox approval interrupt sop report alert 收件箱 奏折 批阅 待办 审批 早报 告警",
        icon: Inbox,
        action: () => navigate("/inbox"),
      },
      {
        id: "nav-apps",
        label: "轻应用门户",
        hint: "/apps",
        group: "页面导航",
        keywords: "apps published app portal form tool 轻应用 应用 广场 门户 表单 业务工具",
        icon: LayoutGrid,
        action: () => navigate("/apps"),
      },
      {
        id: "nav-teams",
        label: "智能体团队",
        hint: "/teams",
        group: "页面导航",
        keywords: "teams agent team sop pipeline review 智能体 团队 招兵买马 三省六部 质检",
        icon: UsersRound,
        action: () => navigate("/teams"),
      },
      {
        id: "nav-workshop",
        label: "长文工坊",
        hint: "/workshop",
        group: "页面导航",
        keywords: "workshop book docx long document 長文 长文 工坊 写书 白皮书 断点续跑 合稿",
        icon: Library,
        action: () => navigate("/workshop"),
      },
      {
        id: "nav-automations",
        label: "定时任务",
        hint: "/automations",
        group: "页面导航",
        keywords: "automations cron schedule webhook 定时 自动化 调度 飞书 企微 钉钉",
        icon: Clock,
        action: () => navigate("/automations"),
      },
      {
        id: "nav-runs",
        label: "运行记录",
        hint: "/runs",
        group: "页面导航",
        keywords: "runs trace 运行 记录 日志 树",
        icon: Activity,
        action: () => navigate("/runs"),
      },
      {
        id: "nav-agents",
        label: "Agent 管理",
        hint: "/agents",
        group: "页面导航",
        keywords: "agents 智能体 助手 协同",
        icon: Bot,
        action: () => navigate("/agents"),
      },
      {
        id: "nav-models",
        label: "模型管理",
        hint: "/models",
        group: "页面导航",
        keywords: "models llm provider 模型 供应商 embedding",
        icon: Cpu,
        action: () => navigate("/models"),
      },
      {
        id: "nav-tools",
        label: "工具与 MCP",
        hint: "/tools",
        group: "页面导航",
        keywords: "tools mcp webhook 工具 连接器",
        icon: Wrench,
        action: () => navigate("/tools"),
      },
      {
        id: "nav-skills",
        label: "技能 Skills",
        hint: "/skills",
        group: "页面导航",
        keywords: "skills 技能 指令",
        icon: Sparkles,
        action: () => navigate("/skills"),
      },
      {
        id: "nav-kb",
        label: "知识库",
        hint: "/knowledge-bases",
        group: "页面导航",
        keywords: "knowledge base rag 知识库 文档 向量",
        icon: BookOpen,
        action: () => navigate("/knowledge-bases"),
      },
      {
        id: "nav-sandbox",
        label: "沙箱治理",
        hint: "/sandbox",
        group: "页面导航",
        keywords: "sandbox opensandbox 沙箱 治理 镜像 预热 审计",
        icon: ShieldCheck,
        action: () => navigate("/sandbox"),
      },
      {
        id: "nav-api-keys",
        label: "API Keys",
        hint: "/api-keys",
        group: "页面导航",
        keywords: "api keys token 密钥 程序调用",
        icon: KeyRound,
        action: () => navigate("/api-keys"),
      },
      ...(effectiveIsAdmin
        ? [
            {
              id: "nav-users",
              label: "用户管理",
              hint: "/users",
              group: "页面导航",
              keywords: "users 成员 账号 权限 用户管理",
              icon: Users,
              action: () => navigate("/users"),
            },
          ]
        : []),
    ];

    const sessionItems: CommandItem[] = recentSessions.map((s) => ({
      id: `sess-${s.session_uid}`,
      label: s.title || "未命名对话",
      hint: s.default_agent_name,
      group: "最近对话",
      keywords: `${s.title || ""} ${s.default_agent_name || ""} 对话 会话`,
      icon: MessageSquare,
      action: () => navigate(`/chat?session=${s.session_uid}`),
    }));

    const agentItems: CommandItem[] = recentAgents.map((a) => ({
      id: `agent-${a.agent_uid}`,
      label: a.name,
      hint: a.code,
      group: "Agent 配置",
      keywords: `${a.name} ${a.code} ${a.description || ""} agent 智能体`,
      icon: Bot,
      action: () => navigate(`/agents/${a.agent_uid}`),
    }));

    return [...base, ...sessionItems, ...agentItems];
  }, [effectiveIsAdmin, navigate, recentAgents, recentSessions, resolvedTheme, setPreference]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (it) =>
        it.label.toLowerCase().includes(q) ||
        (it.hint || "").toLowerCase().includes(q) ||
        it.keywords.toLowerCase().includes(q),
    );
  }, [items, query]);

  useEffect(() => {
    if (open) {
      setQuery("");
      setActiveIndex(0);
      window.setTimeout(() => {
        inputRef.current?.focus();
      }, 40);
      let alive = true;
      Promise.all([
        request<PaginatedResult<SessionItem>>("/api/v1/sessions?page=1&page_size=15")
          .then((r) => r.items)
          .catch(() => [] as SessionItem[]),
        request<PaginatedResult<AgentItem>>("/api/v1/agents?page=1&page_size=30")
          .then((r) => r.items.filter((a) => a.is_enabled))
          .catch(() => [] as AgentItem[]),
      ]).then(([sessList, agentList]) => {
        if (!alive) return;
        setRecentSessions(sessList);
        setRecentAgents(agentList);
      });
      return () => {
        alive = false;
      };
    }
    return undefined;
  }, [open]);

  useEffect(() => {
    scrollOnKeyRef.current = false;
    setActiveIndex(0);
    if (listRef.current) {
      listRef.current.scrollTop = 0;
    }
  }, [query]);

  useEffect(() => {
    if (!open || !scrollOnKeyRef.current) return;
    scrollOnKeyRef.current = false;
    const listEl = listRef.current;
    if (!listEl) return;
    if (activeIndex === 0) {
      listEl.scrollTop = 0;
      return;
    }
    const target = listEl.querySelector<HTMLElement>(`[data-cmd-index="${activeIndex}"]`);
    target?.scrollIntoView({ block: "nearest" });
  }, [activeIndex, filtered.length, open]);

  const executeItem = (item: CommandItem) => {
    onClose();
    void item.action();
  };

  const handleKeyDown = (e: ReactKeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      scrollOnKeyRef.current = true;
      setActiveIndex((prev) => (filtered.length ? (prev + 1) % filtered.length : 0));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      scrollOnKeyRef.current = true;
      setActiveIndex((prev) => (filtered.length ? (prev - 1 + filtered.length) % filtered.length : 0));
    } else if (e.key === "Enter" && filtered[activeIndex]) {
      e.preventDefault();
      executeItem(filtered[activeIndex]);
    }
  };

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      closable={false}
      width={520}
      styles={{ body: { padding: 0 } }}
      destroyOnHidden
    >
      <div className="yp-cmd-wrap" onKeyDown={handleKeyDown}>
        <div className="yp-cmd-input-row">
          <Search size={16} style={{ color: "var(--yp-color-text-muted)", flexShrink: 0 }} />
          <Input
            ref={inputRef}
            variant="borderless"
            placeholder="搜索命令、页面、最近对话或 Agent…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            style={{ padding: "6px 0", fontSize: 14 }}
          />
          <kbd className="yp-cmd-kbd">ESC</kbd>
        </div>

        <div ref={listRef} className="yp-cmd-list">
          {filtered.length === 0 ? (
            <div className="yp-cmd-empty">未找到匹配的命令或页面</div>
          ) : (
            filtered.map((item, idx) => {
              const Icon = item.icon;
              const prevGroup = idx > 0 ? filtered[idx - 1].group : null;
              const showGroup = item.group !== prevGroup;
              return (
                <div key={item.id}>
                  {showGroup ? <div className="yp-cmd-group-label">{item.group}</div> : null}
                  <button
                    type="button"
                    data-cmd-index={idx}
                    aria-selected={idx === activeIndex}
                    className={`yp-cmd-item${idx === activeIndex ? " active" : ""}`}
                    onMouseMove={() => {
                      if (activeIndex !== idx) {
                        scrollOnKeyRef.current = false;
                        setActiveIndex(idx);
                      }
                    }}
                    onClick={() => executeItem(item)}
                  >
                    <span className="yp-cmd-item-left">
                      <Icon size={15} />
                      <span>{item.label}</span>
                    </span>
                    {item.hint ? <span className="yp-cmd-item-hint yp-mono">{item.hint}</span> : null}
                  </button>
                </div>
              );
            })
          )}
        </div>
      </div>
    </Modal>
  );
}
