import { App as AntdApp, Input, Modal } from "antd";
import {
  Activity,
  BookOpen,
  Bot,
  Cpu,
  KeyRound,
  MessageSquare,
  Moon,
  Plus,
  Search,
  ShieldCheck,
  Sparkles,
  Sun,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ComponentRef, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { useNavigate } from "react-router-dom";

import { ApiError, request, type SessionItem } from "../api";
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
  onClose: () => void;
}

export function CommandPalette({ open, onClose }: CommandPaletteProps) {
  const navigate = useNavigate();
  const { message } = AntdApp.useApp();
  const { resolvedTheme, setPreference } = useTheme();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<ComponentRef<typeof Input> | null>(null);

  const items: CommandItem[] = useMemo(
    () => [
      {
        id: "action-new-chat",
        label: "新建对话",
        hint: "立即创建并进入新会话",
        group: "快捷操作",
        keywords: "new chat session 新建 对话 会话",
        icon: Plus,
        action: async () => {
          try {
            const sess = await request<SessionItem>("/api/v1/sessions", {
              method: "POST",
              body: JSON.stringify({ title: "新对话" }),
            });
            navigate(`/chat?session=${sess.session_uid}`);
          } catch (err) {
            message.error(err instanceof ApiError ? err.message : "创建对话失败");
          }
        },
      },
      {
        id: "action-toggle-theme",
        label: resolvedTheme === "dark" ? "切换到浅色主题" : "切换到深色主题",
        hint: resolvedTheme === "dark" ? "Studio Light" : "Obsidian Dark",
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
    ],
    [message, navigate, resolvedTheme, setPreference],
  );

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
    }
  }, [open]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query]);

  const executeItem = (item: CommandItem) => {
    onClose();
    void item.action();
  };

  const handleKeyDown = (e: ReactKeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex((prev) => (filtered.length ? (prev + 1) % filtered.length : 0));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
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
            placeholder="输入命令或页面名称…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            style={{ padding: "6px 0", fontSize: 14 }}
          />
          <kbd className="yp-cmd-kbd">ESC</kbd>
        </div>

        <div className="yp-cmd-list">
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
                    className={`yp-cmd-item${idx === activeIndex ? " active" : ""}`}
                    onMouseEnter={() => setActiveIndex(idx)}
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
