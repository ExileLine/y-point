import {
  Alert,
  App as AntdApp,
  Button,
  Checkbox,
  Drawer,
  Empty,
  Input,
  InputNumber,
  Modal,
  Popover,
  Progress,
  Select,
  Skeleton,
  Space,
  Spin,
  Tag,
  Tooltip,
} from "antd";
import {
  Activity,
  ArrowDown,
  ArrowUp,
  AtSign,
  BookOpen,
  Bot,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Clock,
  Copy,
  CornerDownRight,
  Cpu,
  Database,
  Download,
  ExternalLink,
  FileText,
  Filter,
  GitBranch,
  Globe,
  Image as ImageIcon,
  ListChecks,
  Maximize2,
  Minimize2,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  Paperclip,
  Pause,
  Pencil,
  Play,
  Plug,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Share2,
  ShieldAlert,
  ShieldCheck,
  Slash,
  Sparkles,
  Square,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  Upload,
  UsersRound,
  Volume2,
  VolumeX,
  Workflow,
  Wrench,
  X,
} from "lucide-react";
import {
  type ComponentRef,
  Fragment,
  isValidElement,
  lazy,
  type ReactNode,
  Suspense,
  type TouchEvent as ReactTouchEvent,
  type UIEvent,
  type WheelEvent as ReactWheelEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import ReactMarkdown from "react-markdown";
import { useNavigate, useSearchParams } from "react-router-dom";
import remarkGfm from "remark-gfm";

import {
  createInitialLiveRunState,
  reconnectRunEvents,
  reduceAgUiEvent,
  streamAgUiRun,
  type LiveRunState,
  type LiveSubagentView,
  type LiveToolCall,
} from "../ag-ui";
import {
  ApiError,
  appendRunContext,
  cancelRunContext,
  createClientId,
  downloadAuthenticatedUrl,
  downloadSessionArtifactsZip,
  fetchAgentTeams,
  fetchAttachmentOutline,
  fetchMentionableAgents,
  fetchPromptTemplates,
  fetchSessionExportMarkdown,
  fetchWebSearchStatus,
  forkSession,
  isEmbeddingModel,
  request,
  trackPromptTemplateUse,
  triggerAttachmentOcr,
  triggerScheduledTask,
  updateScheduledTask,
  uploadAttachment,
  type AgentItem,
  type AgentTeamItem,
  type ArtifactMeta,
  type AttachmentOutlineResult,
  type KbChunkItem,
  type KbCitationItem,
  type KbSummaryItem,
  type McpSummaryItem,
  type MentionableAgentItem,
  type MessageFeedback,
  type MessagePageResult,
  type MessagePartItem,
  type ModelConfigItem,
  type PaginatedResult,
  type PlanTaskItem,
  type PromptTemplateItem,
  type RunToolInvocationItem,
  type RunTreeDetail,
  type SessionDetail,
  type SessionItem,
  type SessionMessageItem,
  type SkillSummaryItem,
  type ToolSummaryItem,
  type TurnUsageMetrics,
  type UploadedAttachment,
  type WebSearchStatus,
} from "../api";
import { AskUserInterruptCard } from "../components/AskUserInterruptCard";
import { BrandLogo } from "../components/BrandLogo";
import {
  ComposerTriggerPopover,
  detectComposerTrigger,
  type ComposerTriggerState,
  type SlashMenuEntry,
} from "../components/ComposerTriggerPopover";
import { PromptTemplateManagerModal } from "../components/PromptTemplateManagerModal";
import { SessionShareModal } from "../components/SessionShareModal";
import { StatusBadge } from "../components/StatusBadge";
const ArtifactPreviewDrawer = lazy(() => import("../components/ArtifactPreviewDrawer"));
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { isSafeHref, sanitizeAssistantMarkdown } from "../utils/sanitize";

function formatDurationMs(ms: number | undefined): string {
  const val = Math.max(0, Math.round(ms || 0));
  if (val < 1000) {
    return `${val.toLocaleString()} ms`;
  }
  return `${(val / 1000).toFixed(2)} s`;
}

function getSessionTimeGroup(ts?: string | null): "今天" | "昨天" | "近 7 天" | "更早" {
  if (!ts) return "更早";
  const normalized = ts.includes("T") ? ts : ts.replace(" ", "T");
  const dt = new Date(normalized);
  if (Number.isNaN(dt.getTime())) return "更早";
  const now = new Date();
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const targetStart = new Date(dt.getFullYear(), dt.getMonth(), dt.getDate()).getTime();
  const diffDays = Math.floor((todayStart - targetStart) / 86_400_000);
  if (diffDays <= 0) return "今天";
  if (diffDays === 1) return "昨天";
  if (diffDays <= 7) return "近 7 天";
  return "更早";
}

function extractDateKey(ts?: string | null): string | null {
  if (!ts || ts.length < 10) return null;
  const key = ts.slice(0, 10);
  return /^\d{4}-\d{2}-\d{2}$/.test(key) ? key : null;
}

function formatTimeHM(ts?: string | null): string | null {
  if (!ts || ts.length < 16) return null;
  const hm = ts.slice(11, 16);
  return /^\d{2}:\d{2}$/.test(hm) ? hm : null;
}

function formatDateDividerLabel(dateKey: string): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  const todayKey = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  if (dateKey === todayKey) {
    return "今天";
  }
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  const yesterdayKey = `${yesterday.getFullYear()}-${pad(yesterday.getMonth() + 1)}-${pad(yesterday.getDate())}`;
  if (dateKey === yesterdayKey) {
    return "昨天";
  }
  const [yStr, mStr, dStr] = dateKey.split("-");
  const y = Number(yStr);
  const m = Number(mStr);
  const d = Number(dStr);
  if (y === now.getFullYear()) {
    return `${m}月${d}日`;
  }
  return `${y}年${m}月${d}日`;
}

function PlanChecklist({ title, tasks }: { title: string; tasks: PlanTaskItem[] }) {
  const [open, setOpen] = useState(true);
  if (!tasks.length) {
    return null;
  }
  const doneCount = tasks.filter((t) => t.state === "completed").length;
  const pct = Math.round((doneCount / tasks.length) * 100);
  return (
    <div className="yp-process-box">
      <div className="yp-process-header" onClick={() => setOpen((v) => !v)}>
        <Space size={6}>
          <ListChecks size={15} />
          <span>{title}</span>
          <span className="yp-mono" style={{ color: "var(--yp-color-text-muted)", fontSize: 12 }}>
            {doneCount}/{tasks.length}
          </span>
        </Space>
        <Space size={8}>
          <div style={{ width: 72 }}>
            <Progress percent={pct} size="small" showInfo={false} />
          </div>
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </Space>
      </div>
      {open ? (
        <div className="yp-plan-list">
          {tasks.map((task) => (
            <div key={task.task_uid} className="yp-plan-row">
              <span>{task.title}</span>
              <StatusBadge value={task.state} />
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function ReasoningPanel({
  text,
  defaultOpen = false,
  streaming = false,
}: {
  text: string;
  defaultOpen?: boolean;
  streaming?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const prevStreamingRef = useRef(streaming);
  const cleanText = useMemo(() => sanitizeAssistantMarkdown(text), [text]);

  useEffect(() => {
    if (!prevStreamingRef.current && streaming) {
      setOpen(true);
    }
    prevStreamingRef.current = streaming;
  }, [streaming]);

  if (!cleanText.trim()) {
    return null;
  }
  return (
    <div className="yp-process-box">
      <div className="yp-process-header" onClick={() => setOpen((v) => !v)}>
        <Space size={6}>
          <Brain size={15} />
          <span>{streaming ? "正在思考…" : "思考过程"}</span>
          {streaming ? <span className="yp-live-pulse-ring" aria-hidden="true" /> : null}
        </Space>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
      </div>
      {open ? <div className="yp-reasoning-body">{cleanText}</div> : null}
    </div>
  );
}

function LiveRunningIndicator({ live, hasRootPlan }: { live: LiveRunState; hasRootPlan: boolean }) {
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    const startAt = Date.now();
    setElapsedSec(0);
    const timer = window.setInterval(() => {
      setElapsedSec(Math.floor((Date.now() - startAt) / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [live.runUid]);

  const runningTool = [...live.toolCalls].reverse().find((tc) => tc.state === "running");
  const runningSub = live.subagents.find((s) => s.state === "running");

  const stepLabelMap: Record<string, string> = {
    preparing_context: "正在整理对话历史与上下文…",
    compacting_context: "正在压缩长对话历史上下文…",
    connecting_mcp: "正在连接外部 MCP 工具…",
    waiting_model: "已发送请求，等待模型首包响应…",
    switching_fallback_model: "主模型异常，正在切换备用模型重试…",
  };
  let phaseText = (live.currentStep && stepLabelMap[live.currentStep]) || "正在连接模型并准备上下文…";
  if (runningTool) {
    const info = formatToolDisplay(runningTool.toolCallName);
    phaseText = info.badge ? `正在调用 ${info.badge} / ${info.label}…` : `正在调用工具 ${info.label}…`;
  } else if (runningSub) {
    phaseText = `子 Agent「${runningSub.agentName}」协同处理中…`;
  } else if (live.isReasoningStreaming) {
    phaseText = "正在深度思考…";
  } else if (sanitizeAssistantMarkdown(live.contentText).trim()) {
    phaseText = "正在流式生成回复…";
  } else if (sanitizeAssistantMarkdown(live.reasoningText).trim()) {
    phaseText = "正在整理思路并生成回复…";
  } else if (hasRootPlan) {
    phaseText = "正在按步骤执行任务…";
  }

  return (
    <div className="yp-live-status" role="status" aria-live="polite">
      <span className="yp-live-dots" aria-hidden="true">
        <span className="yp-live-dot" />
        <span className="yp-live-dot" />
        <span className="yp-live-dot" />
      </span>
      <span>{phaseText}</span>
      {elapsedSec > 0 ? (
        <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
          {elapsedSec}s
        </span>
      ) : null}
    </div>
  );
}

function UserMessageFooter({
  text,
  createTime,
  canBranch = false,
  disabled = false,
  onEdit,
  onFork,
}: {
  text: string;
  createTime?: string | null;
  canBranch?: boolean;
  disabled?: boolean;
  onEdit?: () => void;
  onFork?: () => void;
}) {
  const { message } = AntdApp.useApp();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);
  const timeHM = formatTimeHM(createTime);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const handleCopy = async () => {
    const ok = await copyToClipboard(text);
    if (!ok) {
      message.warning("复制失败，请手动选中复制");
      return;
    }
    setCopied(true);
    message.success("已复制消息内容");
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className={`yp-msg-user-meta${copied ? " is-visible" : ""}`}>
      {timeHM ? (
        <Tooltip title={createTime || timeHM}>
          <span className="yp-msg-user-time yp-mono">{timeHM}</span>
        </Tooltip>
      ) : null}
      <Tooltip title={copied ? "已复制" : "复制消息"}>
        <button
          type="button"
          className={`yp-msg-action-btn${copied ? " active-copied" : ""}`}
          style={{ height: 22, minWidth: 22, padding: "0 4px" }}
          aria-label="复制消息"
          disabled={!text}
          onClick={handleCopy}
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
        </button>
      </Tooltip>
      {canBranch && onEdit ? (
        <Tooltip title="编辑并在新分支重发（不覆盖原对话）">
          <button
            type="button"
            className="yp-msg-action-btn"
            style={{ height: 22, minWidth: 22, padding: "0 4px" }}
            aria-label="编辑并重发"
            disabled={disabled}
            onClick={onEdit}
          >
            <Pencil size={12} />
          </button>
        </Tooltip>
      ) : null}
      {canBranch && onFork ? (
        <Tooltip title="从此处分叉新会话">
          <button
            type="button"
            className="yp-msg-action-btn"
            style={{ height: 22, minWidth: 22, padding: "0 4px" }}
            aria-label="从此处分叉新会话"
            disabled={disabled}
            onClick={onFork}
          >
            <GitBranch size={12} />
          </button>
        </Tooltip>
      ) : null}
    </div>
  );
}

function formatToolDisplay(toolName: string, toolSource?: string): { badge: string | null; badgeColor?: string; label: string } {
  const mcpMatch = /^mcp_([^_]+)__(.+)$/.exec(toolName);
  if (mcpMatch) {
    return { badge: `MCP · ${mcpMatch[1]}`, badgeColor: "blue", label: mcpMatch[2] };
  }
  if (toolSource === "mcp_server" || toolName.startsWith("mcp_")) {
    return { badge: "MCP", badgeColor: "blue", label: toolName };
  }
  if (toolSource === "custom_tool") {
    return { badge: "HTTP", badgeColor: "cyan", label: toolName };
  }
  if (toolSource === "skill" || toolName === "load_skill") {
    return { badge: "Skill", badgeColor: "purple", label: toolName };
  }
  if (toolSource === "knowledge_base" || toolName === "search_knowledge_base") {
    return { badge: "知识库", badgeColor: "green", label: toolName };
  }
  if (toolName === "ask_user") {
    return { badge: "提问确认", badgeColor: "geekblue", label: toolName };
  }
  if (toolName === "web_search") {
    return { badge: "联网搜索", badgeColor: "cyan", label: toolName };
  }
  if (toolName === "fetch_webpage") {
    return { badge: "网页抓取", badgeColor: "geekblue", label: toolName };
  }
  if (toolName === "create_scheduled_task") {
    return { badge: "定时任务", badgeColor: "purple", label: "创建定时任务" };
  }
  if (toolName === "list_scheduled_tasks") {
    return { badge: "定时任务", badgeColor: "purple", label: "查询定时任务" };
  }
  if (toolName === "update_scheduled_task") {
    return { badge: "定时任务", badgeColor: "purple", label: "更新定时任务" };
  }
  if (toolName === "delete_scheduled_task") {
    return { badge: "定时任务", badgeColor: "purple", label: "删除定时任务" };
  }
  if (toolName === "trigger_scheduled_task") {
    return { badge: "定时任务", badgeColor: "purple", label: "试跑定时任务" };
  }
  if (toolName === "create_agent_team") {
    return { badge: "智能体团队", badgeColor: "blue", label: "组建智能体团队" };
  }
  if (toolName === "list_agent_teams") {
    return { badge: "智能体团队", badgeColor: "blue", label: "查询智能体团队" };
  }
  if (toolName === "update_agent_team") {
    return { badge: "智能体团队", badgeColor: "blue", label: "更新智能体团队" };
  }
  if (toolName === "delete_agent_team") {
    return { badge: "智能体团队", badgeColor: "blue", label: "删除智能体团队" };
  }
  if (toolName === "activate_team_template") {
    return { badge: "智能体团队", badgeColor: "blue", label: "激活团队模板" };
  }
  return { badge: null, label: toolName };
}

function extractMessageCitations(parts?: MessagePartItem[] | null): KbCitationItem[] {
  if (!parts || parts.length === 0) {
    return [];
  }
  const result: KbCitationItem[] = [];
  for (const part of parts) {
    if (part.type === "kb_citations" && Array.isArray(part.items)) {
      for (const item of part.items) {
        if (item && typeof item.citation_index === "number" && item.doc_uid) {
          result.push(item);
        }
      }
    }
  }
  return result;
}

/** 仅在非代码块区域将匹配已有编号的 [N] 转为可拦截锚点 [[N]](#yp-cite-N)。 */
function injectCitationLinks(markdown: string, citations: KbCitationItem[]): string {
  if (!markdown || citations.length === 0) {
    return markdown;
  }
  const validIndices = new Set(citations.map((c) => c.citation_index));
  const segments = markdown.split(/(```[\s\S]*?```|`[^`\n]+`)/g);
  return segments
    .map((seg, idx) => {
      if (idx % 2 === 1) {
        return seg;
      }
      return seg.replace(/\[(\d+)\](?!\()/g, (full, numStr: string) => {
        const n = Number(numStr);
        return validIndices.has(n) ? `[[${n}]](#yp-cite-${n})` : full;
      });
    })
    .join("");
}

function MarkdownCodeBlock({ language, codeText }: { language: string; codeText: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    const ok = await copyToClipboard(codeText);
    if (ok) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    }
  };

  return (
    <div className="yp-code-block">
      <div className="yp-code-header">
        <span className="yp-mono">{language || "code"}</span>
        <button
          type="button"
          className={`yp-code-copy-btn${copied ? " copied" : ""}`}
          onClick={() => void handleCopy()}
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
          <span>{copied ? "已复制" : "复制"}</span>
        </button>
      </div>
      <pre>
        <code>{codeText}</code>
      </pre>
    </div>
  );
}

const WELCOME_STARTERS = [
  {
    title: "对话一键组建 AI 团队",
    desc: "一句话「招兵买马」自动创建岗位专家、SOP 与质检分工",
    prompt: "帮我组建一个「电商经营分析团队」，包含数据清洗分析官、竞品调研员、质检审核官和周报撰写官，采用并行+质检审核模式。",
    icon: UsersRound,
  },
  {
    title: "多 Agent 协同分析",
    desc: "拆解复杂目标并调度专家子 Agent 协同输出方案",
    prompt: "请帮我把「高并发服务架构升级」拆解为架构设计、风险排查与落地里程碑，按需调度专家协同给出完整方案。",
    icon: GitBranch,
  },
  {
    title: "知识库检索与溯源",
    desc: "混合召回已入库文档并附带原文段落引用",
    prompt: "请检索知识库中的核心技术文档，提炼关键架构设计要点并标注对应章节出处。",
    icon: BookOpen,
  },
  {
    title: "代码与接口评审",
    desc: "从并发安全、性能瓶颈与可维护性给出建议",
    prompt: "请帮我梳理一份高并发后端 API 的代码评审清单，重点覆盖幂等性、数据库索引与流式超时治理。",
    icon: Sparkles,
  },
];

function MarkdownWithCitations({
  content,
  citations,
  onOpenCitation,
  onInternalApiLinkClick,
  onInternalRouteClick,
}: {
  content: string;
  citations: KbCitationItem[];
  onOpenCitation: (cite: KbCitationItem) => void;
  onInternalApiLinkClick?: (href: string) => void;
  onInternalRouteClick?: (path: string) => void;
}) {
  const citeMap = useMemo(() => {
    const map = new Map<number, KbCitationItem>();
    for (const c of citations) {
      map.set(c.citation_index, c);
    }
    return map;
  }, [citations]);

  const processed = useMemo(
    () => injectCitationLinks(sanitizeAssistantMarkdown(content), citations),
    [content, citations],
  );

  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        pre: ({ children }) => {
          if (isValidElement<{ className?: string; children?: ReactNode }>(children)) {
            const cls = children.props.className || "";
            const match = /language-([^\s]+)/.exec(cls);
            const rawText = String(children.props.children ?? "").replace(/\n$/, "");
            return <MarkdownCodeBlock language={match?.[1] || ""} codeText={rawText} />;
          }
          return <pre>{children}</pre>;
        },
        a: ({ href, children, ...rest }) => {
          if (href && href.startsWith("#yp-cite-")) {
            const idx = Number(href.slice("#yp-cite-".length));
            const cite = citeMap.get(idx);
            if (cite) {
              const tipTitle = cite.section_title
                ? `《${cite.doc_title}》 · ${cite.section_title}`
                : `《${cite.doc_title}》 (${cite.filename})`;
              return (
                <Tooltip title={tipTitle}>
                  <button
                    type="button"
                    className="yp-cite-badge"
                    onClick={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      onOpenCitation(cite);
                    }}
                  >
                    {idx}
                  </button>
                </Tooltip>
              );
            }
          }
          if (href && onInternalApiLinkClick) {
            let internalPath: string | null = null;
            if (href.startsWith("/api/v1/")) {
              internalPath = href;
            } else if (typeof window !== "undefined" && href.startsWith(`${window.location.origin}/api/v1/`)) {
              internalPath = href.slice(window.location.origin.length);
            }
            if (
              internalPath &&
              /^\/api\/v1\/(artifacts|attachments|skills)\//i.test(internalPath)
            ) {
              const targetPath = internalPath;
              return (
                <a
                  href={targetPath}
                  onClick={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    onInternalApiLinkClick(targetPath);
                  }}
                  {...rest}
                >
                  {children}
                </a>
              );
            }
          }
          if (
            href &&
            onInternalRouteClick &&
            /^\/(automations|runs|sandbox|agents|chat|models|tools|skills|knowledge-bases|api-keys|users)(\/|\?|$)/i.test(
              href,
            )
          ) {
            const targetRoute = href;
            return (
              <a
                href={targetRoute}
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  onInternalRouteClick(targetRoute);
                }}
                {...rest}
              >
                {children}
              </a>
            );
          }
          if (!isSafeHref(href)) {
            return <span>{children}</span>;
          }
          return (
            <a href={href} target="_blank" rel="noopener noreferrer" {...rest}>
              {children}
            </a>
          );
        },
      }}
    >
      {processed}
    </ReactMarkdown>
  );
}

function TurnArtifactCards({
  artifacts,
  onOpen,
  label,
}: {
  artifacts: ArtifactMeta[];
  onOpen: (art: ArtifactMeta) => void;
  label?: string;
}) {
  if (!artifacts.length) {
    return null;
  }
  return (
    <div className="yp-turn-artifacts-box">
      {label ? (
        <div className="yp-turn-artifacts-head">
          <FileText size={12} />
          <span>{label}</span>
        </div>
      ) : null}
      <div className="yp-artifact-grid">
        {artifacts.map((art) => {
          const sizeKb =
            art.size_bytes >= 1024 * 1024
              ? `${(art.size_bytes / (1024 * 1024)).toFixed(1)} MB`
              : art.size_bytes >= 1024
                ? `${(art.size_bytes / 1024).toFixed(1)} KB`
                : `${art.size_bytes} B`;
          const ext = art.name.includes(".") ? art.name.split(".").pop()?.toUpperCase() : art.kind.toUpperCase();
          return (
            <button
              key={art.artifact_uid}
              type="button"
              className="yp-artifact-card"
              onClick={() => onOpen(art)}
            >
              <span className="yp-artifact-icon" aria-hidden="true">
                <FileText size={16} />
              </span>
              <span className="yp-artifact-info">
                <span className="yp-artifact-name" title={art.name}>
                  {art.name}
                </span>
                <span className="yp-artifact-meta yp-mono">
                  {ext || "FILE"} · {sizeKb} · 点击预览
                </span>
              </span>
              <ChevronRight size={15} style={{ color: "var(--yp-color-text-muted)", flexShrink: 0 }} />
            </button>
          );
        })}
      </div>
    </div>
  );
}

interface SessionComposerSnapshot {
  draft: string;
  uploadedAttachments: UploadedAttachment[];
  selectedSkillUids: string[];
  selectedMcpUids: string[];
  selectedKbUids: string[];
  selectedToolUids: string[];
  selectedSubagentUids: string[];
  selectedModelUid: string;
  composerExpanded: boolean;
}

const NEW_DRAFT_STASH_KEY = "__new_draft__";

function CitationsFooter({
  citations,
  onOpenCitation,
}: {
  citations: KbCitationItem[];
  onOpenCitation: (cite: KbCitationItem) => void;
}) {
  if (!citations.length) {
    return null;
  }
  return (
    <div className="yp-citations-box">
      <div className="yp-citations-title">
        <BookOpen size={13} />
        <span>参考文档 ({citations.length})</span>
      </div>
      {citations.map((cite) => (
        <button
          key={`${cite.doc_uid}_${cite.chunk_index}_${cite.citation_index}`}
          type="button"
          className="yp-citation-row"
          onClick={() => onOpenCitation(cite)}
        >
          <span className="yp-cite-badge" style={{ margin: "2px 0 0 0", flexShrink: 0 }}>
            {cite.citation_index}
          </span>
          <div className="yp-citation-row-main">
            <div className="yp-citation-row-title">
              《{cite.doc_title}》
              {cite.section_title ? ` · ${cite.section_title}` : ""}
            </div>
            <div className="yp-citation-row-meta yp-mono">
              kb: {cite.kb_code} / {cite.filename} · #{cite.chunk_index}
            </div>
          </div>
          <ChevronRight size={14} style={{ color: "var(--yp-color-text-muted)", flexShrink: 0, marginTop: 3 }} />
        </button>
      ))}
    </div>
  );
}

interface ParsedAutomationCardItem {
  key: string;
  action: "created" | "updated" | "deleted" | "triggered";
  taskUid: string;
  name: string;
  agentName?: string;
  scheduleText?: string;
  nextRunAt?: string | null;
  isEnabled?: boolean;
  webhookType?: string;
  sessionUid?: string;
  manageUrl: string;
}

const AUTOMATION_CARD_TOOL_NAMES = new Set([
  "create_scheduled_task",
  "update_scheduled_task",
  "delete_scheduled_task",
  "trigger_scheduled_task",
]);

function parseAutomationCardPayload(key: string, rawText: string | null | undefined): ParsedAutomationCardItem | null {
  if (!rawText) return null;
  const trimmed = rawText.trim();
  if (!trimmed.startsWith("{")) return null;
  try {
    const obj = JSON.parse(trimmed) as Record<string, unknown>;
    if (obj.ok !== true) return null;
    const action = String(obj.action || "");
    if (action !== "created" && action !== "updated" && action !== "deleted" && action !== "triggered") {
      return null;
    }
    const task = (obj.task && typeof obj.task === "object" ? obj.task : null) as Record<string, unknown> | null;
    if (!task || !task.task_uid) return null;
    return {
      key,
      action,
      taskUid: String(task.task_uid),
      name: String(task.name || task.task_uid),
      agentName: task.agent_name ? String(task.agent_name) : undefined,
      scheduleText: task.schedule_text ? String(task.schedule_text) : undefined,
      nextRunAt: task.next_run_at ? String(task.next_run_at) : null,
      isEnabled: typeof task.is_enabled === "boolean" ? task.is_enabled : undefined,
      webhookType: task.webhook_type ? String(task.webhook_type) : undefined,
      sessionUid: task.session_uid ? String(task.session_uid) : undefined,
      manageUrl: String(obj.manage_url || "/automations"),
    };
  } catch {
    return null;
  }
}

function extractAutomationCards(
  liveCalls?: LiveToolCall[],
  persistedInvocations?: RunToolInvocationItem[],
): ParsedAutomationCardItem[] {
  const result: ParsedAutomationCardItem[] = [];
  const seen = new Set<string>();
  const pushCard = (card: ParsedAutomationCardItem | null) => {
    if (!card) return;
    const dedupKey = `${card.action}:${card.taskUid}:${card.sessionUid || ""}`;
    if (seen.has(dedupKey)) return;
    seen.add(dedupKey);
    result.push(card);
  };
  if (liveCalls?.length) {
    for (const tc of liveCalls) {
      if (AUTOMATION_CARD_TOOL_NAMES.has(tc.toolCallName) && tc.resultText) {
        pushCard(parseAutomationCardPayload(tc.toolCallId, tc.resultText));
      }
    }
  }
  if (persistedInvocations?.length) {
    for (const inv of persistedInvocations) {
      if (AUTOMATION_CARD_TOOL_NAMES.has(inv.tool_name) && inv.result_preview) {
        pushCard(parseAutomationCardPayload(inv.invocation_uid, inv.result_preview));
      }
    }
  }
  return result;
}

const AUTOMATION_ACTION_META: Record<ParsedAutomationCardItem["action"], { label: string; color: string }> = {
  created: { label: "已创建定时任务", color: "purple" },
  updated: { label: "已更新定时任务", color: "blue" },
  deleted: { label: "已删除定时任务", color: "default" },
  triggered: { label: "已触发立即试跑", color: "cyan" },
};

function AutomationActionCards({
  cards,
  onNavigate,
}: {
  cards: ParsedAutomationCardItem[];
  onNavigate: (path: string) => void;
}) {
  const { message } = AntdApp.useApp();
  const [enabledOverrides, setEnabledOverrides] = useState<Record<string, boolean>>({});
  const [busyMap, setBusyMap] = useState<Record<string, boolean>>({});

  if (!cards.length) {
    return null;
  }

  const handleToggle = async (card: ParsedAutomationCardItem, currentEnabled: boolean) => {
    const busyKey = `toggle:${card.taskUid}`;
    setBusyMap((prev) => ({ ...prev, [busyKey]: true }));
    try {
      const next = !currentEnabled;
      await updateScheduledTask(card.taskUid, { is_enabled: next });
      setEnabledOverrides((prev) => ({ ...prev, [card.taskUid]: next }));
      message.success(next ? `已恢复「${card.name}」调度` : `已暂停「${card.name}」调度`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "更新定时任务状态失败");
    } finally {
      setBusyMap((prev) => ({ ...prev, [busyKey]: false }));
    }
  };

  const handleTrigger = async (card: ParsedAutomationCardItem) => {
    const busyKey = `trigger:${card.taskUid}`;
    setBusyMap((prev) => ({ ...prev, [busyKey]: true }));
    try {
      const res = await triggerScheduledTask(card.taskUid, false);
      message.success(`已触发「${card.name}」试跑（Run ${res.run_uid.slice(0, 12)}）`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "触发定时任务失败");
    } finally {
      setBusyMap((prev) => ({ ...prev, [busyKey]: false }));
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 10 }}>
      {cards.map((card) => {
        const meta = AUTOMATION_ACTION_META[card.action];
        const effectiveEnabled =
          card.taskUid in enabledOverrides ? enabledOverrides[card.taskUid] : card.isEnabled ?? true;
        return (
          <div
            key={card.key}
            style={{
              border: "1px solid var(--yp-color-border)",
              borderRadius: "var(--yp-radius-lg)",
              background: "var(--yp-color-surface-subtle)",
              padding: "10px 12px",
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
            }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 200, flex: 1 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                <Clock size={14} style={{ color: "var(--yp-color-brand)", flexShrink: 0 }} />
                <Tag color={meta.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                  {meta.label}
                </Tag>
                <span style={{ fontWeight: 600, fontSize: 13, color: "var(--yp-color-text)" }}>{card.name}</span>
                {card.scheduleText ? (
                  <Tag className="yp-mono" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                    {card.scheduleText}
                  </Tag>
                ) : null}
              </div>
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  gap: 10,
                  fontSize: 11.5,
                  color: "var(--yp-color-text-muted)",
                }}
              >
                {card.agentName ? <span>Agent：{card.agentName}</span> : null}
                {card.action === "created" || card.action === "updated" ? (
                  <span className="yp-mono">
                    {effectiveEnabled ? `下次执行：${card.nextRunAt || "已加入调度"}` : "调度状态：已暂停"}
                  </span>
                ) : null}
                {card.webhookType && card.webhookType !== "none" ? <span>推送：{card.webhookType}</span> : null}
              </div>
            </div>
            <Space size={6} wrap>
              {card.action === "created" || card.action === "updated" ? (
                <>
                  <Button
                    size="small"
                    type="primary"
                    icon={<Play size={12} />}
                    loading={Boolean(busyMap[`trigger:${card.taskUid}`])}
                    onClick={() => void handleTrigger(card)}
                  >
                    立即试跑
                  </Button>
                  <Button
                    size="small"
                    icon={effectiveEnabled ? <Pause size={12} /> : <Play size={12} />}
                    loading={Boolean(busyMap[`toggle:${card.taskUid}`])}
                    onClick={() => void handleToggle(card, effectiveEnabled)}
                  >
                    {effectiveEnabled ? "暂停" : "恢复"}
                  </Button>
                </>
              ) : null}
              {card.action === "triggered" && card.sessionUid ? (
                <Button
                  size="small"
                  type="primary"
                  icon={<ExternalLink size={12} />}
                  onClick={() => onNavigate(`/chat?session=${card.sessionUid}`)}
                >
                  查看执行对话
                </Button>
              ) : null}
              <Button size="small" icon={<ExternalLink size={12} />} onClick={() => onNavigate(card.manageUrl)}>
                管理任务
              </Button>
            </Space>
          </div>
        );
      })}
    </div>
  );
}

interface ParsedTeamCardItem {
  key: string;
  action: "created" | "updated" | "activated" | "deleted";
  teamUid: string;
  name: string;
  collaborationMode: string;
  boundToCurrentSession?: boolean;
  members: Array<{ name: string; roleTitle: string; roleKind: string }>;
  recruitedCount: number;
  manageUrl: string;
}

const TEAM_CARD_TOOL_NAMES = new Set([
  "create_agent_team",
  "update_agent_team",
  "activate_team_template",
  "delete_agent_team",
]);

const TEAM_MODE_LABELS: Record<string, { label: string; color: string }> = {
  coordinator: { label: "自由协调", color: "blue" },
  pipeline: { label: "顺序接力 SOP", color: "purple" },
  parallel_review: { label: "并行 + 质检审核", color: "gold" },
};

const TEAM_ACTION_META: Record<ParsedTeamCardItem["action"], { label: string; color: string }> = {
  created: { label: "已组建智能体团队", color: "blue" },
  updated: { label: "已更新团队配置", color: "cyan" },
  activated: { label: "已激活团队模板", color: "geekblue" },
  deleted: { label: "已删除智能体团队", color: "default" },
};

function parseTeamCardPayload(key: string, rawText: string | null | undefined): ParsedTeamCardItem | null {
  if (!rawText) return null;
  const trimmed = rawText.trim();
  if (!trimmed.startsWith("{")) return null;
  try {
    const obj = JSON.parse(trimmed) as Record<string, unknown>;
    if (obj.ok !== true) return null;
    const action = String(obj.action || "");
    if (action !== "created" && action !== "updated" && action !== "activated" && action !== "deleted") {
      return null;
    }
    const team = (obj.team && typeof obj.team === "object" ? obj.team : null) as Record<string, unknown> | null;
    if (!team || !team.team_uid) return null;
    const rawMembers = Array.isArray(team.members) ? team.members : [];
    const members = rawMembers
      .filter((m): m is Record<string, unknown> => Boolean(m && typeof m === "object"))
      .map((m) => ({
        name: String(m.name || m.role_title || ""),
        roleTitle: String(m.role_title || m.name || ""),
        roleKind: String(m.role_kind || "specialist"),
      }));
    const recruited =
      typeof obj.recruited_count === "number"
        ? obj.recruited_count
        : Array.isArray(obj.recruited_agents)
          ? obj.recruited_agents.length
          : 0;
    return {
      key,
      action,
      teamUid: String(team.team_uid),
      name: String(team.name || team.team_uid),
      collaborationMode: String(team.collaboration_mode || "coordinator"),
      boundToCurrentSession: Boolean(obj.bound_to_current_session),
      members,
      recruitedCount: recruited,
      manageUrl: String(obj.manage_url || "/teams"),
    };
  } catch {
    return null;
  }
}

function extractTeamCards(
  liveCalls?: LiveToolCall[],
  persistedInvocations?: RunToolInvocationItem[],
): ParsedTeamCardItem[] {
  const result: ParsedTeamCardItem[] = [];
  const seen = new Set<string>();
  const pushCard = (card: ParsedTeamCardItem | null) => {
    if (!card) return;
    const dedupKey = `${card.action}:${card.teamUid}`;
    if (seen.has(dedupKey)) return;
    seen.add(dedupKey);
    result.push(card);
  };
  if (liveCalls?.length) {
    for (const tc of liveCalls) {
      if (TEAM_CARD_TOOL_NAMES.has(tc.toolCallName) && tc.resultText) {
        pushCard(parseTeamCardPayload(tc.toolCallId, tc.resultText));
      }
    }
  }
  if (persistedInvocations?.length) {
    for (const inv of persistedInvocations) {
      if (TEAM_CARD_TOOL_NAMES.has(inv.tool_name) && inv.result_preview) {
        pushCard(parseTeamCardPayload(inv.invocation_uid, inv.result_preview));
      }
    }
  }
  return result;
}

function TeamActionCards({
  cards,
  activeTeamUid,
  onActivateTeam,
  onNavigate,
}: {
  cards: ParsedTeamCardItem[];
  activeTeamUid: string | null;
  onActivateTeam: (teamUid: string) => void;
  onNavigate: (path: string) => void;
}) {
  if (!cards.length) {
    return null;
  }
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 10 }}>
      {cards.map((card) => {
        const meta = TEAM_ACTION_META[card.action];
        const modeMeta = TEAM_MODE_LABELS[card.collaborationMode] || TEAM_MODE_LABELS.coordinator;
        const isCurrentlyActive = activeTeamUid === card.teamUid;
        return (
          <div
            key={card.key}
            style={{
              border: "1px solid var(--yp-color-border)",
              borderRadius: "var(--yp-radius-lg)",
              background: "var(--yp-color-surface-subtle)",
              padding: "10px 12px",
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
            }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 6, minWidth: 220, flex: 1 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                <UsersRound size={14} style={{ color: "var(--yp-color-brand)", flexShrink: 0 }} />
                <Tag color={meta.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                  {meta.label}
                </Tag>
                <span style={{ fontWeight: 600, fontSize: 13, color: "var(--yp-color-text)" }}>{card.name}</span>
                {card.action !== "deleted" ? (
                  <Tag color={modeMeta.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                    {modeMeta.label}
                  </Tag>
                ) : null}
                {card.recruitedCount > 0 ? (
                  <Tag color="purple" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                    新招募 {card.recruitedCount} 位专家
                  </Tag>
                ) : null}
              </div>
              {card.members.length > 0 ? (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
                  {card.members.slice(0, 6).map((m, i) => (
                    <Tag
                      key={`${m.roleTitle}-${i}`}
                      color={m.roleKind === "reviewer" ? "gold" : "default"}
                      style={{ marginInlineEnd: 0, fontSize: 11, display: "inline-flex", alignItems: "center", gap: 3 }}
                    >
                      {m.roleKind === "reviewer" ? <ShieldCheck size={11} /> : <Bot size={11} />}
                      <span>{m.roleTitle}</span>
                    </Tag>
                  ))}
                </div>
              ) : null}
            </div>
            <Space size={6} wrap>
              {card.action !== "deleted" ? (
                <Button
                  size="small"
                  type={isCurrentlyActive ? "default" : "primary"}
                  icon={<UsersRound size={12} />}
                  onClick={() => onActivateTeam(card.teamUid)}
                >
                  {isCurrentlyActive ? "已激活当前团队" : "立即使用该团队"}
                </Button>
              ) : null}
              <Button size="small" icon={<ExternalLink size={12} />} onClick={() => onNavigate(card.manageUrl)}>
                团队控制台
              </Button>
            </Space>
          </div>
        );
      })}
    </div>
  );
}

function ToolCallChips({ calls }: { calls: LiveToolCall[] }) {
  if (!calls.length) {
    return null;
  }
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      {calls.map((tc) => {
        const info = formatToolDisplay(tc.toolCallName);
        return (
          <div key={tc.toolCallId} className="yp-tool-chip">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <Space size={6} wrap>
                <Wrench size={13} />
                {info.badge ? (
                  <Tag color={info.badgeColor} style={{ marginInlineEnd: 0 }}>
                    {info.badge}
                  </Tag>
                ) : null}
                <span className="yp-mono">{info.label}</span>
              </Space>
              <StatusBadge value={tc.state} />
            </div>
            {tc.argsText ? (
              <div className="yp-mono" style={{ marginTop: 4, color: "var(--yp-color-text-muted)", wordBreak: "break-all" }}>
                入参：{tc.argsText.slice(0, 180)}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

function PersistedToolInvocationsPanel({ items }: { items: RunToolInvocationItem[] }) {
  const mcpCount = items.filter((i) => i.tool_source === "mcp_server" || i.tool_name.startsWith("mcp_")).length;
  const customCount = items.filter((i) => i.tool_source === "custom_tool").length;
  const [open, setOpen] = useState(false);

  if (!items.length) {
    return null;
  }

  return (
    <div className="yp-process-box">
      <div className="yp-process-header" onClick={() => setOpen((v) => !v)}>
        <Space size={6} wrap>
          <Wrench size={14} />
          <span>工具调用 ({items.length})</span>
          {mcpCount > 0 ? (
            <Tag color="blue" style={{ marginInlineEnd: 0 }}>
              MCP × {mcpCount}
            </Tag>
          ) : null}
          {customCount > 0 ? (
            <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
              HTTP × {customCount}
            </Tag>
          ) : null}
        </Space>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
      </div>
      {open ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 8 }}>
          {items.map((inv) => {
            const info = formatToolDisplay(inv.tool_name, inv.tool_source);
            const argsPreview =
              inv.arguments_json && Object.keys(inv.arguments_json).length > 0
                ? JSON.stringify(inv.arguments_json).slice(0, 220)
                : "";
            return (
              <div key={inv.invocation_uid} className="yp-tool-chip">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <Space size={6} wrap>
                    {info.badge ? (
                      <Tag color={info.badgeColor} style={{ marginInlineEnd: 0 }}>
                        {info.badge}
                      </Tag>
                    ) : null}
                    <span className="yp-mono" style={{ fontWeight: 500 }}>
                      {info.label}
                    </span>
                  </Space>
                  <Space size={6}>
                    {typeof inv.duration_ms === "number" ? (
                      <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                        {formatDurationMs(inv.duration_ms)}
                      </span>
                    ) : null}
                    <StatusBadge value={inv.state} />
                  </Space>
                </div>
                {argsPreview ? (
                  <div className="yp-mono" style={{ marginTop: 4, fontSize: 11, color: "var(--yp-color-text-muted)", wordBreak: "break-all" }}>
                    入参：{argsPreview}
                  </div>
                ) : null}
                {inv.error_message ? (
                  <div style={{ marginTop: 4, fontSize: 11, color: "#dc2626" }}>错误：{inv.error_message}</div>
                ) : inv.result_preview ? (
                  <div className="yp-inspector-tool-preview" style={{ marginTop: 4 }}>
                    结果：{inv.result_preview.slice(0, 240)}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

function TurnProcessSummary({
  plan,
  reasoningText,
  toolInvocations,
}: {
  plan?: { agent_name: string; tasks: PlanTaskItem[] };
  reasoningText?: string | null;
  toolInvocations?: RunToolInvocationItem[];
}) {
  const [open, setOpen] = useState(false);
  const hasPlan = Boolean(plan && plan.tasks.length > 0);
  const hasReasoning = Boolean(reasoningText && reasoningText.trim());
  const toolCount = toolInvocations?.length || 0;
  if (!hasPlan && !hasReasoning && toolCount === 0) {
    return null;
  }
  const doneCount = hasPlan ? plan!.tasks.filter((t) => t.state === "completed").length : 0;
  const totalTasks = hasPlan ? plan!.tasks.length : 0;

  return (
    <div className="yp-turn-trace-box">
      <button type="button" className="yp-turn-trace-header" onClick={() => setOpen((v) => !v)}>
        <Space size={8} wrap>
          <Sparkles size={14} style={{ color: "var(--yp-color-brand)" }} />
          <span>思考与执行过程</span>
          {hasReasoning ? <span className="yp-turn-trace-tag">思考</span> : null}
          {hasPlan ? (
            <span className="yp-turn-trace-tag">
              步骤 {doneCount}/{totalTasks}
            </span>
          ) : null}
          {toolCount > 0 ? <span className="yp-turn-trace-tag">工具 × {toolCount}</span> : null}
        </Space>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
      </button>
      {open ? (
        <div className="yp-turn-trace-body">
          {hasPlan ? <PlanChecklist title={`${plan!.agent_name} · 任务拆解与进度`} tasks={plan!.tasks} /> : null}
          {hasReasoning ? <ReasoningPanel text={reasoningText!} defaultOpen /> : null}
          {toolCount > 0 ? <PersistedToolInvocationsPanel items={toolInvocations!} /> : null}
        </div>
      ) : null}
    </div>
  );
}

function SubagentSection({
  sub,
  plans,
}: {
  sub: LiveSubagentView;
  plans: LiveRunState["plans"];
}) {
  const [expanded, setExpanded] = useState(true);
  const subPlan = plans[sub.subagentRunId];
  return (
    <div className="yp-subagent-card">
      <div className="yp-process-header" onClick={() => setExpanded((v) => !v)}>
        <Space size={6}>
          <GitBranch size={15} />
          <span>子 Agent · {sub.agentName}</span>
          <Tag>深度 {sub.depth}</Tag>
        </Space>
        <Space size={6}>
          <StatusBadge value={sub.state} />
          {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </Space>
      </div>
      {expanded ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {sub.task ? (
            <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>委派目标：{sub.task}</div>
          ) : null}
          {subPlan ? <PlanChecklist title={`${sub.agentName} 任务拆解`} tasks={subPlan.tasks} /> : null}
          <ReasoningPanel text={sub.reasoningText} />
          <ToolCallChips calls={sub.toolCalls} />
          {sub.contentText ? (
            <div className="yp-markdown" style={{ fontSize: 13 }}>
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{sanitizeAssistantMarkdown(sub.contentText)}</ReactMarkdown>
            </div>
          ) : null}
          {sub.error ? <Alert type="error" showIcon message={sub.error} /> : null}
        </div>
      ) : null}
    </div>
  );
}

function TurnMetricsPanel({
  usage,
  createTime,
}: {
  usage?: TurnUsageMetrics | null;
  createTime?: string | null;
}) {
  const [open, setOpen] = useState(false);
  const timeHM = formatTimeHM(createTime);
  const hasUsage = Boolean(usage && (usage.total_tokens || usage.duration_ms || usage.context_breakdown));
  if (!hasUsage && !timeHM) {
    return null;
  }
  const bd = usage?.context_breakdown;
  const totalBytes = Math.max(1, bd?.total_request_bytes || 0);
  const rows = bd
    ? [
        { label: "系统提示", part: bd.system_prompt },
        {
          label: bd.tool_schemas.count ? `工具 Schema (${bd.tool_schemas.count})` : "工具 Schema",
          part: bd.tool_schemas,
        },
        { label: "历史及工具结果", part: bd.history_and_tools },
        { label: "当前输入", part: bd.current_input },
        { label: "参考附件", part: bd.attachments },
        { label: "图片预留", part: bd.images },
      ]
    : [];

  const summaryItems: Array<{ key: string; node: ReactNode }> = [];
  if (timeHM) {
    summaryItems.push({
      key: "time",
      node: (
        <Tooltip title={createTime || timeHM}>
          <span>{timeHM}</span>
        </Tooltip>
      ),
    });
  }
  if (usage?.model_display_name || usage?.model_code) {
    const modelLabel = usage.model_display_name || usage.model_code;
    const fromLabel = usage.fallback_from_display_name || usage.fallback_from_model_code;
    summaryItems.push({
      key: "model",
      node: usage.fallback_used ? (
        <Tooltip
          title={`主模型「${fromLabel || "原模型"}」异常（${usage.fallback_reason || "服务不可用"}），已自动降级为「${modelLabel}」`}
        >
          <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
            <span>{modelLabel}</span>
            <Tag color="warning" style={{ marginInlineEnd: 0, fontSize: 10, lineHeight: "16px", padding: "0 5px" }}>
              已降级
            </Tag>
          </span>
        </Tooltip>
      ) : (
        <span>{modelLabel}</span>
      ),
    });
  }
  if (typeof usage?.duration_ms === "number") {
    summaryItems.push({
      key: "duration",
      node: (
        <Tooltip title={`总耗时 ${usage.duration_ms.toLocaleString()} ms`}>
          <span>耗时 {formatDurationMs(usage.duration_ms)}</span>
        </Tooltip>
      ),
    });
  }
  if (typeof usage?.ttft_ms === "number") {
    summaryItems.push({
      key: "ttft",
      node: <span>首字 {formatDurationMs(usage.ttft_ms)}</span>,
    });
  }
  if (typeof usage?.total_tokens === "number") {
    summaryItems.push({
      key: "tokens",
      node: (
        <span>
          {usage.is_estimated ? "约 " : ""}
          {usage.total_tokens.toLocaleString()} Token
        </span>
      ),
    });
  }

  return (
    <div className="yp-msg-metrics-wrap">
      <div className="yp-msg-metrics-bar yp-mono">
        {summaryItems.map((item, idx) => (
          <Fragment key={item.key}>
            {idx > 0 ? <span>·</span> : null}
            {item.node}
          </Fragment>
        ))}
        {bd ? (
          <button type="button" className="yp-msg-metrics-toggle" onClick={() => setOpen((v) => !v)}>
            <span>请求构成</span>
            {open ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
          </button>
        ) : null}
      </div>

      {open && bd && usage ? (
        <div className="yp-breakdown-card">
          <div className="yp-breakdown-head yp-mono">
            完整请求 {bd.total_request_bytes.toLocaleString()} 字节 · 输入上限{" "}
            {bd.input_limit_tokens ? `${bd.input_limit_tokens.toLocaleString()} Token` : "由模型决定"} · 输出预留{" "}
            {bd.output_reserved_tokens ? `${bd.output_reserved_tokens.toLocaleString()} Token` : "模型默认"}
          </div>
          {rows.map((item) => {
            const pct = bd.total_request_bytes > 0 ? Math.min(100, Math.round((item.part.bytes / totalBytes) * 100)) : 0;
            return (
              <div key={item.label} className="yp-breakdown-row">
                <span className="yp-breakdown-label">{item.label}</span>
                <div className="yp-breakdown-bar-track">
                  <div className="yp-breakdown-bar-fill" style={{ width: `${item.part.bytes > 0 ? Math.max(2, pct) : 0}%` }} />
                </div>
                <span className="yp-breakdown-val yp-mono">
                  约 {item.part.tokens.toLocaleString()} Token · {item.part.bytes.toLocaleString()} 字节
                </span>
              </div>
            );
          })}
          <div className="yp-breakdown-foot yp-mono">
            <span>
              {usage.is_estimated ? "估算用量" : "模型实报"}：输入 {(usage.input_tokens || 0).toLocaleString()} · 输出{" "}
              {(usage.output_tokens || 0).toLocaleString()} · 合计 {(usage.total_tokens || 0).toLocaleString()} Token
            </span>
            <span>
              LLM 调用 {usage.llm_requests || 1} 次 · 工具 {usage.tool_calls || 0} 次
              {usage.subagent_count ? ` · 子 Agent ${usage.subagent_count} 个` : ""}
            </span>
          </div>
        </div>
      ) : null}
    </div>
  );
}

const DISLIKE_QUICK_TAGS = ["事实不准确", "未按指令执行", "逻辑不清晰", "内容不完整", "响应过慢"] as const;

async function copyToClipboard(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // 回退到 execCommand
  }
  try {
    const el = document.createElement("textarea");
    el.value = text;
    el.style.position = "fixed";
    el.style.opacity = "0";
    document.body.appendChild(el);
    el.focus();
    el.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}

function stripMarkdownForSpeech(markdown: string): string {
  return markdown
    .replace(/```[\s\S]*?```/g, " 代码片段已略过 ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/^\s*[-*+]\s+/gm, "")
    .replace(/^\s*\d+\.\s+/gm, "")
    .replace(/[*_~>|]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function downloadMarkdownFile(filename: string, content: string): void {
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function findPromptForAssistantMessage(
  messages: SessionMessageItem[],
  index: number,
  msg: SessionMessageItem,
): string | null {
  if (msg.run_uid) {
    const matched = messages
      .filter((m) => {
        if (m.role !== "user" || m.run_uid !== msg.run_uid || !m.content_text?.trim()) {
          return false;
        }
        const supp = (m.parts_json || []).find((p) => p.type === "context_supplement");
        return !supp || supp.status !== "cancelled";
      })
      .map((m) => (m.content_text || "").trim())
      .filter(Boolean);
    if (matched.length > 0) {
      return matched.join("\n\n");
    }
  }
  for (let i = index - 1; i >= 0; i -= 1) {
    const prev = messages[i];
    if (prev.role === "user" && prev.content_text?.trim()) {
      return prev.content_text;
    }
  }
  return null;
}

function MessageActionBar({
  msg,
  sessionUid,
  sessionTitle,
  canRegenerate,
  isStreaming,
  speakingMessageUid,
  onRegenerate,
  onFeedbackSaved,
  onToggleSpeak,
  onQuote,
  onInspectRun,
  onFork,
}: {
  msg: SessionMessageItem;
  sessionUid: string | null;
  sessionTitle: string | null;
  canRegenerate: boolean;
  isStreaming: boolean;
  speakingMessageUid: string | null;
  onRegenerate: () => void;
  onFeedbackSaved: (messageUid: string, feedback: MessageFeedback | null) => void;
  onToggleSpeak: (msg: SessionMessageItem) => void;
  onQuote: (msg: SessionMessageItem) => void;
  onInspectRun: (runUid: string) => void;
  onFork: (messageUid: string) => void;
}) {
  const { message } = AntdApp.useApp();
  const [copied, setCopied] = useState(false);
  const [submittingFeedback, setSubmittingFeedback] = useState(false);
  const [dislikeOpen, setDislikeOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [selectedTags, setSelectedTags] = useState<string[]>(msg.feedback?.tags || []);
  const [reasonText, setReasonText] = useState<string>(msg.feedback?.reason || "");
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    setSelectedTags(msg.feedback?.tags || []);
    setReasonText(msg.feedback?.reason || "");
  }, [msg.feedback]);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const currentRating = msg.feedback?.rating || null;
  const isSpeaking = speakingMessageUid === msg.message_uid;

  const submitFeedback = async (rating: "like" | "dislike" | "none", tags: string[] = [], reason?: string) => {
    if (!sessionUid || submittingFeedback) return;
    setSubmittingFeedback(true);
    try {
      const res = await request<{ message_uid: string; feedback: MessageFeedback | null }>(
        `/api/v1/sessions/${sessionUid}/messages/${msg.message_uid}/feedback`,
        {
          method: "PUT",
          body: JSON.stringify({
            rating,
            tags,
            reason: reason?.trim() || null,
          }),
        },
      );
      onFeedbackSaved(msg.message_uid, res.feedback);
      if (rating === "like") {
        message.success("已记录点赞反馈");
      } else if (rating === "none") {
        message.info("已取消反馈");
      } else if (tags.length > 0 || reason?.trim()) {
        message.success("感谢反馈，详情已保存");
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存反馈失败");
    } finally {
      setSubmittingFeedback(false);
    }
  };

  const handleCopy = async () => {
    const ok = await copyToClipboard(sanitizeAssistantMarkdown(msg.content_text || ""));
    if (!ok) {
      message.warning("复制失败，请手动选中复制");
      return;
    }
    setCopied(true);
    message.success("已复制回复内容");
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => setCopied(false), 1800);
  };

  const handleCopyWithReasoning = async () => {
    setMoreOpen(false);
    const cleanReason = sanitizeAssistantMarkdown(msg.reasoning_text || "");
    const cleanBody = sanitizeAssistantMarkdown(msg.content_text || "");
    const full = `## 思考过程\n\n${cleanReason}\n\n## 回复内容\n\n${cleanBody}`;
    const ok = await copyToClipboard(full);
    if (ok) {
      message.success("已复制思考过程与回复");
    } else {
      message.warning("复制失败，请手动选中复制");
    }
  };

  const handleExportMarkdown = () => {
    setMoreOpen(false);
    const safeTitle = (sessionTitle || "y-point-reply").replace(/[\\/:*?"<>|]/g, "_").slice(0, 40);
    const parts: string[] = [`# ${sessionTitle || "Y-Point 回复"}`, ""];
    if (msg.create_time) {
      parts.push(`> 生成时间：${msg.create_time}`, "");
    }
    const cleanReason = sanitizeAssistantMarkdown(msg.reasoning_text || "");
    if (cleanReason) {
      parts.push("## 思考过程", "", cleanReason, "");
    }
    parts.push("## 回复内容", "", sanitizeAssistantMarkdown(msg.content_text || ""));
    downloadMarkdownFile(`${safeTitle}_turn${msg.seq}.md`, parts.join("\n"));
    message.success("已导出 Markdown 文件");
  };

  const toggleDislikeTag = (tag: string) => {
    setSelectedTags((prev) => (prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag]));
  };

  const handleLikeClick = () => {
    setDislikeOpen(false);
    submitFeedback(currentRating === "like" ? "none" : "like");
  };

  const handleDislikeClick = () => {
    if (currentRating === "dislike") {
      setDislikeOpen(false);
      submitFeedback("none");
      return;
    }
    setDislikeOpen(true);
    submitFeedback("dislike", selectedTags, reasonText);
  };

  const dislikePopoverContent = (
    <div className="yp-feedback-popover">
      <div className="yp-feedback-popover-title">告诉我们哪里可以做得更好</div>
      <div className="yp-feedback-tags">
        {DISLIKE_QUICK_TAGS.map((tag) => (
          <button
            key={tag}
            type="button"
            className={`yp-feedback-tag${selectedTags.includes(tag) ? " selected" : ""}`}
            onClick={() => toggleDislikeTag(tag)}
          >
            {tag}
          </button>
        ))}
      </div>
      <Input.TextArea
        value={reasonText}
        onChange={(e) => setReasonText(e.target.value)}
        placeholder="补充说明（可选）"
        autoSize={{ minRows: 2, maxRows: 4 }}
        maxLength={500}
      />
      <div style={{ display: "flex", justifyContent: "flex-end", gap: 6 }}>
        <Button size="small" onClick={() => setDislikeOpen(false)}>
          关闭
        </Button>
        <Button
          size="small"
          type="primary"
          loading={submittingFeedback}
          onClick={async () => {
            await submitFeedback("dislike", selectedTags, reasonText);
            setDislikeOpen(false);
          }}
        >
          提交详情
        </Button>
      </div>
    </div>
  );

  const moreMenuContent = (
    <div className="yp-more-menu">
      {msg.reasoning_text ? (
        <button type="button" className="yp-more-menu-item" onClick={handleCopyWithReasoning}>
          <Brain size={14} />
          <span>复制思考 + 回复</span>
        </button>
      ) : null}
      <button type="button" className="yp-more-menu-item" onClick={handleExportMarkdown}>
        <Download size={14} />
        <span>导出本条回复 (.md)</span>
      </button>
      <button
        type="button"
        className="yp-more-menu-item"
        disabled={isStreaming}
        onClick={() => {
          setMoreOpen(false);
          onFork(msg.message_uid);
        }}
      >
        <GitBranch size={14} />
        <span>从此处分叉新会话</span>
      </button>
      {msg.run_uid ? (
        <button
          type="button"
          className="yp-more-menu-item"
          onClick={() => {
            setMoreOpen(false);
            onInspectRun(msg.run_uid!);
          }}
        >
          <Activity size={14} />
          <span>查看运行轨迹</span>
        </button>
      ) : null}
    </div>
  );

  return (
    <div className="yp-msg-actions" role="toolbar" aria-label="回复操作栏">
      <Tooltip title={copied ? "已复制" : "复制回复"}>
        <button
          type="button"
          className={`yp-msg-action-btn${copied ? " active-copied" : ""}`}
          aria-label="复制回复"
          disabled={!msg.content_text}
          onClick={handleCopy}
        >
          {copied ? <Check size={14} /> : <Copy size={14} />}
        </button>
      </Tooltip>

      <Tooltip title="使用当前模型重新生成">
        <button
          type="button"
          className="yp-msg-action-btn"
          aria-label="重新生成"
          disabled={!canRegenerate || isStreaming}
          onClick={onRegenerate}
        >
          <RotateCcw size={14} />
        </button>
      </Tooltip>

      <Tooltip title={currentRating === "like" ? "取消点赞" : "有帮助"}>
        <button
          type="button"
          className={`yp-msg-action-btn${currentRating === "like" ? " active-like" : ""}`}
          aria-label="点赞"
          disabled={submittingFeedback || !sessionUid}
          onClick={handleLikeClick}
        >
          <ThumbsUp size={14} />
        </button>
      </Tooltip>

      <Popover
        trigger="click"
        placement="bottomLeft"
        open={dislikeOpen}
        onOpenChange={(v) => setDislikeOpen(v)}
        content={dislikePopoverContent}
      >
        <Tooltip title={currentRating === "dislike" ? "取消点踩" : "需要改进"}>
          <button
            type="button"
            className={`yp-msg-action-btn${currentRating === "dislike" ? " active-dislike" : ""}`}
            aria-label="点踩"
            disabled={submittingFeedback || !sessionUid}
            onClick={handleDislikeClick}
          >
            <ThumbsDown size={14} />
          </button>
        </Tooltip>
      </Popover>

      <span className="yp-msg-action-divider" />

      <Tooltip title={isSpeaking ? "停止朗读" : "朗读回复"}>
        <button
          type="button"
          className={`yp-msg-action-btn${isSpeaking ? " active-speaking" : ""}`}
          aria-label={isSpeaking ? "停止朗读" : "朗读回复"}
          disabled={!msg.content_text}
          onClick={() => onToggleSpeak(msg)}
        >
          {isSpeaking ? <VolumeX size={14} /> : <Volume2 size={14} />}
        </button>
      </Tooltip>

      <Tooltip title="引用本条内容追问">
        <button
          type="button"
          className="yp-msg-action-btn"
          aria-label="引用追问"
          disabled={!msg.content_text}
          onClick={() => onQuote(msg)}
        >
          <CornerDownRight size={14} />
        </button>
      </Tooltip>

      <Popover
        trigger="click"
        placement="bottomLeft"
        open={moreOpen}
        onOpenChange={(v) => setMoreOpen(v)}
        content={moreMenuContent}
      >
        <Tooltip title="更多操作">
          <button type="button" className="yp-msg-action-btn" aria-label="更多操作">
            <MoreHorizontal size={14} />
          </button>
        </Tooltip>
      </Popover>
    </div>
  );
}

export default function ChatPage() {
  const { message, modal } = AntdApp.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const setSearchParamsRef = useRef(setSearchParams);
  setSearchParamsRef.current = setSearchParams;
  const [agents, setAgents] = useState<AgentItem[]>([]);
  const [models, setModels] = useState<ModelConfigItem[]>([]);
  const [skills, setSkills] = useState<SkillSummaryItem[]>([]);
  const [mcpServers, setMcpServers] = useState<McpSummaryItem[]>([]);
  const [kbs, setKbs] = useState<KbSummaryItem[]>([]);
  const [customTools, setCustomTools] = useState<ToolSummaryItem[]>([]);
  const [sessions, setSessions] = useState<SessionItem[]>([]);
  const [sessionsPage, setSessionsPage] = useState(1);
  const [sessionsHasMore, setSessionsHasMore] = useState(false);
  const [sessionsTotal, setSessionsTotal] = useState(0);
  const [loadingMoreSessions, setLoadingMoreSessions] = useState(false);
  const loadingMoreSessionsRef = useRef<boolean>(false);
  const [sessionSearch, setSessionSearch] = useState("");
  const [sessionAgentFilter, setSessionAgentFilter] = useState<string | undefined>(undefined);
  const sessionAgentFilterRef = useRef<string | undefined>(undefined);
  const appliedSessionSearchRef = useRef<string>("");
  const [loadingOlderMessages, setLoadingOlderMessages] = useState(false);
  const loadingOlderMessagesRef = useRef<boolean>(false);
  const isPrependingMessagesRef = useRef<boolean>(false);
  const sessionReadyForTopLoadRef = useRef<boolean>(false);
  const [loadingSessionDetail, setLoadingSessionDetail] = useState(false);
  const [mobileRailOpen, setMobileRailOpen] = useState(false);
  const debouncedSessionSearch = useDebouncedValue(sessionSearch, 300);
  const [editingSessionUid, setEditingSessionUid] = useState<string | null>(null);
  const [editingSessionTitle, setEditingSessionTitle] = useState<string>("");
  const [renamingSession, setRenamingSession] = useState(false);
  const [sessionRailCollapsed, setSessionRailCollapsed] = useState<boolean>(() => {
    try {
      return localStorage.getItem("yp.chat.rail_collapsed") === "1";
    } catch {
      return false;
    }
  });

  const toggleSessionRail = () => {
    if (typeof window !== "undefined" && window.innerWidth < 768) {
      setMobileRailOpen((prev) => !prev);
      return;
    }
    setSessionRailCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem("yp.chat.rail_collapsed", next ? "1" : "0");
      } catch {
        // 忽略受限存储环境异常
      }
      return next;
    });
  };
  const [currentSessionUid, setCurrentSessionUid] = useState<string | null>(searchParams.get("session"));
  const currentSessionUidRef = useRef<string | null>(currentSessionUid);
  const setActiveSessionUid = useCallback((uid: string | null) => {
    currentSessionUidRef.current = uid;
    setCurrentSessionUid(uid);
  }, []);
  const [sessionDetail, setSessionDetail] = useState<SessionDetail | null>(null);
  const [selectedAgentUid, setSelectedAgentUid] = useState<string>("");
  const [selectedModelUid, setSelectedModelUid] = useState<string>("");
  const [applyModelToSubagents, setApplyModelToSubagents] = useState<boolean>(() => {
    try {
      const stored = localStorage.getItem("yp.chat.apply_model_to_subagents");
      return stored === null ? true : stored === "1";
    } catch {
      return true;
    }
  });
  const toggleApplyModelToSubagents = () => {
    setApplyModelToSubagents((prev) => {
      const next = !prev;
      try {
        localStorage.setItem("yp.chat.apply_model_to_subagents", next ? "1" : "0");
      } catch {
        // 忽略受限存储环境异常
      }
      return next;
    });
  };
  const [thinkingMode, setThinkingMode] = useState<"auto" | "enabled" | "disabled">("enabled");
  const [draft, setDraft] = useState("");
  const [pendingUserMsg, setPendingUserMsg] = useState<{
    sessionUid: string;
    runUid: string | null;
    content: string;
    attachments?: UploadedAttachment[];
  } | null>(null);
  const [live, setLive] = useState<LiveRunState>(createInitialLiveRunState);
  const [previewArt, setPreviewArt] = useState<ArtifactMeta | null>(null);
  const [previewImage, setPreviewImage] = useState<{ url: string; name: string } | null>(null);
  const [outlineOpen, setOutlineOpen] = useState(false);
  const [outlineLoading, setOutlineLoading] = useState(false);
  const [outlineData, setOutlineData] = useState<AttachmentOutlineResult | null>(null);
  const [ocrStartPage, setOcrStartPage] = useState<number>(1);
  const [ocrEndPage, setOcrEndPage] = useState<number>(5);
  const [ocrRunning, setOcrRunning] = useState(false);
  const [previewCitation, setPreviewCitation] = useState<KbCitationItem | null>(null);
  const [previewDocChunks, setPreviewDocChunks] = useState<KbChunkItem[]>([]);
  const [loadingPreviewChunks, setLoadingPreviewChunks] = useState(false);
  const activeCiteChunkRef = useRef<HTMLDivElement | null>(null);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [inspectorRunUid, setInspectorRunUid] = useState<string | null>(null);
  const [inspectorLoading, setInspectorLoading] = useState(false);
  const [inspectorTree, setInspectorTree] = useState<RunTreeDetail | null>(null);
  const [speakingMessageUid, setSpeakingMessageUid] = useState<string | null>(null);
  const [compacting, setCompacting] = useState(false);
  const [compactionExpanded, setCompactionExpanded] = useState(false);
  const [editingUserMsgUid, setEditingUserMsgUid] = useState<string | null>(null);
  const [editingUserDraft, setEditingUserDraft] = useState("");
  const [forking, setForking] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [exportIncludeReasoning, setExportIncludeReasoning] = useState(true);
  const [exportIncludeTools, setExportIncludeTools] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [downloadingArtifactsZip, setDownloadingArtifactsZip] = useState(false);
  const [shareModalOpen, setShareModalOpen] = useState(false);
  const sessionComposerStashRef = useRef<Map<string, SessionComposerSnapshot>>(new Map());

  // 智能滚动回到底部状态
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);
  const isNearBottomRef = useRef<boolean>(true);

  // Composer "+" 扩展与真实附件上传状态
  const [plusMenuOpen, setPlusMenuOpen] = useState(false);
  const [plusSubTab, setPlusSubTab] = useState<"skills" | "mcp" | "kb" | "tools" | null>(null);
  const [plusSideSearch, setPlusSideSearch] = useState("");
  const debouncedPlusSearch = useDebouncedValue(plusSideSearch, 250);
  const [plusSideSearching, setPlusSideSearching] = useState(false);
  const resourceHasMoreRef = useRef<{ skills: boolean; mcp: boolean; kb: boolean; tools: boolean }>({
    skills: false,
    mcp: false,
    kb: false,
    tools: false,
  });
  const [uploadedAttachments, setUploadedAttachments] = useState<UploadedAttachment[]>([]);
  const [uploadingFiles, setUploadingFiles] = useState(false);
  const [composerDragOver, setComposerDragOver] = useState(false);
  const [composerExpanded, setComposerExpanded] = useState(false);
  const [webStatus, setWebStatus] = useState<WebSearchStatus | null>(null);
  const [webSearchEnabled, setWebSearchEnabled] = useState<boolean>(true);
  const [selectedSkillUids, setSelectedSkillUids] = useState<string[]>([]);
  const [selectedMcpUids, setSelectedMcpUids] = useState<string[]>([]);
  const [selectedKbUids, setSelectedKbUids] = useState<string[]>([]);
  const [selectedToolUids, setSelectedToolUids] = useState<string[]>([]);
  const [mentionableAgents, setMentionableAgents] = useState<MentionableAgentItem[]>([]);
  const [selectedSubagentUids, setSelectedSubagentUids] = useState<string[]>([]);
  const [promptTemplates, setPromptTemplates] = useState<PromptTemplateItem[]>([]);
  const [templateModalOpen, setTemplateModalOpen] = useState(false);
  const [templateModalStartInCreate, setTemplateModalStartInCreate] = useState(false);
  const [triggerState, setTriggerState] = useState<ComposerTriggerState | null>(null);
  const [triggerActiveIndex, setTriggerActiveIndex] = useState(0);
  const [triggerDismissedKey, setTriggerDismissedKey] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const composerRef = useRef<ComponentRef<typeof Input.TextArea> | null>(null);
  const activeSessionItemRef = useRef<HTMLDivElement | null>(null);
  const lastScrolledSessionUidRef = useRef<string | null>(null);
  const initializedRef = useRef<boolean>(false);

  const abortRef = useRef<AbortController | null>(null);
  const sessionDetailReqSeqRef = useRef<number>(0);
  const submittingRef = useRef<boolean>(false);
  const [sendingSupplement, setSendingSupplement] = useState(false);
  const [withdrawingMsgUid, setWithdrawingMsgUid] = useState<string | null>(null);
  const pendingEarlySteersRef = useRef<Array<{ text: string; attachments: UploadedAttachment[] }>>([]);
  const restoredErrorRunUidRef = useRef<string | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const chatColumnRef = useRef<HTMLDivElement | null>(null);
  const lastScrollTopRef = useRef<number>(0);
  const programmaticScrollUntilRef = useRef<number>(0);
  const touchStartYRef = useRef<number | null>(null);
  const lastUserPromptRef = useRef<string>("");
  const initialSessionParamRef = useRef<string | null>(searchParams.get("session"));
  const initialNewParamRef = useRef<boolean>(searchParams.get("new") === "1");
  const initialTeamParamRef = useRef<string | null>(searchParams.get("team"));
  const initialRecruitParamRef = useRef<boolean>(searchParams.get("recruit") === "1");
  const [teams, setTeams] = useState<AgentTeamItem[]>([]);
  const [selectedTeamUid, setSelectedTeamUid] = useState<string | null>(null);
  const [teamBannerCollapsed, setTeamBannerCollapsed] = useState(false);
  const [agentFilterOpen, setAgentFilterOpen] = useState(false);
  const [stageDragOver, setStageDragOver] = useState(false);
  const stageDragDepthRef = useRef(0);
  const [isWideDesktop, setIsWideDesktop] = useState<boolean>(() =>
    typeof window !== "undefined" ? window.matchMedia("(min-width: 1200px)").matches : true,
  );

  useEffect(() => {
    const mq = window.matchMedia("(min-width: 1200px)");
    const onChange = (ev: MediaQueryListEvent) => setIsWideDesktop(ev.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const enabledModels = useMemo(() => models.filter((m) => m.is_enabled && !isEmbeddingModel(m)), [models]);

  const activeAgentDefaultModelLabel = useMemo(() => {
    const activeTeam = selectedTeamUid ? teams.find((t) => t.team_uid === selectedTeamUid) : null;
    const effectiveAgentUid = activeTeam?.coordinator_agent_uid || selectedAgentUid;
    const ag = agents.find((a) => a.agent_uid === effectiveAgentUid) || agents.find((a) => a.is_default);
    const boundModel = ag?.model_uid ? models.find((m) => m.model_uid === ag.model_uid) : null;
    const fallbackDefault = models.find((m) => m.is_default);
    const target = boundModel || fallbackDefault;
    return target ? target.display_name || target.model_code : "";
  }, [agents, models, selectedAgentUid, selectedTeamUid, teams]);

  const loadPromptTemplates = useCallback(async () => {
    try {
      const list = await fetchPromptTemplates();
      setPromptTemplates(list);
    } catch {
      // 忽略模板加载失败，避免阻断对话主流程
    }
  }, []);

  useEffect(() => {
    void loadPromptTemplates();
    fetchWebSearchStatus()
      .then((st) => setWebStatus(st))
      .catch(() => setWebStatus(null));
  }, [loadPromptTemplates]);

  const refreshMentionableAgents = useCallback(async (agentUidOverride?: string) => {
    const targetUid = agentUidOverride !== undefined ? agentUidOverride : selectedAgentUid;
    try {
      const list = await fetchMentionableAgents(targetUid || undefined);
      setMentionableAgents(list);
      if (targetUid) {
        setSelectedSubagentUids((prev) => prev.filter((uid) => uid !== targetUid));
      }
    } catch {
      setMentionableAgents([]);
    }
  }, [selectedAgentUid]);

  useEffect(() => {
    let active = true;
    fetchMentionableAgents(selectedAgentUid || undefined)
      .then((list) => {
        if (!active) return;
        setMentionableAgents(list);
        if (selectedAgentUid) {
          setSelectedSubagentUids((prev) => prev.filter((uid) => uid !== selectedAgentUid));
        }
      })
      .catch(() => {
        if (active) setMentionableAgents([]);
      });
    return () => {
      active = false;
    };
  }, [selectedAgentUid]);

  const openCitationPreview = useCallback(async (cite: KbCitationItem) => {
    setPreviewCitation(cite);
    setPreviewDocChunks([]);
    setLoadingPreviewChunks(true);
    try {
      const res = await request<PaginatedResult<KbChunkItem>>(
        `/api/v1/knowledge-bases/${cite.kb_uid}/documents/${cite.doc_uid}/chunks?page=1&page_size=200`,
      );
      setPreviewDocChunks(res.items);
    } catch {
      // 保留引用快照正文兜底展示
      setPreviewDocChunks([]);
    } finally {
      setLoadingPreviewChunks(false);
    }
  }, []);

  useEffect(() => {
    if (previewCitation && !loadingPreviewChunks && activeCiteChunkRef.current) {
      activeCiteChunkRef.current.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }, [previewCitation, loadingPreviewChunks, previewDocChunks]);

  const loadSessions = useCallback(
    async (opts?: { page?: number; append?: boolean; agentUid?: string; q?: string }) => {
      const targetPage = opts?.page ?? 1;
      const append = Boolean(opts?.append);
      const agentUid = opts && "agentUid" in opts ? opts.agentUid : sessionAgentFilterRef.current;
      const query = opts && "q" in opts ? opts.q : appliedSessionSearchRef.current;
      const params = new URLSearchParams();
      params.set("page", String(targetPage));
      params.set("page_size", "30");
      if (agentUid) {
        params.set("agent_uid", agentUid);
      }
      if (query && query.trim()) {
        params.set("q", query.trim());
      }
      const res = await request<PaginatedResult<SessionItem>>(`/api/v1/sessions?${params.toString()}`);
      setSessionsPage(res.page);
      setSessionsHasMore(res.has_more);
      setSessionsTotal(res.total);
      if (append) {
        setSessions((prev) => {
          const seen = new Set(prev.map((s) => s.session_uid));
          const merged = [...prev];
          for (const item of res.items) {
            if (!seen.has(item.session_uid)) {
              merged.push(item);
            }
          }
          return merged;
        });
      } else {
        setSessions(res.items);
      }
      return res.items;
    },
    [],
  );

  const handleLoadMoreSessions = useCallback(async () => {
    if (loadingMoreSessionsRef.current || !sessionsHasMore) return;
    loadingMoreSessionsRef.current = true;
    setLoadingMoreSessions(true);
    try {
      await loadSessions({ page: sessionsPage + 1, append: true });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载更多会话失败");
    } finally {
      loadingMoreSessionsRef.current = false;
      setLoadingMoreSessions(false);
    }
  }, [loadSessions, message, sessionsHasMore, sessionsPage]);

  const handleSessionListScroll = useCallback(
    (e: UIEvent<HTMLDivElement>) => {
      const el = e.currentTarget;
      const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
      if (distanceFromBottom <= 60 && sessionsHasMore && !loadingMoreSessionsRef.current) {
        void handleLoadMoreSessions();
      }
    },
    [handleLoadMoreSessions, sessionsHasMore],
  );

  const stashAndRestoreComposer = useCallback(
    (
      fromUid: string | null,
      toUid: string | null,
      opts?: { resetTarget?: boolean; presetDraft?: string },
    ) => {
      const fromKey = fromUid || NEW_DRAFT_STASH_KEY;
      sessionComposerStashRef.current.set(fromKey, {
        draft,
        uploadedAttachments: [...uploadedAttachments],
        selectedSkillUids: [...selectedSkillUids],
        selectedMcpUids: [...selectedMcpUids],
        selectedKbUids: [...selectedKbUids],
        selectedToolUids: [...selectedToolUids],
        selectedSubagentUids: [...selectedSubagentUids],
        selectedModelUid,
        composerExpanded,
      });

      setPreviewArt(null);
      setPreviewCitation(null);
      setOutlineOpen(false);
      setEditingUserMsgUid(null);
      setEditingUserDraft("");
      setTriggerState(null);
      setTriggerDismissedKey(null);

      const toKey = toUid || NEW_DRAFT_STASH_KEY;
      if (opts?.resetTarget) {
        sessionComposerStashRef.current.delete(toKey);
      }
      const saved = opts?.resetTarget ? undefined : sessionComposerStashRef.current.get(toKey);
      if (saved) {
        setDraft(opts?.presetDraft !== undefined ? opts.presetDraft : saved.draft);
        setUploadedAttachments(saved.uploadedAttachments);
        setSelectedSkillUids(saved.selectedSkillUids);
        setSelectedMcpUids(saved.selectedMcpUids);
        setSelectedKbUids(saved.selectedKbUids);
        setSelectedToolUids(saved.selectedToolUids);
        setSelectedSubagentUids(saved.selectedSubagentUids);
        setSelectedModelUid(saved.selectedModelUid);
        setComposerExpanded(saved.composerExpanded);
      } else {
        setDraft(opts?.presetDraft ?? "");
        setUploadedAttachments([]);
        setSelectedSkillUids([]);
        setSelectedMcpUids([]);
        setSelectedKbUids([]);
        setSelectedToolUids([]);
        setSelectedSubagentUids([]);
        setSelectedModelUid("");
        setComposerExpanded(false);
      }
    },
    [
      composerExpanded,
      draft,
      selectedKbUids,
      selectedMcpUids,
      selectedModelUid,
      selectedSkillUids,
      selectedSubagentUids,
      selectedToolUids,
      uploadedAttachments,
    ],
  );

  const ensureSessionInList = useCallback((detail: SessionDetail) => {
    const summary: SessionItem = {
      session_uid: detail.session_uid,
      default_agent_uid: detail.default_agent_uid,
      default_agent_name: detail.default_agent_name,
      default_agent_code: detail.default_agent_code,
      default_agent_is_default: detail.default_agent_is_default,
      team_uid: detail.team_uid ?? null,
      team_name: detail.team_name ?? null,
      team_collaboration_mode: detail.team_collaboration_mode ?? null,
      team_member_count: detail.team_member_count ?? 0,
      title: detail.title,
      state: detail.state,
      active_run_uid: detail.active_run_uid,
      active_run_state: detail.active_run_state ?? null,
      has_pending_interrupt: Boolean(detail.has_pending_interrupt || detail.pending_interrupts?.length),
      last_run_uid: detail.last_run_uid,
      last_message_seq: detail.last_message_seq,
      update_time: detail.update_time,
    };
    setSessions((prev) => {
      const idx = prev.findIndex((s) => s.session_uid === summary.session_uid);
      if (idx >= 0) {
        const next = [...prev];
        next[idx] = { ...next[idx], ...summary };
        return next;
      }
      return [summary, ...prev];
    });
  }, []);

  const loadSessionDetail = useCallback(
    async (uid: string): Promise<SessionDetail | null> => {
      const reqSeq = ++sessionDetailReqSeqRef.current;
      sessionReadyForTopLoadRef.current = false;
      setLoadingSessionDetail(true);
      try {
        const detail = await request<SessionDetail>(`/api/v1/sessions/${uid}?message_limit=50`);
        if (reqSeq !== sessionDetailReqSeqRef.current || currentSessionUidRef.current !== uid) {
          return null;
        }
        setSessionDetail(detail);
        setSelectedAgentUid(detail.default_agent_uid);
        setSelectedTeamUid(detail.team_uid ?? null);
        if (!sessionAgentFilterRef.current && !appliedSessionSearchRef.current) {
          ensureSessionInList(detail);
        }
        return detail;
      } finally {
        if (reqSeq === sessionDetailReqSeqRef.current) {
          setLoadingSessionDetail(false);
        }
      }
    },
    [ensureSessionInList],
  );

  const refreshDirectoryIfTeamMutated = useCallback(
    async (detail: SessionDetail | null, liveCalls: LiveToolCall[], prevTeamUid: string | null) => {
      const touchedTeamTool = liveCalls.some((tc) => TEAM_CARD_TOOL_NAMES.has(tc.toolCallName));
      const lastRunUid = detail?.last_run_uid || detail?.active_run_uid || null;
      const persistedTools = lastRunUid ? detail?.tool_invocations?.[lastRunUid] || [] : [];
      const persistedTouchedTeam = persistedTools.some((inv) => TEAM_CARD_TOOL_NAMES.has(inv.tool_name));
      const teamChanged = Boolean(detail && (detail.team_uid ?? null) !== prevTeamUid);
      if (!touchedTeamTool && !persistedTouchedTeam && !teamChanged) {
        return;
      }
      try {
        const [agentPage, teamPage] = await Promise.all([
          request<PaginatedResult<AgentItem>>("/api/v1/agents?page=1&page_size=100"),
          fetchAgentTeams({ page_size: 100 }),
        ]);
        setAgents(agentPage.items);
        setTeams((teamPage.items || []).filter((t) => t.is_enabled));
        await refreshMentionableAgents(detail?.default_agent_uid || selectedAgentUid);
      } catch {
        // 忽略目录刷新失败，不打断主对话
      }
    },
    [refreshMentionableAgents, selectedAgentUid],
  );

  const attachRunReconnect = useCallback(
    (sessionUid: string, runUid: string, afterSeq = 0) => {
      abortRef.current?.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      const prevTeamUid = selectedTeamUid;
      let reconnectedTools: LiveToolCall[] = [];
      setLive((prev) => ({
        ...prev,
        runUid,
        status: "streaming",
        errorMessage: null,
      }));
      reconnectRunEvents({
        runUid,
        afterSeq,
        signal: ctrl.signal,
        onEvent: (ev, evId) => {
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) return;
          setLive((prev) => {
            const next = reduceAgUiEvent(prev, ev, evId);
            reconnectedTools = next.toolCalls;
            return next;
          });
        },
      })
        .then(async () => {
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) return;
          const [refreshed] = await Promise.all([loadSessionDetail(sessionUid), loadSessions()]);
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) return;
          void refreshDirectoryIfTeamMutated(refreshed, reconnectedTools, prevTeamUid);
          if (!refreshed || !refreshed.active_run_uid) {
            setLive((prev) => ({
              ...prev,
              status: prev.status === "streaming" ? "completed" : prev.status,
              artifacts: [],
              interrupts: [],
            }));
            setPendingUserMsg(null);
          }
        })
        .catch((err) => {
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) return;
          setLive((prev) =>
            prev.status === "streaming"
              ? {
                  ...prev,
                  status: "error",
                  errorMessage: err instanceof Error ? err.message : "实时事件流连接中断",
                }
              : prev,
          );
        });
    },
    [loadSessionDetail, loadSessions, refreshDirectoryIfTeamMutated, selectedTeamUid],
  );

  useEffect(() => {
    const trimmed = debouncedSessionSearch.trim();
    if (trimmed !== appliedSessionSearchRef.current) {
      appliedSessionSearchRef.current = trimmed;
      void loadSessions({ page: 1, agentUid: sessionAgentFilterRef.current, q: trimmed });
    }
  }, [debouncedSessionSearch, loadSessions]);

  const handleLoadOlderMessages = useCallback(async () => {
    if (
      !currentSessionUid ||
      !sessionDetail?.has_more_messages ||
      !sessionDetail.earliest_message_seq ||
      loadingOlderMessagesRef.current
    ) {
      return;
    }
    const el = scrollRef.current;
    const prevScrollHeight = el ? el.scrollHeight : 0;
    const prevScrollTop = el ? el.scrollTop : 0;
    loadingOlderMessagesRef.current = true;
    setLoadingOlderMessages(true);
    try {
      const res = await request<MessagePageResult>(
        `/api/v1/sessions/${currentSessionUid}/messages?before_seq=${sessionDetail.earliest_message_seq}&limit=50`,
      );
      isPrependingMessagesRef.current = true;
      isNearBottomRef.current = false;
      setSessionDetail((prev) => {
        if (!prev || prev.session_uid !== currentSessionUid) return prev;
        const existingIds = new Set(prev.messages.map((m) => m.message_uid));
        const older = res.items.filter((m) => !existingIds.has(m.message_uid));
        const merged = [...older, ...prev.messages];
        return {
          ...prev,
          messages: merged,
          has_more_messages: res.has_more,
          earliest_message_seq: res.next_before_seq ?? (merged[0]?.seq ?? prev.earliest_message_seq),
        };
      });
      if (el) {
        window.requestAnimationFrame(() => {
          const delta = el.scrollHeight - prevScrollHeight;
          el.scrollTop = prevScrollTop + delta;
          lastScrollTopRef.current = el.scrollTop;
          isPrependingMessagesRef.current = false;
        });
      } else {
        isPrependingMessagesRef.current = false;
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载更早历史消息失败");
    } finally {
      loadingOlderMessagesRef.current = false;
      setLoadingOlderMessages(false);
    }
  }, [currentSessionUid, message, sessionDetail?.earliest_message_seq, sessionDetail?.has_more_messages]);

  // 切换主 Agent 时，仅同步该 Agent 的联网默认开关；模型保持“跟随各 Agent 默认模型”，避免静默覆盖子 Agent 模型
  useEffect(() => {
    if (!selectedAgentUid || !agents.length) {
      return;
    }
    const ag = agents.find((a) => a.agent_uid === selectedAgentUid);
    if (ag) {
      setWebSearchEnabled(ag.runtime_settings_json?.enable_web_search !== false);
    }
  }, [agents, selectedAgentUid]);

  useEffect(() => {
    let active = true;
    Promise.all([
      request<PaginatedResult<AgentItem>>("/api/v1/agents?page=1&page_size=100").then((r) => r.items),
      loadSessions(),
      request<PaginatedResult<ModelConfigItem>>("/api/v1/llm/models?page=1&page_size=100")
        .then((r) => r.items)
        .catch(() => [] as ModelConfigItem[]),
      request<PaginatedResult<SkillSummaryItem>>("/api/v1/skills?page=1&page_size=100")
        .then((r) => {
          resourceHasMoreRef.current.skills = Boolean(r.has_more);
          return r.items;
        })
        .catch(() => [] as SkillSummaryItem[]),
      request<PaginatedResult<McpSummaryItem>>("/api/v1/mcp-servers?page=1&page_size=100")
        .then((r) => {
          resourceHasMoreRef.current.mcp = Boolean(r.has_more);
          return r.items;
        })
        .catch(() => [] as McpSummaryItem[]),
      request<PaginatedResult<KbSummaryItem>>("/api/v1/knowledge-bases?page=1&page_size=100")
        .then((r) => {
          resourceHasMoreRef.current.kb = Boolean(r.has_more);
          return r.items;
        })
        .catch(() => [] as KbSummaryItem[]),
      request<PaginatedResult<ToolSummaryItem>>("/api/v1/tools?page=1&page_size=100")
        .then((r) => {
          resourceHasMoreRef.current.tools = Boolean(r.has_more);
          return r.items;
        })
        .catch(() => [] as ToolSummaryItem[]),
      fetchAgentTeams({ page_size: 100 })
        .then((r) => (r.items || []).filter((t) => t.is_enabled))
        .catch(() => [] as AgentTeamItem[]),
    ])
      .then(async ([agentList, sessList, modelList, skillList, mcpList, kbList, toolList, teamList]) => {
        if (!active) {
          return;
        }
        setAgents(agentList);
        setTeams(teamList);
        setModels(modelList);
        setSkills(skillList.filter((s) => s.is_enabled));
        setMcpServers(mcpList.filter((m) => m.is_enabled));
        setKbs(kbList.filter((k) => k.is_enabled));
        setCustomTools(toolList.filter((t) => t.is_enabled && !t.is_builtin));

        const defAgent = agentList.find((a) => a.is_default) || agentList[0];
        if (defAgent) {
          setSelectedAgentUid(defAgent.agent_uid);
        }
        const startNewDraft = initialNewParamRef.current;
        initialNewParamRef.current = false;
        const startRecruit = initialRecruitParamRef.current;
        initialRecruitParamRef.current = false;
        const fromTeamQuery = initialTeamParamRef.current;
        initialTeamParamRef.current = null;
        const fromQuery = initialSessionParamRef.current;
        initialSessionParamRef.current = null;
        if (fromTeamQuery) {
          const targetTeam = teamList.find((t) => t.team_uid === fromTeamQuery);
          if (targetTeam) {
            setSelectedTeamUid(targetTeam.team_uid);
            setSelectedAgentUid(targetTeam.coordinator_agent_uid);
          }
          setActiveSessionUid(null);
          setSessionDetail(null);
          setSearchParamsRef.current({}, { replace: true });
          window.requestAnimationFrame(() => composerRef.current?.focus());
          initializedRef.current = true;
          return;
        }
        if (startNewDraft) {
          setActiveSessionUid(null);
          setSessionDetail(null);
          setSelectedTeamUid(null);
          if (startRecruit) {
            setDraft("帮我组建一个「」智能体团队，需要包含以下角色分工，并推荐合适的协作模式（自由协调 / 顺序接力 SOP / 并行+质检审核）：\n1. \n2. ");
          }
          setSearchParamsRef.current({}, { replace: true });
          window.requestAnimationFrame(() => composerRef.current?.focus());
          initializedRef.current = true;
          return;
        }
        let targetUid = fromQuery || sessList[0]?.session_uid || null;
        if (targetUid) {
          setActiveSessionUid(targetUid);
          let detail: SessionDetail | null = null;
          try {
            detail = await loadSessionDetail(targetUid);
          } catch (err) {
            if (fromQuery && err instanceof ApiError && err.status === 404) {
              message.warning("该运行所属会话已被删除，已切换到最近会话");
              const fallbackUid = sessList[0]?.session_uid || null;
              targetUid = fallbackUid;
              setActiveSessionUid(fallbackUid);
              if (fallbackUid) {
                setSearchParamsRef.current({ session: fallbackUid }, { replace: true });
                detail = await loadSessionDetail(fallbackUid);
              } else {
                setSearchParamsRef.current({}, { replace: true });
                setSessionDetail(null);
              }
            } else {
              throw err;
            }
          }
          if (detail?.active_run_uid && targetUid && active && currentSessionUidRef.current === targetUid) {
            attachRunReconnect(targetUid, detail.active_run_uid, 0);
          }
        }
        initializedRef.current = true;
      })
      .catch((err) => {
        initializedRef.current = true;
        if (active) {
          message.error(err instanceof ApiError ? err.message : "初始化对话工作台失败");
        }
      });
    return () => {
      active = false;
      abortRef.current?.abort();
      if (typeof window !== "undefined" && "speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }
    };
  }, [attachRunReconnect, loadSessionDetail, loadSessions, message, setActiveSessionUid]);

  // 后台会话存在活跃运行或待确认时，每 4 秒轻量轮询首页会话状态以更新左侧状态角标
  const hasBackgroundActiveSession = useMemo(
    () =>
      sessions.some(
        (s) =>
          s.session_uid !== currentSessionUid &&
          (Boolean(s.active_run_uid) || Boolean(s.has_pending_interrupt)),
      ),
    [currentSessionUid, sessions],
  );

  useEffect(() => {
    if (!hasBackgroundActiveSession) {
      return;
    }
    let cancelled = false;
    const poll = async () => {
      try {
        const params = new URLSearchParams({ page: "1", page_size: "30" });
        if (sessionAgentFilterRef.current) {
          params.set("agent_uid", sessionAgentFilterRef.current);
        }
        if (appliedSessionSearchRef.current) {
          params.set("q", appliedSessionSearchRef.current);
        }
        const res = await request<PaginatedResult<SessionItem>>(`/api/v1/sessions?${params.toString()}`);
        if (cancelled) return;
        const freshMap = new Map(res.items.map((item) => [item.session_uid, item]));
        setSessions((prev) =>
          prev.map((item) => {
            const fresh = freshMap.get(item.session_uid);
            return fresh ? { ...item, ...fresh } : item;
          }),
        );
      } catch {
        // 忽略后台轮询偶发失败
      }
    };
    const timer = window.setInterval(() => {
      void poll();
    }, 4000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [hasBackgroundActiveSession]);

  // 响应 URL ?session= / ?new=1 / ?team= / ?recruit=1 参数变化
  const urlSessionUid = searchParams.get("session");
  const urlNewFlag = searchParams.get("new");
  const urlTeamUid = searchParams.get("team");
  const urlRecruitFlag = searchParams.get("recruit");
  useEffect(() => {
    if (!initializedRef.current) {
      return;
    }
    if (urlTeamUid) {
      abortRef.current?.abort();
      setMobileRailOpen(false);
      stashAndRestoreComposer(currentSessionUidRef.current, null, { resetTarget: true });
      setActiveSessionUid(null);
      setSessionDetail(null);
      setSelectedTeamUid(urlTeamUid);
      const matched = teams.find((t) => t.team_uid === urlTeamUid);
      if (matched) {
        setSelectedAgentUid(matched.coordinator_agent_uid);
      }
      setPendingUserMsg(null);
      setLive(createInitialLiveRunState());
      setShowScrollToBottom(false);
      isNearBottomRef.current = true;
      setSearchParamsRef.current({}, { replace: true });
      window.requestAnimationFrame(() => composerRef.current?.focus());
      return;
    }
    if (urlNewFlag === "1") {
      abortRef.current?.abort();
      setMobileRailOpen(false);
      const recruitPreset =
        urlRecruitFlag === "1"
          ? "帮我组建一个「」智能体团队，需要包含以下角色分工，并推荐合适的协作模式（自由协调 / 顺序接力 SOP / 并行+质检审核）：\n1. \n2. "
          : "";
      stashAndRestoreComposer(currentSessionUidRef.current, null, {
        resetTarget: true,
        presetDraft: recruitPreset,
      });
      setActiveSessionUid(null);
      setSessionDetail(null);
      setSelectedTeamUid(null);
      setPendingUserMsg(null);
      setLive(createInitialLiveRunState());
      setShowScrollToBottom(false);
      isNearBottomRef.current = true;
      setSearchParamsRef.current({}, { replace: true });
      window.requestAnimationFrame(() => composerRef.current?.focus());
      return;
    }
    if (!urlSessionUid || urlSessionUid === currentSessionUidRef.current) {
      return;
    }
    abortRef.current?.abort();
    if (sessionAgentFilterRef.current) {
      setSessionAgentFilter(undefined);
      sessionAgentFilterRef.current = undefined;
    }
    if (appliedSessionSearchRef.current) {
      setSessionSearch("");
      appliedSessionSearchRef.current = "";
    }
    stashAndRestoreComposer(currentSessionUidRef.current, urlSessionUid);
    setActiveSessionUid(urlSessionUid);
    setPendingUserMsg(null);
    setLive(createInitialLiveRunState());
    setShowScrollToBottom(false);
    isNearBottomRef.current = true;
    void loadSessionDetail(urlSessionUid)
      .then((detail) => {
        if (detail?.active_run_uid && currentSessionUidRef.current === urlSessionUid) {
          attachRunReconnect(urlSessionUid, detail.active_run_uid, 0);
        }
      })
      .catch((err) => {
        if (currentSessionUidRef.current === urlSessionUid) {
          message.error(err instanceof ApiError ? err.message : "加载目标会话失败");
        }
      });
  }, [attachRunReconnect, loadSessionDetail, message, setActiveSessionUid, stashAndRestoreComposer, teams, urlNewFlag, urlRecruitFlag, urlSessionUid, urlTeamUid]);

  // 切换或定位会话时，仅在首次定位到该会话时将其滚入可视区，避免向下分页加载更多会话时把滚动条拉回顶部
  useEffect(() => {
    if (!currentSessionUid) {
      lastScrolledSessionUidRef.current = null;
      return;
    }
    if (lastScrolledSessionUidRef.current === currentSessionUid) {
      return;
    }
    const el = activeSessionItemRef.current;
    if (!el) {
      return;
    }
    lastScrolledSessionUidRef.current = currentSessionUid;
    const frame = window.requestAnimationFrame(() => {
      el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [currentSessionUid, sessions.length]);

  // "+" 菜单二级列表数据超过 100 条时，输入搜索词自动触发后端检索补全
  useEffect(() => {
    const q = debouncedPlusSearch.trim();
    if (!plusMenuOpen || !plusSubTab || !q || !resourceHasMoreRef.current[plusSubTab]) {
      return;
    }
    let cancelled = false;
    setPlusSideSearching(true);
    const encoded = encodeURIComponent(q);
    const task =
      plusSubTab === "skills"
        ? request<PaginatedResult<SkillSummaryItem>>(`/api/v1/skills?page=1&page_size=100&q=${encoded}`).then((r) => {
            if (cancelled) return;
            setSkills((prev) => {
              const seen = new Set(prev.map((x) => x.skill_uid));
              const extra = r.items.filter((x) => x.is_enabled && !seen.has(x.skill_uid));
              return extra.length ? [...prev, ...extra] : prev;
            });
          })
        : plusSubTab === "mcp"
          ? request<PaginatedResult<McpSummaryItem>>(`/api/v1/mcp-servers?page=1&page_size=100&q=${encoded}`).then((r) => {
              if (cancelled) return;
              setMcpServers((prev) => {
                const seen = new Set(prev.map((x) => x.mcp_uid));
                const extra = r.items.filter((x) => x.is_enabled && !seen.has(x.mcp_uid));
                return extra.length ? [...prev, ...extra] : prev;
              });
            })
          : plusSubTab === "kb"
            ? request<PaginatedResult<KbSummaryItem>>(`/api/v1/knowledge-bases?page=1&page_size=100&q=${encoded}`).then((r) => {
                if (cancelled) return;
                setKbs((prev) => {
                  const seen = new Set(prev.map((x) => x.kb_uid));
                  const extra = r.items.filter((x) => x.is_enabled && !seen.has(x.kb_uid));
                  return extra.length ? [...prev, ...extra] : prev;
                });
              })
            : request<PaginatedResult<ToolSummaryItem>>(`/api/v1/tools?page=1&page_size=100&q=${encoded}`).then((r) => {
                if (cancelled) return;
                setCustomTools((prev) => {
                  const seen = new Set(prev.map((x) => x.tool_uid));
                  const extra = r.items.filter((x) => x.is_enabled && !x.is_builtin && !seen.has(x.tool_uid));
                  return extra.length ? [...prev, ...extra] : prev;
                });
              });
    void task
      .catch(() => {
        // 忽略远端补全异常，保留本地筛选结果
      })
      .finally(() => {
        if (!cancelled) setPlusSideSearching(false);
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedPlusSearch, plusMenuOpen, plusSubTab]);

  const scrollToBottom = useCallback((smooth = false) => {
    const el = scrollRef.current;
    if (!el) return;
    isNearBottomRef.current = true;
    setShowScrollToBottom(false);
    programmaticScrollUntilRef.current = performance.now() + (smooth ? 650 : 120);
    if (smooth) {
      el.scrollTo({
        top: el.scrollHeight,
        behavior: "smooth",
      });
      return;
    }
    el.scrollTop = el.scrollHeight;
    lastScrollTopRef.current = el.scrollTop;
    window.requestAnimationFrame(() => {
      const target = scrollRef.current;
      if (!target || !isNearBottomRef.current || isPrependingMessagesRef.current) return;
      programmaticScrollUntilRef.current = performance.now() + 120;
      target.scrollTop = target.scrollHeight;
      lastScrollTopRef.current = target.scrollTop;
    });
  }, []);

  const handleMessagesWheel = useCallback((ev: ReactWheelEvent<HTMLDivElement>) => {
    const el = scrollRef.current;
    if (!el) return;
    if (ev.deltaY < 0 && el.scrollHeight > el.clientHeight + 8) {
      programmaticScrollUntilRef.current = 0;
      isNearBottomRef.current = false;
      setShowScrollToBottom(true);
    }
  }, []);

  const handleMessagesTouchStart = useCallback((ev: ReactTouchEvent<HTMLDivElement>) => {
    touchStartYRef.current = ev.touches[0]?.clientY ?? null;
  }, []);

  const handleMessagesTouchMove = useCallback((ev: ReactTouchEvent<HTMLDivElement>) => {
    const el = scrollRef.current;
    const startY = touchStartYRef.current;
    const curY = ev.touches[0]?.clientY;
    if (!el || startY == null || curY == null) return;
    if (curY - startY > 8 && el.scrollHeight > el.clientHeight + 8) {
      programmaticScrollUntilRef.current = 0;
      isNearBottomRef.current = false;
      setShowScrollToBottom(true);
    }
  }, []);

  const handleMessagesScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const currentTop = el.scrollTop;
    const prevTop = lastScrollTopRef.current;
    lastScrollTopRef.current = currentTop;
    const distanceFromBottom = el.scrollHeight - currentTop - el.clientHeight;
    const inProgrammatic = performance.now() < programmaticScrollUntilRef.current;

    if (distanceFromBottom <= 64) {
      isNearBottomRef.current = true;
      setShowScrollToBottom(false);
    } else if (!inProgrammatic && currentTop < prevTop - 4 && distanceFromBottom > 80) {
      // 仅当用户主动向上拖动滚动条/按键上翻时才解除贴底，避免流式输出增高误判
      isNearBottomRef.current = false;
      setShowScrollToBottom(true);
    }
    if (
      sessionReadyForTopLoadRef.current &&
      currentTop <= 60 &&
      sessionDetail?.has_more_messages &&
      !loadingOlderMessagesRef.current
    ) {
      void handleLoadOlderMessages();
    }
  }, [handleLoadOlderMessages, sessionDetail?.has_more_messages]);

  // 监听消息列实际高度变化（流式文字、思考面板、工具胶囊、子 Agent、表格/图片渲染）自动贴底
  useEffect(() => {
    const col = chatColumnRef.current;
    if (!col || typeof ResizeObserver === "undefined") {
      return;
    }
    const observer = new ResizeObserver(() => {
      const el = scrollRef.current;
      if (!el || !isNearBottomRef.current || isPrependingMessagesRef.current) {
        return;
      }
      if (el.scrollHeight - el.scrollTop - el.clientHeight > 1) {
        programmaticScrollUntilRef.current = performance.now() + 120;
        el.scrollTop = el.scrollHeight;
        lastScrollTopRef.current = el.scrollTop;
      }
    });
    observer.observe(col);
    return () => observer.disconnect();
  }, []);

  // 发送新消息或位于底部时自动跟滚；用户向上翻看历史或向上加载更早消息时不抢滚动条
  useEffect(() => {
    if (isPrependingMessagesRef.current) {
      return;
    }
    if (pendingUserMsg || isNearBottomRef.current) {
      scrollToBottom(false);
    }
    if (sessionDetail?.session_uid) {
      window.requestAnimationFrame(() => {
        sessionReadyForTopLoadRef.current = true;
      });
    }
  }, [pendingUserMsg, sessionDetail?.messages.length, sessionDetail?.session_uid, scrollToBottom]);

  useEffect(() => {
    if (live.status !== "idle" && isNearBottomRef.current && !isPrependingMessagesRef.current) {
      scrollToBottom(false);
    }
  }, [
    live.contentText,
    live.reasoningText,
    live.toolCalls.length,
    live.subagents,
    live.supplements.length,
    live.interrupts.length,
    live.artifacts.length,
    live.status,
    scrollToBottom,
  ]);

  // 延迟建会话（Lazy Session Creation）：仅切入本地空白草稿迎宾态，发首条消息时才落库创建会话
  const handleCreateSession = () => {
    abortRef.current?.abort();
    setMobileRailOpen(false);
    stashAndRestoreComposer(currentSessionUidRef.current, null, { resetTarget: true });
    setActiveSessionUid(null);
    setSessionDetail(null);
    setSearchParams({}, { replace: true });
    setPendingUserMsg(null);
    setLive(createInitialLiveRunState());
    setShowScrollToBottom(false);
    isNearBottomRef.current = true;
    window.requestAnimationFrame(() => composerRef.current?.focus());
  };

  const handleDeleteSession = async (uid: string) => {
    try {
      const deletingCurrent = currentSessionUidRef.current === uid;
      if (deletingCurrent) {
        abortRef.current?.abort();
      }
      await request(`/api/v1/sessions/${uid}`, { method: "DELETE" });
      const list = await loadSessions();
      if (deletingCurrent || currentSessionUidRef.current === uid) {
        const nextUid = list[0]?.session_uid || null;
        setActiveSessionUid(nextUid);
        setPendingUserMsg(null);
        setLive(createInitialLiveRunState());
        if (nextUid) {
          setSearchParams({ session: nextUid }, { replace: true });
          await loadSessionDetail(nextUid);
        } else {
          setSearchParams({}, { replace: true });
          setSessionDetail(null);
        }
      }
      message.success("已删除会话");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除会话失败");
    }
  };

  const confirmDeleteSession = (session: SessionItem) => {
    modal.confirm({
      title: "确认删除对话",
      content: `确定删除对话「${session.title || "未命名对话"}」吗？删除后将无法恢复历史消息与产物记录。`,
      okText: "确认删除",
      cancelText: "取消",
      okButtonProps: { danger: true },
      centered: true,
      onOk: () => handleDeleteSession(session.session_uid),
    });
  };

  const startRenameSession = (s: SessionItem) => {
    setEditingSessionUid(s.session_uid);
    setEditingSessionTitle(s.title || "");
  };

  const cancelRenameSession = () => {
    setEditingSessionUid(null);
    setEditingSessionTitle("");
  };

  const commitRenameSession = async (sessionUid: string) => {
    const clean = editingSessionTitle.trim();
    if (!clean) {
      message.warning("对话名称不能为空");
      return;
    }
    if (renamingSession) return;
    setRenamingSession(true);
    try {
      const updated = await request<SessionItem>(`/api/v1/sessions/${sessionUid}`, {
        method: "PUT",
        body: JSON.stringify({ title: clean }),
      });
      setSessions((prev) => prev.map((item) => (item.session_uid === sessionUid ? { ...item, title: updated.title } : item)));
      setSessionDetail((prev) => (prev && prev.session_uid === sessionUid ? { ...prev, title: updated.title } : prev));
      setEditingSessionUid(null);
      setEditingSessionTitle("");
      message.success("已更新对话名称");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "修改对话名称失败");
    } finally {
      setRenamingSession(false);
    }
  };

  const handleSelectSession = async (uid: string) => {
    if (uid === currentSessionUidRef.current) {
      setMobileRailOpen(false);
      return;
    }
    abortRef.current?.abort();
    setMobileRailOpen(false);
    stashAndRestoreComposer(currentSessionUidRef.current, uid);
    setActiveSessionUid(uid);
    setSearchParams({ session: uid });
    setPendingUserMsg(null);
    setLive(createInitialLiveRunState());
    setShowScrollToBottom(false);
    isNearBottomRef.current = true;
    try {
      const detail = await loadSessionDetail(uid);
      if (!detail || currentSessionUidRef.current !== uid) {
        return;
      }
      if (detail.active_run_uid) {
        attachRunReconnect(uid, detail.active_run_uid, 0);
      }
    } catch (err) {
      if (currentSessionUidRef.current === uid) {
        message.error(err instanceof ApiError ? err.message : "加载目标会话失败");
      }
    }
  };

  const runAgUiSubmit = async (
    text: string,
    opts?: {
      triggerType?: string;
      resumedFromRunUid?: string | null;
      attachmentsOverride?: UploadedAttachment[];
      sessionUidOverride?: string;
    },
  ) => {
    if (submittingRef.current || (live.status === "streaming" && opts?.triggerType !== "retry_continue")) {
      return;
    }
    const cleanText = text.trim();
    const attachedForTurn =
      opts?.triggerType === "retry_continue"
        ? []
        : opts?.attachmentsOverride !== undefined
          ? [...opts.attachmentsOverride]
          : [...uploadedAttachments];
    if (!cleanText && attachedForTurn.length === 0) {
      return;
    }
    const clean = cleanText || "请分析我上传的图片或附件内容。";
    submittingRef.current = true;
    restoredErrorRunUidRef.current = null;
    pendingEarlySteersRef.current = [];
    let sessionUid = opts?.sessionUidOverride || currentSessionUidRef.current;
    try {
      if (!sessionUid) {
        const created = await request<SessionItem>("/api/v1/sessions", {
          method: "POST",
          body: JSON.stringify({
            default_agent_uid: selectedAgentUid || undefined,
            team_uid: selectedTeamUid || undefined,
            title: clean.slice(0, 32),
          }),
        });
        sessionUid = created.session_uid;
        sessionComposerStashRef.current.delete(NEW_DRAFT_STASH_KEY);
        setActiveSessionUid(sessionUid);
        setSearchParams({ session: sessionUid });
        await loadSessions();
      }
    } catch (err) {
      submittingRef.current = false;
      message.error(err instanceof ApiError ? err.message : "创建会话失败");
      return;
    }

    const pinnedSubagentsForTurn =
      opts?.triggerType === "retry_continue" ? [] : [...selectedSubagentUids];

    lastUserPromptRef.current = clean;
    setDraft("");
    setComposerExpanded(false);
    setTriggerState(null);
    setTriggerDismissedKey(null);
    if (opts?.triggerType !== "retry_continue" && selectedSubagentUids.length > 0) {
      setSelectedSubagentUids([]);
    }
    if (opts?.attachmentsOverride === undefined && attachedForTurn.length > 0) {
      setUploadedAttachments([]);
    }
    isNearBottomRef.current = true;
    setShowScrollToBottom(false);
    setPendingUserMsg({ sessionUid, runUid: null, content: clean, attachments: attachedForTurn });
    setLive({
      ...createInitialLiveRunState(),
      status: "streaming",
    });

    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;

    let trackedRunUid: string | null = null;
    let lastEventId = 0;
    const prevTeamUid = selectedTeamUid;
    let streamedTools: LiveToolCall[] = [];

    try {
      await streamAgUiRun({
        payload: {
          threadId: sessionUid,
          messages: [{ id: createClientId("msg"), role: "user", content: clean }],
          forwardedProps: {
            agent_uid: selectedAgentUid || undefined,
            team_uid: selectedTeamUid || undefined,
            model_uid: selectedModelUid || undefined,
            apply_model_to_subagents: Boolean(selectedModelUid && applyModelToSubagents),
            thinking_mode: thinkingMode,
            idempotency_key: createClientId("req"),
            trigger_type: opts?.triggerType || "user_message",
            resumed_from_run_uid: opts?.resumedFromRunUid || null,
            extra_skill_uids: selectedSkillUids,
            extra_mcp_uids: selectedMcpUids,
            extra_kb_uids: selectedKbUids,
            extra_tool_uids: selectedToolUids,
            extra_subagent_uids: pinnedSubagentsForTurn,
            attachment_uids: attachedForTurn.map((a) => a.attachment_uid),
            enable_web_search: webSearchEnabled,
          },
        },
        signal: ctrl.signal,
        onRunUid: (uid) => {
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) return;
          trackedRunUid = uid;
          setPendingUserMsg((prev) => (prev ? { ...prev, runUid: uid } : prev));
          setLive((prev) => ({ ...prev, runUid: uid }));
          if (pendingEarlySteersRef.current.length > 0) {
            const earlyItems = pendingEarlySteersRef.current.splice(0);
            void (async () => {
              for (const item of earlyItems) {
                await submitContextSupplement(uid, item.text, item.attachments);
              }
            })();
          }
        },
        onEvent: (ev, evId) => {
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) return;
          if (evId) {
            lastEventId = Math.max(lastEventId, evId);
          }
          setLive((prev) => {
            const next = reduceAgUiEvent(prev, ev, evId);
            streamedTools = next.toolCalls;
            return next;
          });
        },
      });
      if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) {
        return;
      }
      const [detail] = await Promise.all([loadSessionDetail(sessionUid), loadSessions()]);
      if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) {
        return;
      }
      void refreshDirectoryIfTeamMutated(detail, streamedTools, prevTeamUid);
      setPendingUserMsg(null);
      if (!detail || !detail.active_run_uid) {
        setLive((prev) => ({
          ...prev,
          status: prev.status === "streaming" ? "completed" : prev.status,
          artifacts: [],
          interrupts: [],
        }));
      }
    } catch (err) {
      if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) {
        return;
      }
      if (pendingEarlySteersRef.current.length > 0) {
        const earlyRestored = pendingEarlySteersRef.current.splice(0);
        const restoredText = earlyRestored.map((item) => item.text).filter(Boolean).join("\n\n");
        const restoredAtts = earlyRestored.flatMap((item) => item.attachments);
        if (restoredText) {
          setDraft((prev) => (prev.trim() ? `${prev}\n\n${restoredText}` : restoredText));
        }
        if (restoredAtts.length > 0) {
          setUploadedAttachments((prev) => [...prev, ...restoredAtts]);
        }
      }
      if (trackedRunUid) {
        try {
          await reconnectRunEvents({
            runUid: trackedRunUid,
            afterSeq: lastEventId,
            signal: ctrl.signal,
            onEvent: (ev, evId) => {
              if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) return;
              setLive((prev) => {
                const next = reduceAgUiEvent(prev, ev, evId);
                streamedTools = next.toolCalls;
                return next;
              });
            },
          });
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) {
            return;
          }
          const [detail] = await Promise.all([loadSessionDetail(sessionUid), loadSessions()]);
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) {
            return;
          }
          void refreshDirectoryIfTeamMutated(detail, streamedTools, prevTeamUid);
          setPendingUserMsg(null);
          if (!detail || !detail.active_run_uid) {
            setLive((prev) => ({
              ...prev,
              status: prev.status === "streaming" ? "completed" : prev.status,
              artifacts: [],
              interrupts: [],
            }));
          }
          return;
        } catch {
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) {
            return;
          }
          // 回退到错误提示
        }
      }
      setLive((prev) => ({
        ...prev,
        status: "error",
        errorMessage: err instanceof Error ? err.message : "流式连接中断，请点击恢复或继续对话",
      }));
    } finally {
      submittingRef.current = false;
    }
  };

  const submitContextSupplement = async (
    runUid: string,
    text: string,
    attachments: UploadedAttachment[],
  ) => {
    const cleanText = text.trim();
    const clean = cleanText || (attachments.length > 0 ? "请结合我补充上传的附件内容继续处理。" : "");
    if (!clean) {
      return;
    }
    setSendingSupplement(true);
    try {
      const res = await appendRunContext(runUid, {
        message: clean,
        attachment_uids: attachments.map((a) => a.attachment_uid),
        mode: "steer",
      });
      if (res.action === "run_already_finished") {
        // 临界竞态兜底：目标 Run 刚刚结束，自动无缝开启新一轮对话
        await runAgUiSubmit(clean, { attachmentsOverride: attachments });
        return;
      }
      if (res.message_uid) {
        const msgId = res.message_uid;
        isNearBottomRef.current = true;
        setShowScrollToBottom(false);
        setLive((prev) => {
          const exists = prev.supplements.find((s) => s.messageId === msgId);
          if (exists) {
            return {
              ...prev,
              supplements: prev.supplements.map((s) =>
                s.messageId === msgId
                  ? {
                      ...s,
                      content: s.content || res.content || clean,
                      attachments: s.attachments.length > 0 ? s.attachments : res.attachments || attachments,
                      enqueueId: res.enqueue_id ?? s.enqueueId,
                    }
                  : s,
              ),
            };
          }
          return {
            ...prev,
            supplements: [
              ...prev.supplements,
              {
                messageId: msgId,
                content: res.content || clean,
                attachments: res.attachments || attachments,
                mode: res.mode || "steer",
                status: "queued",
                enqueueId: res.enqueue_id ?? null,
              },
            ],
          };
        });
      }
    } catch (err) {
      setDraft((prev) => (prev.trim() ? `${prev}\n\n${cleanText}` : cleanText));
      if (attachments.length > 0) {
        setUploadedAttachments((prev) => [...prev, ...attachments]);
      }
      message.error(err instanceof ApiError ? err.message : "补充上下文失败");
    } finally {
      setSendingSupplement(false);
    }
  };

  const handleComposerSubmit = async (text: string) => {
    if (uploadingFiles || sendingSupplement) {
      return;
    }
    const cleanText = text.trim();
    const attachedForTurn = [...uploadedAttachments];
    if (!cleanText && attachedForTurn.length === 0) {
      return;
    }
    const isRunActive = live.status === "streaming" || live.status === "waiting_resume";
    const activeRunUid = live.runUid || sessionDetail?.active_run_uid || null;
    if (isRunActive) {
      setDraft("");
      setComposerExpanded(false);
      if (attachedForTurn.length > 0) {
        setUploadedAttachments([]);
      }
      if (activeRunUid) {
        await submitContextSupplement(activeRunUid, cleanText, attachedForTurn);
      } else {
        // 首次发送响应头 X-Run-Uid 尚未返回的极短窗口内暂存，onRunUid 到达后自动刷出
        pendingEarlySteersRef.current.push({ text: cleanText, attachments: attachedForTurn });
      }
      return;
    }
    await runAgUiSubmit(text);
  };

  const handleWithdrawSupplement = async (messageId: string) => {
    const targetRunUid = live.runUid || sessionDetail?.active_run_uid || null;
    if (!targetRunUid || withdrawingMsgUid) {
      return;
    }
    setWithdrawingMsgUid(messageId);
    try {
      const res = await cancelRunContext(targetRunUid, messageId);
      if (res.cancelled) {
        setLive((prev) => ({
          ...prev,
          supplements: prev.supplements.map((s) =>
            s.messageId === messageId ? { ...s, status: "cancelled" } : s,
          ),
        }));
        setSessionDetail((prev) =>
          prev
            ? {
                ...prev,
                messages: prev.messages.filter((m) => m.message_uid !== messageId),
              }
            : prev,
        );
        if (res.content) {
          setDraft((prev) => (prev.trim() ? `${prev}\n\n${res.content}` : res.content || ""));
          window.requestAnimationFrame(() => composerRef.current?.focus());
        }
        message.info("已撤回补充内容，已放回输入框");
      } else if (res.already_injected) {
        setLive((prev) => ({
          ...prev,
          supplements: prev.supplements.map((s) =>
            s.messageId === messageId ? { ...s, status: "injected" } : s,
          ),
        }));
        message.info("该条补充已进入模型上下文，无法撤回");
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "撤回补充内容失败");
    } finally {
      setWithdrawingMsgUid(null);
    }
  };

  const handleResumeInterrupt = async (
    interruptUid: string,
    toolCallId: string | null,
    payload: Record<string, unknown>,
    status: "resolved" | "cancelled" = "resolved",
  ) => {
    const sessionUid = currentSessionUidRef.current;
    if (!sessionUid) {
      return;
    }
    const targetRunUid = live.runUid || sessionDetail?.active_run_uid || sessionDetail?.last_run_uid;
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    isNearBottomRef.current = true;
    setShowScrollToBottom(false);
    setLive((prev) => ({
      ...prev,
      status: "streaming",
      errorMessage: null,
      interrupts: prev.interrupts.filter((item) => item.interrupt_uid !== interruptUid),
    }));
    setSessionDetail((prev) =>
      prev
        ? {
            ...prev,
            pending_interrupts: prev.pending_interrupts.filter((item) => item.interrupt_uid !== interruptUid),
          }
        : prev,
    );
    try {
      await streamAgUiRun({
        payload: {
          threadId: sessionUid,
          runId: targetRunUid,
          messages: [],
          resume: [
            {
              interruptId: interruptUid,
              toolCallId,
              status,
              payload,
            },
          ],
          forwardedProps: {
            idempotency_key: createClientId("resume"),
          },
        },
        signal: ctrl.signal,
        onEvent: (ev, evId) => {
          if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) return;
          setLive((prev) => reduceAgUiEvent(prev, ev, evId));
        },
      });
      if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) {
        return;
      }
      const [detail] = await Promise.all([loadSessionDetail(sessionUid), loadSessions()]);
      if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) {
        return;
      }
      if (!detail || !detail.active_run_uid) {
        setLive((prev) => (prev.status === "streaming" ? { ...prev, status: "completed" } : prev));
      }
    } catch (err) {
      if (ctrl.signal.aborted || currentSessionUidRef.current !== sessionUid) {
        return;
      }
      const errMsg = err instanceof Error ? err.message : "提交恢复失败";
      message.error(errMsg);
      setLive((prev) => ({
        ...prev,
        status: "error",
        errorMessage: errMsg,
      }));
      void loadSessionDetail(sessionUid);
    }
  };

  const handleApproveInterrupt = async (interruptUid: string, toolCallId: string | null, approved: boolean) => {
    await handleResumeInterrupt(interruptUid, toolCallId, { approved }, "resolved");
  };

  const handleCompactSession = async () => {
    if (!currentSessionUid) {
      return;
    }
    setCompacting(true);
    try {
      const res = await request<{
        compacted: boolean;
        reason?: string;
        compaction?: { compacted_turn_count: number; saved_tokens: number } | null;
      }>(`/api/v1/sessions/${currentSessionUid}/compact`, {
        method: "POST",
        body: JSON.stringify({ keep_recent_turns: 2 }),
      });
      if (res.compacted && res.compaction) {
        message.success(
          `已压缩前 ${res.compaction.compacted_turn_count} 轮，预计节省约 ${res.compaction.saved_tokens.toLocaleString()} Token`,
        );
        setCompactionExpanded(true);
      } else {
        message.info(res.reason || "当前对话较短，暂无需压缩");
      }
      await loadSessionDetail(currentSessionUid);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "上下文压缩失败");
    } finally {
      setCompacting(false);
    }
  };

  const handleClearCompaction = async () => {
    if (!currentSessionUid) {
      return;
    }
    try {
      await request(`/api/v1/sessions/${currentSessionUid}/compact`, { method: "DELETE" });
      setCompactionExpanded(false);
      message.success("已清除压缩摘要，恢复发送完整历史上下文");
      await loadSessionDetail(currentSessionUid);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "清除压缩失败");
    }
  };

  const handleForkFromMessage = async (messageUid: string) => {
    const sourceSessionUid = currentSessionUidRef.current;
    if (!sourceSessionUid || forking || live.status === "streaming") {
      return;
    }
    setForking(true);
    try {
      const forked = await forkSession(sourceSessionUid, {
        up_to_message_uid: messageUid,
        include_target: true,
      });
      setEditingUserMsgUid(null);
      setEditingUserDraft("");
      abortRef.current?.abort();
      setActiveSessionUid(forked.session_uid);
      setSearchParams({ session: forked.session_uid });
      setPendingUserMsg(null);
      setLive(createInitialLiveRunState());
      await Promise.all([loadSessionDetail(forked.session_uid), loadSessions()]);
      message.success("已创建分支会话，原对话已完整保留");
      window.requestAnimationFrame(() => composerRef.current?.focus());
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "创建分支会话失败");
    } finally {
      setForking(false);
    }
  };

  const handleStartEditUserMessage = (msg: SessionMessageItem) => {
    if (live.status === "streaming" || forking) {
      return;
    }
    setEditingUserMsgUid(msg.message_uid);
    setEditingUserDraft(msg.content_text || "");
  };

  const handleSubmitEditResend = async (msg: SessionMessageItem) => {
    const sourceSessionUid = currentSessionUidRef.current;
    const nextText = editingUserDraft.trim();
    if (!sourceSessionUid || !nextText || forking || live.status === "streaming") {
      return;
    }
    const carriedAttachments: UploadedAttachment[] = (msg.parts_json || [])
      .filter(
        (p): p is MessagePartItem & { attachment_uid: string; content_url: string; filename: string } =>
          p.type === "attachment" && Boolean(p.attachment_uid && p.content_url && p.filename),
      )
      .map((p) => ({
        attachment_uid: p.attachment_uid,
        session_uid: null,
        message_uid: null,
        kind: p.kind === "image" ? "image" : "file",
        filename: p.filename,
        mime_type: p.mime_type || "application/octet-stream",
        size_bytes: p.size_bytes || 0,
        extracted_chars: 0,
        parse_status: p.parse_status || "parsed",
        content_url: p.content_url,
        create_time: null,
      }));
    setForking(true);
    try {
      const forked = await forkSession(sourceSessionUid, {
        up_to_message_uid: msg.message_uid,
        include_target: false,
      });
      setEditingUserMsgUid(null);
      setEditingUserDraft("");
      abortRef.current?.abort();
      setActiveSessionUid(forked.session_uid);
      setSearchParams({ session: forked.session_uid }, { replace: true });
      await Promise.all([loadSessionDetail(forked.session_uid), loadSessions()]);
      message.success("已在新分支重新发送，原对话完整保留");
      void runAgUiSubmit(nextText, {
        sessionUidOverride: forked.session_uid,
        attachmentsOverride: carriedAttachments,
      });
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "编辑重发失败");
    } finally {
      setForking(false);
    }
  };

  const handleDownloadSessionMarkdown = async () => {
    const uid = currentSessionUidRef.current;
    if (!uid || exporting) {
      return;
    }
    setExporting(true);
    try {
      const safeTitle = (sessionDetail?.title || "y-point-chat").replace(/[\\/:*?"<>|]+/g, "_").slice(0, 48);
      const qs = new URLSearchParams({
        include_reasoning: String(exportIncludeReasoning),
        include_tools: String(exportIncludeTools),
      });
      await downloadAuthenticatedUrl(`/api/v1/sessions/${uid}/export?${qs.toString()}`, `${safeTitle}_${uid.slice(-6)}.md`);
      setExportOpen(false);
      message.success("已开始下载完整对话 Markdown");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "导出对话失败");
    } finally {
      setExporting(false);
    }
  };

  const handleCopySessionMarkdown = async () => {
    const uid = currentSessionUidRef.current;
    if (!uid || exporting) {
      return;
    }
    setExporting(true);
    try {
      const md = await fetchSessionExportMarkdown(uid, {
        includeReasoning: exportIncludeReasoning,
        includeTools: exportIncludeTools,
      });
      const ok = await copyToClipboard(md);
      if (ok) {
        setExportOpen(false);
        message.success("已复制完整对话 Markdown");
      } else {
        message.warning("复制失败，请尝试下载 .md 文件");
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "获取导出内容失败");
    } finally {
      setExporting(false);
    }
  };

  const handleCancelRun = async () => {
    const uid = live.runUid || sessionDetail?.active_run_uid;
    const sessionUid = currentSessionUidRef.current;
    const uninjectedTexts = [
      ...live.supplements.filter((s) => s.status === "queued" && s.content.trim()).map((s) => s.content.trim()),
      ...pendingEarlySteersRef.current.splice(0).map((item) => item.text.trim()).filter(Boolean),
    ];
    abortRef.current?.abort();
    setPendingUserMsg(null);
    setLive((prev) => ({
      ...prev,
      status: "idle",
      supplements: prev.supplements.map((s) => (s.status === "queued" ? { ...s, status: "cancelled" } : s)),
    }));
    if (uninjectedTexts.length > 0) {
      const joined = uninjectedTexts.join("\n\n");
      setDraft((prev) => (prev.trim() ? `${prev}\n\n${joined}` : joined));
      window.requestAnimationFrame(() => composerRef.current?.focus());
    }
    if (!uid) {
      return;
    }
    try {
      await request(`/api/v1/runs/${uid}/cancel`, { method: "POST" });
      message.info(uninjectedTexts.length > 0 ? "已取消运行，未注入的补充内容已放回输入框" : "已取消当前运行");
      if (sessionUid && currentSessionUidRef.current === sessionUid) {
        await loadSessionDetail(sessionUid);
      }
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "取消失败");
    }
  };

  useEffect(() => {
    if (live.status !== "error") {
      return;
    }
    const errKey = live.runUid || "__err__";
    if (restoredErrorRunUidRef.current === errKey) {
      return;
    }
    const queued = live.supplements.filter((s) => s.status === "queued" && s.content.trim());
    if (queued.length === 0) {
      return;
    }
    restoredErrorRunUidRef.current = errKey;
    const restored = queued.map((s) => s.content.trim()).join("\n\n");
    setDraft((prev) => (prev.trim() ? `${prev}\n\n${restored}` : restored));
    setLive((prev) => ({
      ...prev,
      supplements: prev.supplements.map((s) => (s.status === "queued" ? { ...s, status: "cancelled" } : s)),
    }));
    message.info("运行异常中断，未注入的补充内容已放回输入框");
  }, [live.runUid, live.status, live.supplements, message]);

  const handleCancelRunRef = useRef(handleCancelRun);
  handleCancelRunRef.current = handleCancelRun;

  const handleOpenArtifact = (meta: ArtifactMeta) => {
    setPreviewArt(meta);
    if (isWideDesktop && !sessionRailCollapsed) {
      setSessionRailCollapsed(true);
    }
  };

  // Esc 快捷关闭分栏 Canvas / Run Inspector 或中止流式生成
  useEffect(() => {
    const onEsc = (ev: KeyboardEvent) => {
      if (ev.key !== "Escape") return;
      if (document.querySelector(".ant-modal-wrap")) return;
      if (previewArt) {
        setPreviewArt(null);
      } else if (inspectorOpen) {
        setInspectorOpen(false);
      } else if (live.status === "streaming") {
        void handleCancelRunRef.current();
      }
    };
    window.addEventListener("keydown", onEsc);
    return () => window.removeEventListener("keydown", onEsc);
  }, [inspectorOpen, live.status, previewArt]);

  const handleInternalApiLinkClick = useCallback(
    (rawPath: string) => {
      const previewMatch = /^\/api\/v1\/artifacts\/([^/?#]+)\/preview/i.exec(rawPath);
      if (previewMatch) {
        const uid = decodeURIComponent(previewMatch[1]);
        const found =
          (sessionDetail?.artifacts || []).find((a) => a.artifact_uid === uid) ||
          live.artifacts.find((a) => a.artifact_uid === uid);
        setPreviewArt(
          found || {
            artifact_uid: uid,
            run_uid: live.runUid || sessionDetail?.last_run_uid || "",
            name: uid,
            kind: "file",
            mime_type: "application/octet-stream",
            size_bytes: 0,
            state: "ready",
          },
        );
        return;
      }

      const artDlMatch = /^\/api\/v1\/artifacts\/([^/?#]+)\/download/i.exec(rawPath);
      let fallbackName = "download";
      if (artDlMatch) {
        const uid = decodeURIComponent(artDlMatch[1]);
        const found =
          (sessionDetail?.artifacts || []).find((a) => a.artifact_uid === uid) ||
          live.artifacts.find((a) => a.artifact_uid === uid);
        fallbackName = found?.name || `${uid}.bin`;
      }
      void downloadAuthenticatedUrl(rawPath, fallbackName).catch((err) => {
        message.error(err instanceof ApiError ? err.message : "下载文件失败");
      });
    },
    [live.artifacts, live.runUid, message, sessionDetail?.artifacts, sessionDetail?.last_run_uid],
  );

  const handleOpenAttachmentOutline = async (attachmentUid: string) => {
    setOutlineOpen(true);
    setOutlineLoading(true);
    try {
      const data = await fetchAttachmentOutline(attachmentUid);
      setOutlineData(data);
      const firstScanned = data.scanned_pages?.[0] || 1;
      const lastCandidate = Math.min(data.page_count || firstScanned, firstScanned + 4);
      setOcrStartPage(firstScanned);
      setOcrEndPage(Math.max(firstScanned, lastCandidate));
    } catch (err) {
      setOutlineData(null);
      message.error(err instanceof ApiError ? err.message : "加载文档目录失败");
    } finally {
      setOutlineLoading(false);
    }
  };

  const handleTriggerAttachmentOcr = async () => {
    if (!outlineData) return;
    setOcrRunning(true);
    try {
      const res = await triggerAttachmentOcr(outlineData.attachment_uid, ocrStartPage, ocrEndPage);
      setOutlineData(res.outline);
      setUploadedAttachments((prev) =>
        prev.map((a) => (a.attachment_uid === res.attachment_uid ? res.attachment : a)),
      );
      message.success(`已完成第 ${res.processed_pages.join(", ")} 页视觉 OCR 识别`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "OCR 识别失败");
    } finally {
      setOcrRunning(false);
    }
  };

  const handleFeedbackSaved = useCallback((messageUid: string, feedback: MessageFeedback | null) => {
    setSessionDetail((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        messages: prev.messages.map((m) => (m.message_uid === messageUid ? { ...m, feedback } : m)),
      };
    });
  }, []);

  const handleToggleSpeak = useCallback(
    (msg: SessionMessageItem) => {
      if (typeof window === "undefined" || !("speechSynthesis" in window)) {
        message.warning("当前浏览器暂不支持语音朗读");
        return;
      }
      const synth = window.speechSynthesis;
      if (speakingMessageUid === msg.message_uid) {
        synth.cancel();
        setSpeakingMessageUid(null);
        return;
      }
      const clean = stripMarkdownForSpeech(sanitizeAssistantMarkdown(msg.content_text || ""));
      if (!clean) {
        message.info("当前回复没有可朗读的文本内容");
        return;
      }
      synth.cancel();
      const utterance = new SpeechSynthesisUtterance(clean);
      utterance.lang = "zh-CN";
      utterance.onend = () => setSpeakingMessageUid((cur) => (cur === msg.message_uid ? null : cur));
      utterance.onerror = () => setSpeakingMessageUid((cur) => (cur === msg.message_uid ? null : cur));
      setSpeakingMessageUid(msg.message_uid);
      synth.speak(utterance);
    },
    [message, speakingMessageUid],
  );

  const handleQuoteReply = useCallback((msg: SessionMessageItem) => {
    const compact = (msg.content_text || "").replace(/\s+/g, " ").trim();
    if (!compact) return;
    const excerpt = compact.length > 160 ? `${compact.slice(0, 160)}...` : compact;
    const quoteBlock = `> ${excerpt}\n\n`;
    setDraft((prev) => (prev.trim() ? `${quoteBlock}${prev}` : quoteBlock));
    window.setTimeout(() => composerRef.current?.focus(), 0);
  }, []);

  const openRunInspector = useCallback(
    async (explicitRunUid?: string | null) => {
      const targetUid = explicitRunUid || live.runUid || sessionDetail?.active_run_uid || sessionDetail?.last_run_uid || null;
      setInspectorOpen(true);
      setInspectorRunUid(targetUid);
      if (!targetUid) {
        setInspectorTree(null);
        return;
      }
      setInspectorLoading(true);
      try {
        const tree = await request<RunTreeDetail>(`/api/v1/runs/${targetUid}/tree`);
        setInspectorTree(tree);
      } catch (err) {
        setInspectorTree(null);
        message.error(err instanceof ApiError ? err.message : "加载运行轨迹失败");
      } finally {
        setInspectorLoading(false);
      }
    },
    [live.runUid, message, sessionDetail?.active_run_uid, sessionDetail?.last_run_uid],
  );

  const handleUploadFiles = async (files: File[] | FileList | null) => {
    const list = files ? Array.from(files) : [];
    if (!list.length) return;
    setPlusMenuOpen(false);
    setUploadingFiles(true);
    let okCount = 0;
    try {
      for (const f of list) {
        try {
          const uploaded = await uploadAttachment(f, currentSessionUid);
          setUploadedAttachments((prev) => [...prev, uploaded]);
          okCount += 1;
        } catch (err) {
          message.error(err instanceof ApiError ? `${f.name}: ${err.message}` : `上传 ${f.name} 失败`);
        }
      }
      if (okCount > 0) {
        message.success(okCount === 1 ? `已上传「${list[0].name}」` : `已成功上传 ${okCount} 个文件`);
      }
    } finally {
      setUploadingFiles(false);
    }
  };

  const handleRemoveAttachment = async (attUid: string) => {
    setUploadedAttachments((prev) => prev.filter((x) => x.attachment_uid !== attUid));
    try {
      await request(`/api/v1/attachments/${attUid}`, { method: "DELETE" });
    } catch {
      // 忽略清理异常
    }
  };

  const toggleSelection = (list: string[], uid: string, setter: (next: string[]) => void) => {
    if (list.includes(uid)) {
      setter(list.filter((id) => id !== uid));
    } else {
      setter([...list, uid]);
    }
  };

  const rootPlan = live.runUid ? live.plans[live.runUid] : undefined;
  const hasPersistedLiveAssistant = Boolean(
    live.runUid &&
      (sessionDetail?.messages || []).some(
        (m) => m.role === "assistant" && (m.run_uid === live.runUid || m.root_run_uid === live.runUid),
      ),
  );
  const hasPersistedLiveUser = Boolean(
    pendingUserMsg &&
      pendingUserMsg.sessionUid === currentSessionUid &&
      (sessionDetail?.messages || []).some(
        (m) =>
          m.role === "user" &&
          ((pendingUserMsg.runUid && m.run_uid === pendingUserMsg.runUid) ||
            (m.content_text === pendingUserMsg.content && live.status === "completed")),
      ),
  );
  const showPendingUserMsg = Boolean(
    pendingUserMsg && pendingUserMsg.sessionUid === currentSessionUid && !hasPersistedLiveUser,
  );
  const activeInterrupts = live.interrupts.length
    ? live.interrupts
    : sessionDetail?.pending_interrupts || [];
  const hasPendingUserInputInterrupt = activeInterrupts.some((intr) => intr.kind === "user_input");
  const visibleArtifacts = useMemo(() => {
    const base = sessionDetail?.artifacts || [];
    if (!live.artifacts.length) {
      return base;
    }
    const merged: ArtifactMeta[] = base.map((item) => ({ ...item }));
    const indexByUid = new Map<string, number>();
    merged.forEach((item, idx) => indexByUid.set(item.artifact_uid, idx));
    for (const art of live.artifacts) {
      const existingIdx = indexByUid.get(art.artifact_uid);
      if (existingIdx !== undefined) {
        merged[existingIdx] = { ...merged[existingIdx], ...art };
      } else {
        indexByUid.set(art.artifact_uid, merged.length);
        merged.push(art);
      }
    }
    return merged;
  }, [live.artifacts, sessionDetail?.artifacts]);
  const { turnArtifactsByMessageUid, unmatchedSessionArtifacts } = useMemo(() => {
    const byMsg = new Map<string, ArtifactMeta[]>();
    const unmatched: ArtifactMeta[] = [];
    const assistantMsgs = (sessionDetail?.messages || []).filter((m) => m.role === "assistant");
    const validMsgUids = new Set<string>();
    const lastMsgByRunUid = new Map<string, string>();
    for (const m of assistantMsgs) {
      validMsgUids.add(m.message_uid);
      if (m.run_uid) {
        lastMsgByRunUid.set(m.run_uid, m.message_uid);
      }
      if (m.root_run_uid) {
        lastMsgByRunUid.set(m.root_run_uid, m.message_uid);
      }
    }
    const renderedInLiveBubble = new Set<string>(
      live.status !== "idle" && !hasPersistedLiveAssistant ? live.artifacts.map((a) => a.artifact_uid) : [],
    );
    for (const art of visibleArtifacts) {
      let targetMsgUid: string | undefined;
      if (art.message_uid && validMsgUids.has(art.message_uid)) {
        targetMsgUid = art.message_uid;
      } else if (art.root_run_uid && lastMsgByRunUid.has(art.root_run_uid)) {
        targetMsgUid = lastMsgByRunUid.get(art.root_run_uid);
      } else if (art.run_uid && lastMsgByRunUid.has(art.run_uid)) {
        targetMsgUid = lastMsgByRunUid.get(art.run_uid);
      }
      if (targetMsgUid) {
        const list = byMsg.get(targetMsgUid);
        if (list) {
          list.push(art);
        } else {
          byMsg.set(targetMsgUid, [art]);
        }
      } else if (!renderedInLiveBubble.has(art.artifact_uid)) {
        unmatched.push(art);
      }
    }
    return { turnArtifactsByMessageUid: byMsg, unmatchedSessionArtifacts: unmatched };
  }, [hasPersistedLiveAssistant, live.artifacts, live.status, sessionDetail?.messages, visibleArtifacts]);
  const liveSupplementMap = useMemo(
    () => new Map(live.supplements.map((s) => [s.messageId, s])),
    [live.supplements],
  );
  const persistedMessageIds = useMemo(
    () => new Set((sessionDetail?.messages || []).map((m) => m.message_uid)),
    [sessionDetail?.messages],
  );
  const unpersistedLiveSupplements = useMemo(
    () => live.supplements.filter((s) => s.status !== "cancelled" && !persistedMessageIds.has(s.messageId)),
    [live.supplements, persistedMessageIds],
  );
  const activeSteerRunUid = live.runUid || sessionDetail?.active_run_uid || null;
  const isRunAcceptingSupplements = live.status === "streaming" || live.status === "waiting_resume";

  const filteredSessions = sessionAgentFilter
    ? sessions.filter((s) => s.default_agent_uid === sessionAgentFilter)
    : sessions;

  const sessionMetrics = sessionDetail?.metrics || {
    turn_count: 0,
    total_duration_ms: 0,
    total_input_tokens: 0,
    total_output_tokens: 0,
    total_tokens: 0,
  };

  const handleSwitchSessionAgent = async (newAgentUid: string) => {
    setSelectedAgentUid(newAgentUid);
    if (currentSessionUid) {
      try {
        await request(`/api/v1/sessions/${currentSessionUid}`, {
          method: "PUT",
          body: JSON.stringify({ default_agent_uid: newAgentUid }),
        });
        await loadSessions();
      } catch (err) {
        message.error(err instanceof ApiError ? err.message : "切换会话归属 Agent 失败");
      }
    }
  };

  const refreshTeamsList = useCallback(async () => {
    try {
      const res = await fetchAgentTeams({ page_size: 100 });
      const enabled = (res.items || []).filter((t) => t.is_enabled);
      setTeams(enabled);
      return enabled;
    } catch {
      return teams;
    }
  }, [teams]);

  const handleSwitchSessionTeam = async (newTeamUid: string | null) => {
    const cleanUid = newTeamUid || null;
    setSelectedTeamUid(cleanUid);
    let targetTeam = cleanUid ? teams.find((t) => t.team_uid === cleanUid) : undefined;
    if (cleanUid && !targetTeam) {
      const refreshed = await refreshTeamsList();
      targetTeam = refreshed.find((t) => t.team_uid === cleanUid);
    }
    if (targetTeam) {
      setSelectedAgentUid(targetTeam.coordinator_agent_uid);
    }
    if (currentSessionUid) {
      try {
        await request(`/api/v1/sessions/${currentSessionUid}`, {
          method: "PUT",
          body: JSON.stringify({ team_uid: cleanUid }),
        });
        await Promise.all([loadSessions(), loadSessionDetail(currentSessionUid)]);
        message.success(targetTeam ? `已切换至智能体团队「${targetTeam.name}」` : "已切换回单兵 Agent 模式");
      } catch (err) {
        message.error(err instanceof ApiError ? err.message : "切换智能体团队失败");
      }
    } else if (targetTeam) {
      message.success(`已选定智能体团队「${targetTeam.name}」，发送消息即可协作`);
    }
  };

  const activeTeam = useMemo(
    () => (selectedTeamUid ? teams.find((t) => t.team_uid === selectedTeamUid) || null : null),
    [selectedTeamUid, teams],
  );

  const hasComposerChips =
    uploadedAttachments.length > 0 ||
    uploadingFiles ||
    selectedSubagentUids.length > 0 ||
    selectedSkillUids.length > 0 ||
    selectedMcpUids.length > 0 ||
    selectedKbUids.length > 0 ||
    selectedToolUids.length > 0;

  const currentTriggerKey = triggerState ? `${triggerState.kind}:${triggerState.start}:${triggerState.query}` : null;
  const isTriggerOpen = Boolean(triggerState && currentTriggerKey && triggerDismissedKey !== currentTriggerKey);

  const filteredMentionItems = useMemo(() => {
    if (!triggerState || triggerState.kind !== "mention") return [];
    const q = triggerState.query.trim().toLowerCase();
    if (!q) return mentionableAgents;
    return mentionableAgents.filter((a) => {
      const caps = a.capabilities_summary || { tools: [], skills: [], knowledge_bases: [] };
      const text = [
        a.name,
        a.code,
        a.delegation_description || "",
        ...(a.tags || []),
        ...(caps.tools || []),
        ...(caps.skills || []),
        ...(caps.knowledge_bases || []),
      ]
        .join(" ")
        .toLowerCase();
      return text.includes(q);
    });
  }, [mentionableAgents, triggerState]);

  const filteredSlashItems = useMemo<SlashMenuEntry[]>(() => {
    if (!triggerState || triggerState.kind !== "slash") return [];
    const q = triggerState.query.trim().toLowerCase();
    const matchedTemplates = promptTemplates
      .filter((t) => t.is_enabled)
      .filter((t) => !q || `${t.command} ${t.name} ${t.description} ${t.category}`.toLowerCase().includes(q))
      .map<SlashMenuEntry>((template) => ({ kind: "template", template }));
    const matchedSkills = skills
      .filter((s) => s.is_enabled)
      .filter((s) => !q || `${s.code} ${s.name} ${s.description || ""}`.toLowerCase().includes(q))
      .map<SlashMenuEntry>((skill) => ({
        kind: "skill",
        skill,
        isSelected: selectedSkillUids.includes(skill.skill_uid),
      }));
    return [...matchedTemplates, ...matchedSkills];
  }, [promptTemplates, selectedSkillUids, skills, triggerState]);

  const activeTriggerCount =
    !isTriggerOpen || !triggerState
      ? 0
      : triggerState.kind === "mention"
        ? filteredMentionItems.length
        : filteredSlashItems.length;

  useEffect(() => {
    if (triggerActiveIndex >= activeTriggerCount && activeTriggerCount > 0) {
      setTriggerActiveIndex(0);
    }
  }, [activeTriggerCount, triggerActiveIndex]);

  const getComposerTextarea = useCallback((): HTMLTextAreaElement | null => {
    const refObj = composerRef.current as unknown as {
      resizableTextArea?: { textArea?: HTMLTextAreaElement | null };
    } | null;
    return refObj?.resizableTextArea?.textArea || null;
  }, []);

  const syncTriggerFromValue = useCallback((text: string, caret: number) => {
    const detected = detectComposerTrigger(text, caret);
    setTriggerState((prev) => {
      const prevKey = prev ? `${prev.kind}:${prev.start}:${prev.query}` : null;
      const nextKey = detected ? `${detected.kind}:${detected.start}:${detected.query}` : null;
      if (prevKey !== nextKey) {
        setTriggerActiveIndex(0);
        if (!detected) {
          setTriggerDismissedKey(null);
        }
      }
      return detected;
    });
  }, []);

  const handleSelectMentionAgent = useCallback(
    (agent: MentionableAgentItem) => {
      setSelectedSubagentUids((prev) => (prev.includes(agent.agent_uid) ? prev : [...prev, agent.agent_uid]));
      const activeTrigger = triggerState;
      setTriggerState(null);
      setTriggerDismissedKey(null);
      if (activeTrigger && activeTrigger.kind === "mention") {
        const mentionToken = `@${agent.name} `;
        const nextText = `${draft.slice(0, activeTrigger.start)}${mentionToken}${draft.slice(activeTrigger.end)}`;
        const nextCaret = activeTrigger.start + mentionToken.length;
        setDraft(nextText);
        window.requestAnimationFrame(() => {
          const ta = getComposerTextarea();
          if (ta) {
            ta.focus();
            ta.setSelectionRange(nextCaret, nextCaret);
          }
        });
      } else {
        window.requestAnimationFrame(() => composerRef.current?.focus());
      }
    },
    [draft, getComposerTextarea, triggerState],
  );

  const handleSelectSlashSkill = useCallback(
    (skill: SkillSummaryItem) => {
      const alreadyMounted = selectedSkillUids.includes(skill.skill_uid);
      setSelectedSkillUids((prev) =>
        alreadyMounted ? prev.filter((id) => id !== skill.skill_uid) : [...prev, skill.skill_uid],
      );
      const activeTrigger = triggerState;
      setTriggerState(null);
      setTriggerDismissedKey(null);
      message.success(alreadyMounted ? `已取消挂载技能「${skill.name}」` : `已挂载技能「${skill.name}」`);
      if (activeTrigger && activeTrigger.kind === "slash") {
        const nextText = `${draft.slice(0, activeTrigger.start)}${draft.slice(activeTrigger.end)}`;
        setDraft(nextText);
        window.requestAnimationFrame(() => {
          const ta = getComposerTextarea();
          if (ta) {
            ta.focus();
            ta.setSelectionRange(activeTrigger.start, activeTrigger.start);
          }
        });
      } else {
        window.requestAnimationFrame(() => composerRef.current?.focus());
      }
    },
    [draft, getComposerTextarea, message, selectedSkillUids, triggerState],
  );

  const handleApplyPromptTemplate = useCallback(
    (tpl: PromptTemplateItem) => {
      const tplContent = tpl.content || "";
      const activeTrigger = triggerState;
      let prefix = "";
      let nextContent = tplContent;
      if (activeTrigger && activeTrigger.kind === "slash") {
        prefix = draft.slice(0, activeTrigger.start);
        const suffix = draft.slice(activeTrigger.end);
        nextContent = `${prefix}${tplContent}${suffix}`;
      } else if (draft.trim()) {
        prefix = `${draft.trimEnd()}\n\n`;
        nextContent = `${prefix}${tplContent}`;
      }
      setDraft(nextContent);
      setComposerExpanded(true);
      setTriggerState(null);
      setTriggerDismissedKey(null);

      if (tpl.default_subagent_uids?.length) {
        const validUids = tpl.default_subagent_uids.filter((uid) =>
          mentionableAgents.some((a) => a.agent_uid === uid),
        );
        if (validUids.length > 0) {
          setSelectedSubagentUids((prev) => Array.from(new Set([...prev, ...validUids])));
        }
      }
      if (tpl.default_thinking_mode) {
        setThinkingMode(tpl.default_thinking_mode);
      }

      setPromptTemplates((prev) =>
        prev.map((item) =>
          item.template_uid === tpl.template_uid ? { ...item, usage_count: item.usage_count + 1 } : item,
        ),
      );
      void trackPromptTemplateUse(tpl.template_uid).catch(() => undefined);

      window.requestAnimationFrame(() => {
        const ta = getComposerTextarea();
        if (!ta) return;
        ta.focus();
        const placeholderMatch = /\{\{[^}]+\}\}/.exec(tplContent);
        if (placeholderMatch && placeholderMatch.index !== undefined) {
          const startPos = prefix.length + placeholderMatch.index;
          ta.setSelectionRange(startPos, startPos + placeholderMatch[0].length);
          ta.scrollTop = ta.scrollHeight;
        } else {
          const endPos = prefix.length + tplContent.length;
          ta.setSelectionRange(endPos, endPos);
          ta.scrollTop = ta.scrollHeight;
        }
      });
    },
    [draft, getComposerTextarea, mentionableAgents, triggerState],
  );

  const switchPlusSubTab = (tab: "skills" | "mcp" | "kb" | "tools" | null) => {
    setPlusSubTab((cur) => {
      if (cur !== tab) {
        setPlusSideSearch("");
      }
      return tab;
    });
  };

  const normalizedPlusSearch = plusSideSearch.trim().toLowerCase();
  const filteredPlusSkills = useMemo(() => {
    if (!normalizedPlusSearch) return skills;
    return skills.filter((s) =>
      `${s.name} ${s.code} ${s.description || ""}`.toLowerCase().includes(normalizedPlusSearch),
    );
  }, [normalizedPlusSearch, skills]);

  const filteredPlusMcps = useMemo(() => {
    if (!normalizedPlusSearch) return mcpServers;
    return mcpServers.filter((m) =>
      `${m.name} ${m.code} ${m.transport_type || ""}`.toLowerCase().includes(normalizedPlusSearch),
    );
  }, [mcpServers, normalizedPlusSearch]);

  const filteredPlusKbs = useMemo(() => {
    if (!normalizedPlusSearch) return kbs;
    return kbs.filter((k) =>
      `${k.name} ${k.code} ${k.description || ""}`.toLowerCase().includes(normalizedPlusSearch),
    );
  }, [kbs, normalizedPlusSearch]);

  const filteredPlusTools = useMemo(() => {
    if (!normalizedPlusSearch) return customTools;
    return customTools.filter((t) =>
      `${t.name} ${t.code} ${t.description || ""} ${t.execution_type || ""} ${(t.tags_json || []).join(" ")}`
        .toLowerCase()
        .includes(normalizedPlusSearch),
    );
  }, [customTools, normalizedPlusSearch]);

  const plusPopoverContent = (
    <div className="yp-plus-menu">
      <div className="yp-plus-menu-main">
        <button
          type="button"
          className="yp-plus-menu-item"
          onMouseEnter={() => switchPlusSubTab(null)}
          onClick={() => {
            fileInputRef.current?.click();
          }}
        >
          <Space size={10}>
            <Paperclip size={15} />
            <div>
              <div className="yp-plus-menu-title">上传附件</div>
              <div className="yp-plus-menu-desc">PDF / DOCX / Markdown / 代码</div>
            </div>
          </Space>
        </button>

        <button
          type="button"
          className="yp-plus-menu-item"
          onMouseEnter={() => switchPlusSubTab(null)}
          onClick={() => {
            imageInputRef.current?.click();
          }}
        >
          <Space size={10}>
            <ImageIcon size={15} />
            <div>
              <div className="yp-plus-menu-title">上传图片</div>
              <div className="yp-plus-menu-desc">截图 / 架构图多模态理解</div>
            </div>
          </Space>
        </button>

        <button
          type="button"
          className={`yp-plus-menu-item${plusSubTab === "skills" ? " active" : ""}`}
          onMouseEnter={() => switchPlusSubTab("skills")}
          onClick={() => switchPlusSubTab(plusSubTab === "skills" ? null : "skills")}
        >
          <Space size={10}>
            <Sparkles size={15} />
            <div>
              <div className="yp-plus-menu-title">技能 Skills</div>
              <div className="yp-plus-menu-desc">
                {selectedSkillUids.length ? `已选 ${selectedSkillUids.length} 项` : `可选 ${skills.length} 个已注册技能`}
              </div>
            </div>
          </Space>
          <ChevronRight size={14} />
        </button>

        <button
          type="button"
          className={`yp-plus-menu-item${plusSubTab === "mcp" ? " active" : ""}`}
          onMouseEnter={() => switchPlusSubTab("mcp")}
          onClick={() => switchPlusSubTab(plusSubTab === "mcp" ? null : "mcp")}
        >
          <Space size={10}>
            <Plug size={15} />
            <div>
              <div className="yp-plus-menu-title">连接器 MCP</div>
              <div className="yp-plus-menu-desc">
                {selectedMcpUids.length ? `已选 ${selectedMcpUids.length} 项` : `可选 ${mcpServers.length} 个 MCP 服务`}
              </div>
            </div>
          </Space>
          <ChevronRight size={14} />
        </button>

        <button
          type="button"
          className={`yp-plus-menu-item${plusSubTab === "kb" ? " active" : ""}`}
          onMouseEnter={() => switchPlusSubTab("kb")}
          onClick={() => switchPlusSubTab(plusSubTab === "kb" ? null : "kb")}
        >
          <Space size={10}>
            <Database size={15} />
            <div>
              <div className="yp-plus-menu-title">知识库 RAG</div>
              <div className="yp-plus-menu-desc">
                {selectedKbUids.length ? `已选 ${selectedKbUids.length} 项` : `可选 ${kbs.length} 个知识库`}
              </div>
            </div>
          </Space>
          <ChevronRight size={14} />
        </button>

        <button
          type="button"
          className={`yp-plus-menu-item${plusSubTab === "tools" ? " active" : ""}`}
          onMouseEnter={() => switchPlusSubTab("tools")}
          onClick={() => switchPlusSubTab(plusSubTab === "tools" ? null : "tools")}
        >
          <Space size={10}>
            <Wrench size={15} />
            <div>
              <div className="yp-plus-menu-title">自定义工具 Tools</div>
              <div className="yp-plus-menu-desc">
                {selectedToolUids.length ? `已选 ${selectedToolUids.length} 项` : `可选 ${customTools.length} 个脚本 / HTTP 工具`}
              </div>
            </div>
          </Space>
          <ChevronRight size={14} />
        </button>
      </div>

      {plusSubTab ? (
        <div className="yp-plus-menu-side">
          <div className="yp-plus-side-title">
            <span>
              {plusSubTab === "skills"
                ? "技能 Skills"
                : plusSubTab === "mcp"
                  ? "连接器 MCP"
                  : plusSubTab === "kb"
                    ? "知识库 RAG"
                    : "自定义工具 Tools"}
            </span>
            <span className="yp-mono">
              {plusSubTab === "skills"
                ? `${selectedSkillUids.length}/${normalizedPlusSearch ? filteredPlusSkills.length : skills.length}`
                : plusSubTab === "mcp"
                  ? `${selectedMcpUids.length}/${normalizedPlusSearch ? filteredPlusMcps.length : mcpServers.length}`
                  : plusSubTab === "kb"
                    ? `${selectedKbUids.length}/${normalizedPlusSearch ? filteredPlusKbs.length : kbs.length}`
                    : `${selectedToolUids.length}/${normalizedPlusSearch ? filteredPlusTools.length : customTools.length}`}
            </span>
          </div>
          <div className="yp-plus-side-search">
            <Input
              size="small"
              allowClear
              prefix={<Search size={12} style={{ color: "var(--yp-color-text-muted)" }} />}
              suffix={plusSideSearching ? <Spin size="small" /> : null}
              placeholder={
                plusSubTab === "skills"
                  ? "搜索技能名称 / 编码"
                  : plusSubTab === "mcp"
                    ? "搜索 MCP 名称 / 编码"
                    : plusSubTab === "kb"
                      ? "搜索知识库名称 / 编码"
                      : "搜索工具名称 / 编码 / 标签"
              }
              value={plusSideSearch}
              onChange={(e) => setPlusSideSearch(e.target.value)}
            />
          </div>
          <div className="yp-plus-side-list">
            {plusSubTab === "skills" ? (
              filteredPlusSkills.length === 0 ? (
                <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  {normalizedPlusSearch ? "无匹配技能" : "暂无已启用技能"}
                </span>
              ) : (
                filteredPlusSkills.map((s) => (
                  <Checkbox
                    key={s.skill_uid}
                    checked={selectedSkillUids.includes(s.skill_uid)}
                    onChange={() => toggleSelection(selectedSkillUids, s.skill_uid, setSelectedSkillUids)}
                  >
                    <span style={{ fontSize: 12 }}>{s.name}</span>
                  </Checkbox>
                ))
              )
            ) : plusSubTab === "mcp" ? (
              filteredPlusMcps.length === 0 ? (
                <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  {normalizedPlusSearch ? "无匹配 MCP 连接器" : "暂无已启用 MCP 连接器"}
                </span>
              ) : (
                filteredPlusMcps.map((m) => (
                  <Checkbox
                    key={m.mcp_uid}
                    checked={selectedMcpUids.includes(m.mcp_uid)}
                    onChange={() => toggleSelection(selectedMcpUids, m.mcp_uid, setSelectedMcpUids)}
                  >
                    <span style={{ fontSize: 12 }}>{m.name}</span>
                  </Checkbox>
                ))
              )
            ) : plusSubTab === "kb" ? (
              filteredPlusKbs.length === 0 ? (
                <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  {normalizedPlusSearch ? "无匹配知识库" : "暂无已启用知识库"}
                </span>
              ) : (
                filteredPlusKbs.map((k) => (
                  <Checkbox
                    key={k.kb_uid}
                    checked={selectedKbUids.includes(k.kb_uid)}
                    onChange={() => toggleSelection(selectedKbUids, k.kb_uid, setSelectedKbUids)}
                  >
                    <span style={{ fontSize: 12 }}>{k.name}</span>
                  </Checkbox>
                ))
              )
            ) : filteredPlusTools.length === 0 ? (
              <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                {normalizedPlusSearch ? "无匹配自定义工具" : "暂无已启用自定义工具"}
              </span>
            ) : (
              filteredPlusTools.map((t) => (
                <Checkbox
                  key={t.tool_uid}
                  checked={selectedToolUids.includes(t.tool_uid)}
                  onChange={() => toggleSelection(selectedToolUids, t.tool_uid, setSelectedToolUids)}
                >
                  <span style={{ fontSize: 12 }}>
                    {t.name}{" "}
                    <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                      [{t.execution_type === "python_script" ? "py" : t.execution_type === "shell_script" ? "sh" : "http"}]
                    </span>
                  </span>
                </Checkbox>
              ))
            )}
          </div>
        </div>
      ) : null}
    </div>
  );

  const sessionRailInner = (
    <>
      <div className="yp-session-rail-top">
        <button type="button" className="yp-new-chat-btn" onClick={handleCreateSession}>
          <Plus size={15} />
          <span>新对话</span>
        </button>
        <div className="yp-session-search-row">
          <Input.Search
            allowClear
            size="small"
            placeholder="搜索对话标题"
            style={{ flex: 1, minWidth: 0 }}
            value={sessionSearch}
            onChange={(e) => {
              const v = e.target.value;
              setSessionSearch(v);
              if (!v.trim() && appliedSessionSearchRef.current) {
                appliedSessionSearchRef.current = "";
                void loadSessions({ page: 1, agentUid: sessionAgentFilterRef.current, q: "" });
              }
            }}
            onSearch={(v) => {
              const clean = v.trim();
              appliedSessionSearchRef.current = clean;
              void loadSessions({ page: 1, agentUid: sessionAgentFilterRef.current, q: clean });
            }}
          />
          <Popover
            trigger="click"
            placement="bottomRight"
            open={agentFilterOpen}
            onOpenChange={setAgentFilterOpen}
            content={
              <div style={{ width: 224, display: "flex", flexDirection: "column", gap: 8 }}>
                <div style={{ fontSize: 12, fontWeight: 500, color: "var(--yp-color-text-secondary)" }}>按归属 Agent 筛选</div>
                <Select
                  allowClear
                  showSearch
                  size="small"
                  style={{ width: "100%" }}
                  placeholder="全部 Agent"
                  optionFilterProp="label"
                  filterOption={(input, option) =>
                    (option?.searchText || "").includes(input.trim().toLowerCase())
                  }
                  value={sessionAgentFilter}
                  onChange={(val) => {
                    setSessionAgentFilter(val);
                    sessionAgentFilterRef.current = val;
                    setAgentFilterOpen(false);
                    void loadSessions({ page: 1, agentUid: val, q: appliedSessionSearchRef.current });
                  }}
                  options={agents.map((a) => ({
                    value: a.agent_uid,
                    label: a.is_default ? `${a.name}（默认）` : a.name,
                    searchText: `${a.name} ${a.code} ${a.is_default ? "默认" : ""}`.toLowerCase(),
                  }))}
                />
              </div>
            }
          >
            <Tooltip title={sessionAgentFilter ? "已按 Agent 筛选（点击修改）" : "按归属 Agent 筛选"}>
              <button
                type="button"
                className={`yp-filter-icon-btn${sessionAgentFilter ? " is-active" : ""}`}
                aria-label="按归属 Agent 筛选"
              >
                <Filter size={13} />
                {sessionAgentFilter ? <span className="yp-filter-active-dot" aria-hidden="true" /> : null}
              </button>
            </Tooltip>
          </Popover>
        </div>
      </div>
      <div className="yp-session-list" onScroll={handleSessionListScroll}>
        {filteredSessions.length === 0 ? (
          <Empty description="暂无会话" image={Empty.PRESENTED_IMAGE_SIMPLE} style={{ marginTop: 48 }} />
        ) : (
          filteredSessions.map((s, idx) => {
            const isEditing = editingSessionUid === s.session_uid;
            const groupLabel = getSessionTimeGroup(s.update_time);
            const prevGroupLabel = idx > 0 ? getSessionTimeGroup(filteredSessions[idx - 1].update_time) : null;
            const showGroupHeader = groupLabel !== prevGroupLabel;
            return (
              <Fragment key={s.session_uid}>
                {showGroupHeader ? <div className="yp-session-group-label">{groupLabel}</div> : null}
                <div
                  ref={s.session_uid === currentSessionUid ? activeSessionItemRef : undefined}
                  className={`yp-session-item${s.session_uid === currentSessionUid ? " active" : ""}`}
                  onClick={() => {
                    if (!isEditing) {
                      handleSelectSession(s.session_uid);
                    }
                  }}
                >
                  <div className="yp-session-item-head">
                    <div style={{ display: "flex", alignItems: "center", gap: 4, minWidth: 0, flex: 1 }}>
                      <Tooltip
                        title={s.team_name ? `智能体团队：${s.team_name}` : s.default_agent_name}
                        placement="topLeft"
                        mouseEnterDelay={0.25}
                      >
                        <span className={`yp-session-agent-badge${s.default_agent_is_default && !s.team_name ? " is-default" : ""}`}>
                          {s.team_name ? <UsersRound size={11} /> : <Bot size={11} />}
                          <span className="yp-session-agent-badge-text">{s.team_name || s.default_agent_name}</span>
                        </span>
                      </Tooltip>
                      {(() => {
                        const isCur = s.session_uid === currentSessionUid;
                        const isWaiting = isCur
                          ? activeInterrupts.length > 0 || live.status === "waiting_resume"
                          : Boolean(s.has_pending_interrupt) || s.active_run_state === "waiting_resume";
                        const isRunning =
                          !isWaiting && (isCur ? live.status === "streaming" : Boolean(s.active_run_uid));
                        if (isWaiting) {
                          return <span className="yp-session-live-pill is-waiting">待确认</span>;
                        }
                        if (isRunning) {
                          return (
                            <span className="yp-session-live-pill is-running">
                              <span className="yp-session-live-dot" aria-hidden="true" />
                              <span>生成中</span>
                            </span>
                          );
                        }
                        return null;
                      })()}
                    </div>
                    <div className="yp-session-item-actions" onClick={(ev) => ev.stopPropagation()}>
                      <Tooltip title="编辑对话名称">
                        <Button
                          type="text"
                          size="small"
                          aria-label="编辑对话名称"
                          icon={<Pencil size={12} />}
                          onClick={() => startRenameSession(s)}
                        />
                      </Tooltip>
                      <Tooltip title="删除会话">
                        <Button
                          type="text"
                          size="small"
                          aria-label="删除会话"
                          icon={<Trash2 size={12} />}
                          onClick={() => confirmDeleteSession(s)}
                        />
                      </Tooltip>
                    </div>
                  </div>

                  {isEditing ? (
                    <div className="yp-session-edit-row" onClick={(ev) => ev.stopPropagation()}>
                      <Input
                        size="small"
                        autoFocus
                        maxLength={120}
                        value={editingSessionTitle}
                        disabled={renamingSession}
                        onChange={(e) => setEditingSessionTitle(e.target.value)}
                        onPressEnter={() => commitRenameSession(s.session_uid)}
                        onKeyDown={(e) => {
                          if (e.key === "Escape") {
                            e.stopPropagation();
                            cancelRenameSession();
                          }
                        }}
                      />
                      <Tooltip title="保存">
                        <Button
                          type="text"
                          size="small"
                          aria-label="保存对话名称"
                          loading={renamingSession}
                          icon={<Check size={13} />}
                          onClick={() => commitRenameSession(s.session_uid)}
                        />
                      </Tooltip>
                      <Tooltip title="取消">
                        <Button
                          type="text"
                          size="small"
                          aria-label="取消编辑"
                          disabled={renamingSession}
                          icon={<X size={13} />}
                          onClick={cancelRenameSession}
                        />
                      </Tooltip>
                    </div>
                  ) : (
                    <div
                      className="yp-session-title"
                      title={s.title || "未命名对话"}
                      onDoubleClick={(ev) => {
                        ev.stopPropagation();
                        startRenameSession(s);
                      }}
                    >
                      {s.title || "未命名对话"}
                    </div>
                  )}
                </div>
              </Fragment>
            );
          })
        )}
        {loadingMoreSessions ? (
          <div style={{ padding: "10px 4px 12px", textAlign: "center", fontSize: 12, color: "var(--yp-color-text-muted)" }}>
            <Space size={6}>
              <Spin size="small" />
              <span>正在加载更多会话…</span>
            </Space>
          </div>
        ) : sessionsHasMore ? (
          <div style={{ padding: "8px 4px 12px", textAlign: "center" }}>
            <Button
              size="small"
              type="text"
              style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}
              onClick={handleLoadMoreSessions}
            >
              向下滚动加载更多（{sessions.length}/{sessionsTotal}）
            </Button>
          </div>
        ) : sessions.length >= 20 ? (
          <div style={{ padding: "8px 4px 12px", textAlign: "center", fontSize: 11, color: "var(--yp-color-text-muted)" }}>
            已加载全部 {sessionsTotal} 条会话
          </div>
        ) : null}
      </div>
    </>
  );

  return (
    <div className="yp-chat-layout">
      <aside className={`yp-session-rail${sessionRailCollapsed ? " collapsed" : ""}`} aria-label="会话列表">
        {sessionRailInner}
      </aside>

      <Drawer
        placement="left"
        width={280}
        title="对话列表"
        open={mobileRailOpen}
        onClose={() => setMobileRailOpen(false)}
        styles={{ body: { padding: 0, display: "flex", flexDirection: "column" } }}
      >
        {sessionRailInner}
      </Drawer>

      <section
        className="yp-chat-stage"
        onDragEnter={(ev) => {
          if (Array.from(ev.dataTransfer.types || []).includes("Files")) {
            ev.preventDefault();
            stageDragDepthRef.current += 1;
            setStageDragOver(true);
          }
        }}
        onDragOver={(ev) => {
          if (Array.from(ev.dataTransfer.types || []).includes("Files")) {
            ev.preventDefault();
          }
        }}
        onDragLeave={() => {
          stageDragDepthRef.current = Math.max(0, stageDragDepthRef.current - 1);
          if (stageDragDepthRef.current === 0) {
            setStageDragOver(false);
          }
        }}
        onDrop={(ev) => {
          if (ev.dataTransfer.files?.length) {
            ev.preventDefault();
            stageDragDepthRef.current = 0;
            setStageDragOver(false);
            setComposerDragOver(false);
            void handleUploadFiles(ev.dataTransfer.files);
          }
        }}
      >
        {stageDragOver ? (
          <div className="yp-stage-drop-overlay" aria-hidden="true">
            <div className="yp-stage-drop-card">
              <Upload size={26} style={{ color: "var(--yp-color-brand)" }} />
              <div style={{ fontSize: 15, fontWeight: 600 }}>松开即可上传并解析附件</div>
              <div style={{ fontSize: 12.5, color: "var(--yp-color-text-muted)" }}>
                支持 PDF / DOCX / PPTX / XLSX / 图片（自动长文档目录索引与扫描件 OCR）
              </div>
            </div>
          </div>
        ) : null}
        <header className="yp-chat-toolbar">
          <Space size={8} wrap>
            <Tooltip title={sessionRailCollapsed ? "展开会话列表" : "收起会话列表"}>
              <Button
                type="text"
                size="small"
                aria-label={sessionRailCollapsed ? "展开会话列表" : "收起会话列表"}
                icon={sessionRailCollapsed ? <PanelLeftOpen size={15} /> : <PanelLeftClose size={15} />}
                onClick={toggleSessionRail}
              />
            </Tooltip>
            <Select
              style={{ width: 184 }}
              value={selectedAgentUid || undefined}
              placeholder="选择主 Agent"
              onChange={handleSwitchSessionAgent}
              options={agents.map((a) => ({
                value: a.agent_uid,
                label: a.is_default ? `${a.name}（默认）` : a.name,
              }))}
            />
            <Select
              allowClear
              style={{ width: 204 }}
              value={selectedTeamUid || undefined}
              placeholder="单兵模式（可选团队）"
              onChange={(val) => void handleSwitchSessionTeam(val ?? null)}
              options={teams.map((t) => {
                const modeLabel = (TEAM_MODE_LABELS[t.collaboration_mode] || TEAM_MODE_LABELS.coordinator).label;
                return {
                  value: t.team_uid,
                  label: `${t.name} · ${modeLabel}`,
                };
              })}
            />
            {sessionMetrics.turn_count > 0 ? (
              <Tooltip
                title={`累计 ${sessionMetrics.turn_count} 轮 · 输入 ${sessionMetrics.total_input_tokens.toLocaleString()} Token · 输出 ${sessionMetrics.total_output_tokens.toLocaleString()} Token · 总耗时 ${sessionMetrics.total_duration_ms.toLocaleString()} ms`}
              >
                <div className="yp-session-metrics yp-mono yp-hide-narrow">
                  <span>{sessionMetrics.turn_count} 轮</span>
                  <span className="yp-session-metrics-sep">·</span>
                  <span>{sessionMetrics.total_tokens.toLocaleString()} tok</span>
                </div>
              </Tooltip>
            ) : null}
          </Space>
          <Space size={4}>
            <Tooltip title="压缩早期历史上下文，节省 Token">
              <Button
                type="text"
                size="small"
                icon={<Minimize2 size={14} />}
                loading={compacting}
                disabled={!currentSessionUid || live.status === "streaming" || sessionMetrics.turn_count < 2}
                onClick={handleCompactSession}
              >
                <span className="yp-hide-narrow">压缩上下文</span>
              </Button>
            </Tooltip>
            <Popover
              trigger="click"
              placement="bottomRight"
              open={exportOpen}
              onOpenChange={setExportOpen}
              content={
                <div className="yp-export-popover">
                  <div className="yp-export-popover-title">导出整段对话为 Markdown</div>
                  <Checkbox
                    checked={exportIncludeReasoning}
                    onChange={(e) => setExportIncludeReasoning(e.target.checked)}
                  >
                    包含助手思考过程
                  </Checkbox>
                  <Checkbox
                    checked={exportIncludeTools}
                    onChange={(e) => setExportIncludeTools(e.target.checked)}
                  >
                    包含工具调用摘要
                  </Checkbox>
                  <Space size={6} style={{ marginTop: 2 }}>
                    <Button
                      type="primary"
                      size="small"
                      icon={<Download size={13} />}
                      loading={exporting}
                      onClick={() => void handleDownloadSessionMarkdown()}
                    >
                      下载 .md
                    </Button>
                    <Button
                      size="small"
                      icon={<Copy size={13} />}
                      loading={exporting}
                      onClick={() => void handleCopySessionMarkdown()}
                    >
                      复制全文
                    </Button>
                  </Space>
                </div>
              }
            >
              <Tooltip title="导出整段对话为 Markdown">
                <Button
                  type="text"
                  size="small"
                  icon={<Download size={14} />}
                  disabled={!currentSessionUid || !(sessionDetail?.messages.length)}
                >
                  <span className="yp-hide-narrow">导出</span>
                </Button>
              </Tooltip>
            </Popover>
            <Tooltip title="生成免登录只读分享链接（支持有效期、快照锁定与随时撤销）">
              <Button
                type="text"
                size="small"
                icon={<Share2 size={14} />}
                disabled={!currentSessionUid || !(sessionDetail?.messages.length)}
                onClick={() => setShareModalOpen(true)}
              >
                <span className="yp-hide-narrow">分享</span>
              </Button>
            </Tooltip>
            <Tooltip title={live.runUid ? `查看运行树与路由 (${live.runUid})` : "查看运行树与路由"}>
              <Button
                type="text"
                size="small"
                icon={<Activity size={14} />}
                onClick={() => openRunInspector()}
              >
                <span className="yp-hide-narrow">运行检查</span>
              </Button>
            </Tooltip>
          </Space>
        </header>

        {activeTeam ? (
          <div className="yp-team-dock-bar" aria-label="当前激活智能体团队">
            <div className="yp-team-dock-row">
              <div className="yp-team-dock-title">
                <UsersRound size={15} style={{ color: "var(--yp-color-brand)", flexShrink: 0 }} />
                <span style={{ fontWeight: 600, fontSize: 13.5, color: "var(--yp-color-text)" }}>
                  {activeTeam.name}
                </span>
                <Tag
                  color={(TEAM_MODE_LABELS[activeTeam.collaboration_mode] || TEAM_MODE_LABELS.coordinator).color}
                  style={{ marginInlineEnd: 0, fontSize: 11 }}
                >
                  {(TEAM_MODE_LABELS[activeTeam.collaboration_mode] || TEAM_MODE_LABELS.coordinator).label}
                </Tag>
                <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  {activeTeam.members.length} 位成员
                </span>
              </div>
              <Space size={4} wrap>
                <Button
                  size="small"
                  type="text"
                  icon={teamBannerCollapsed ? <ChevronDown size={13} /> : <ChevronUp size={13} />}
                  onClick={() => setTeamBannerCollapsed((prev) => !prev)}
                >
                  {teamBannerCollapsed ? "展开详情" : "收起"}
                </Button>
                <Button size="small" type="text" onClick={() => navigate("/teams")}>
                  配置团队
                </Button>
                <Button size="small" type="text" onClick={() => void handleSwitchSessionTeam(null)}>
                  切回单兵
                </Button>
              </Space>
            </div>

            {!teamBannerCollapsed ? (
              <div className="yp-team-dock-meta">
                {activeTeam.members.length > 0 ? (
                  <div className="yp-team-dock-members">
                    {activeTeam.members.map((m) => {
                      const isRev = m.role_kind === "reviewer" || m.agent_uid === activeTeam.reviewer_agent_uid;
                      return (
                        <Tooltip key={m.agent_uid} title={m.responsibility || m.name}>
                          <Tag
                            color={isRev ? "gold" : "default"}
                            style={{
                              marginInlineEnd: 0,
                              fontSize: 11.5,
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                            }}
                          >
                            {isRev ? <ShieldCheck size={11} /> : <Bot size={11} />}
                            <span>{m.role_title || m.name}</span>
                          </Tag>
                        </Tooltip>
                      );
                    })}
                  </div>
                ) : null}

                {activeTeam.collaboration_mode === "pipeline" && activeTeam.sop_steps.length > 0 ? (
                  <div className="yp-team-dock-sop">
                    <Workflow size={13} style={{ color: "var(--yp-color-brand)", flexShrink: 0 }} />
                    {activeTeam.sop_steps.map((s, idx) => (
                      <Fragment key={s.step_id || idx}>
                        <Tag
                          color={s.require_confirmation ? "orange" : "purple"}
                          style={{ marginInlineEnd: 0, fontSize: 11 }}
                        >
                          {idx + 1}. {s.title}
                          {s.require_confirmation ? " · 人工确认" : ""}
                        </Tag>
                        {idx < activeTeam.sop_steps.length - 1 ? (
                          <span style={{ color: "var(--yp-color-text-muted)" }}>→</span>
                        ) : null}
                      </Fragment>
                    ))}
                  </div>
                ) : activeTeam.collaboration_mode === "parallel_review" ? (
                  <div className="yp-team-dock-sop">
                    <ShieldCheck size={13} style={{ color: "var(--yp-color-brand)", flexShrink: 0 }} />
                    <span>
                      专家并行产出 → 质检审核：{activeTeam.reviewer_agent_name || "质检审核官"}（最多返工{" "}
                      {activeTeam.max_review_rounds ?? 1} 轮）
                    </span>
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}

        <div className="yp-chat-body-wrap">
          <div
            className="yp-chat-messages"
            ref={scrollRef}
            onScroll={handleMessagesScroll}
            onWheel={handleMessagesWheel}
            onTouchStart={handleMessagesTouchStart}
            onTouchMove={handleMessagesTouchMove}
          >
            <div className="yp-chat-column" ref={chatColumnRef}>
              {sessionDetail?.metadata_json?.forked_from?.session_uid ? (
                <div className="yp-fork-banner">
                  <GitBranch size={13} style={{ color: "var(--yp-color-brand)", flexShrink: 0 }} />
                  <span>
                    分支自「{sessionDetail.metadata_json.forked_from.session_title || "原对话"}」
                  </span>
                  <button
                    type="button"
                    className="yp-fork-banner-link"
                    onClick={() => {
                      const parentUid = sessionDetail.metadata_json?.forked_from?.session_uid;
                      if (parentUid) {
                        void handleSelectSession(parentUid);
                      }
                    }}
                  >
                    回到原会话
                  </button>
                </div>
              ) : null}
              {loadingOlderMessages ? (
                <div style={{ textAlign: "center", padding: "6px 0 12px", fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  <Space size={6}>
                    <Spin size="small" />
                    <span>正在加载更早历史消息…</span>
                  </Space>
                </div>
              ) : sessionDetail?.has_more_messages ? (
                <div style={{ textAlign: "center", padding: "4px 0 12px" }}>
                  <Button
                    size="small"
                    type="text"
                    style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}
                    onClick={handleLoadOlderMessages}
                  >
                    向上滚动或点击加载更早历史消息
                  </Button>
                </div>
              ) : null}
              {(() => {
                const allMessages = sessionDetail?.messages || [];
                const activeCompaction = sessionDetail?.compaction || null;
                const activeSummary = sessionDetail?.context_summary || null;
                let lastDateKey: string | null = null;
                return allMessages.map((msg, msgIndex) => {
                  if (msg.role !== "user" && msg.role !== "assistant") {
                    return null;
                  }
                  const dateKey = extractDateKey(msg.create_time);
                  const showDateDivider = Boolean(dateKey && dateKey !== lastDateKey);
                  if (dateKey) {
                    lastDateKey = dateKey;
                  }
                  const dateDivider =
                    showDateDivider && dateKey ? (
                      <div className="yp-chat-date-divider">
                        <span>{formatDateDividerLabel(dateKey)}</span>
                      </div>
                    ) : null;

                  const compactionAnchor =
                    activeCompaction && msg.seq === activeCompaction.compacted_up_to_seq ? (
                      <div className="yp-compaction-wrap">
                        <div className="yp-compaction-divider">
                          <button
                            type="button"
                            className="yp-compaction-pill"
                            onClick={() => setCompactionExpanded((v) => !v)}
                          >
                            <Minimize2 size={12} />
                            <span>
                              以上 {activeCompaction.compacted_turn_count} 轮（{activeCompaction.compacted_message_count} 条消息）已压缩为摘要 ·
                              节省约 {activeCompaction.saved_tokens.toLocaleString()} Token
                            </span>
                            {compactionExpanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                          </button>
                        </div>
                        {compactionExpanded && activeSummary ? (
                          <div className="yp-compaction-card">
                            <div className="yp-compaction-card-head">
                              <Space size={6} wrap>
                                <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                                  {activeCompaction.mode === "llm" ? "模型摘要" : "提取式摘要"}
                                </Tag>
                                <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                                  原文约 {activeCompaction.original_tokens.toLocaleString()} Token → 摘要约{" "}
                                  {activeCompaction.summary_tokens.toLocaleString()} Token · {activeCompaction.compacted_at}
                                </span>
                              </Space>
                              <Space size={6}>
                                <Button size="small" loading={compacting} onClick={handleCompactSession}>
                                  更新压缩
                                </Button>
                                <Button size="small" danger onClick={handleClearCompaction}>
                                  恢复全文
                                </Button>
                              </Space>
                            </div>
                            <div className="yp-markdown" style={{ fontSize: 13 }}>
                              <ReactMarkdown remarkPlugins={[remarkGfm]}>{sanitizeAssistantMarkdown(activeSummary)}</ReactMarkdown>
                            </div>
                          </div>
                        ) : null}
                      </div>
                    ) : null;

                  if (msg.role === "user") {
                    const suppPart = (msg.parts_json || []).find((p) => p.type === "context_supplement");
                    const liveSupp = liveSupplementMap.get(msg.message_uid);
                    const suppStatus = suppPart ? liveSupp?.status || suppPart.status || "injected" : null;
                    if (suppStatus === "cancelled") {
                      return null;
                    }
                    const attParts = (msg.parts_json || []).filter(
                      (p): p is MessagePartItem & { attachment_uid: string; content_url: string; filename: string } =>
                        p.type === "attachment" && Boolean(p.attachment_uid && p.content_url),
                    );
                    const canWithdrawPersisted =
                      Boolean(suppPart) &&
                      suppStatus === "queued" &&
                      isRunAcceptingSupplements &&
                      Boolean(activeSteerRunUid);
                    return (
                      <Fragment key={msg.message_uid}>
                        {dateDivider}
                        <div className={`yp-msg-user-wrap${suppPart ? " is-supplement" : ""}`}>
                          {suppPart ? (
                            <div className="yp-supplement-header">
                              <span className="yp-supplement-tag">
                                <CornerDownRight size={11} />
                                <span>补充上下文</span>
                              </span>
                              <span className={`yp-supplement-status ${suppStatus === "injected" ? "is-injected" : "is-queued"}`}>
                                {suppStatus === "injected" ? (
                                  <>
                                    <Check size={11} />
                                    <span>已注入上下文</span>
                                  </>
                                ) : (
                                  <span>待注入 · 下一步生效</span>
                                )}
                              </span>
                              {canWithdrawPersisted ? (
                                <button
                                  type="button"
                                  className="yp-supplement-withdraw"
                                  disabled={withdrawingMsgUid === msg.message_uid}
                                  onClick={() => void handleWithdrawSupplement(msg.message_uid)}
                                >
                                  <X size={11} />
                                  <span>撤回</span>
                                </button>
                              ) : null}
                            </div>
                          ) : null}
                          {attParts.length > 0 ? (
                            <div className="yp-msg-attachments">
                              {attParts.map((part) =>
                                part.kind === "image" ? (
                                  <img
                                    key={part.attachment_uid}
                                    src={part.content_url}
                                    alt={part.filename}
                                    className="yp-msg-image-thumb"
                                    onClick={() => setPreviewImage({ url: part.content_url, name: part.filename })}
                                  />
                                ) : (
                                  <a
                                    key={part.attachment_uid}
                                    href={part.content_url}
                                    className="yp-msg-file-pill"
                                    onClick={(e) => {
                                      e.preventDefault();
                                      void downloadAuthenticatedUrl(part.content_url, part.filename).catch((err) => {
                                        message.error(err instanceof ApiError ? err.message : "下载附件失败");
                                      });
                                    }}
                                  >
                                    <Paperclip size={12} />
                                    <span>{part.filename}</span>
                                  </a>
                                ),
                              )}
                            </div>
                          ) : null}
                          {editingUserMsgUid === msg.message_uid ? (
                            <div className="yp-user-edit-box">
                              <Input.TextArea
                                value={editingUserDraft}
                                onChange={(e) => setEditingUserDraft(e.target.value)}
                                autoSize={{ minRows: 2, maxRows: 8 }}
                                autoFocus
                                onKeyDown={(ev) => {
                                  if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter" && !ev.nativeEvent.isComposing) {
                                    ev.preventDefault();
                                    void handleSubmitEditResend(msg);
                                  } else if (ev.key === "Escape") {
                                    setEditingUserMsgUid(null);
                                    setEditingUserDraft("");
                                  }
                                }}
                              />
                              <div className="yp-user-edit-footer">
                                <span style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>
                                  将在新分支重新发送，原会话完整保留
                                </span>
                                <Space size={6}>
                                  <Button
                                    size="small"
                                    disabled={forking}
                                    onClick={() => {
                                      setEditingUserMsgUid(null);
                                      setEditingUserDraft("");
                                    }}
                                  >
                                    取消
                                  </Button>
                                  <Button
                                    type="primary"
                                    size="small"
                                    loading={forking}
                                    disabled={!editingUserDraft.trim()}
                                    onClick={() => void handleSubmitEditResend(msg)}
                                  >
                                    在新分支重发
                                  </Button>
                                </Space>
                              </div>
                            </div>
                          ) : (
                            <>
                              <div className="yp-msg-user">{msg.content_text}</div>
                              <UserMessageFooter
                                text={msg.content_text || ""}
                                createTime={msg.create_time}
                                canBranch={!suppPart && Boolean(currentSessionUid)}
                                disabled={live.status === "streaming" || forking}
                                onEdit={() => handleStartEditUserMessage(msg)}
                                onFork={() => void handleForkFromMessage(msg.message_uid)}
                              />
                            </>
                          )}
                        </div>
                        {compactionAnchor}
                      </Fragment>
                    );
                  }

                  const isLiveRunMsg = Boolean(
                    live.runUid && (msg.run_uid === live.runUid || msg.root_run_uid === live.runUid),
                  );
                  const msgPlan =
                    (msg.run_uid && (live.plans[msg.run_uid] || sessionDetail?.plans?.[msg.run_uid])) || undefined;
                  const turnPrompt = findPromptForAssistantMessage(allMessages, msgIndex, msg);
                  const persistedCitations = extractMessageCitations(msg.parts_json);
                  const msgCitations =
                    persistedCitations.length > 0 ? persistedCitations : isLiveRunMsg ? live.citations : [];
                  return (
                    <Fragment key={msg.message_uid}>
                      {dateDivider}
                      <div className="yp-msg-assistant">
                        {isLiveRunMsg ? (
                          <>
                            {msgPlan && msgPlan.tasks.length > 0 ? (
                              <PlanChecklist title={`${msgPlan.agent_name} · 任务拆解与进度`} tasks={msgPlan.tasks} />
                            ) : null}
                            {msg.reasoning_text ? <ReasoningPanel text={msg.reasoning_text} /> : null}
                            {live.toolCalls.length > 0 ? <ToolCallChips calls={live.toolCalls} /> : null}
                            {live.subagents.map((sub) => (
                              <SubagentSection key={sub.subagentRunId} sub={sub} plans={live.plans} />
                            ))}
                          </>
                        ) : (
                          <TurnProcessSummary
                            plan={msgPlan}
                            reasoningText={msg.reasoning_text}
                            toolInvocations={msg.run_uid ? sessionDetail?.tool_invocations?.[msg.run_uid] : undefined}
                          />
                        )}
                        {msg.state === "incomplete" || msg.state === "repaired" ? (
                          <StatusBadge value={msg.state} />
                        ) : null}
                        <div className="yp-markdown">
                          <MarkdownWithCitations
                            content={msg.content_text || ""}
                            citations={msgCitations}
                            onOpenCitation={openCitationPreview}
                            onInternalApiLinkClick={handleInternalApiLinkClick}
                            onInternalRouteClick={(path) => navigate(path)}
                          />
                        </div>
                        <AutomationActionCards
                          cards={extractAutomationCards(
                            isLiveRunMsg ? live.toolCalls : undefined,
                            msg.run_uid ? sessionDetail?.tool_invocations?.[msg.run_uid] : undefined,
                          )}
                          onNavigate={(path) => navigate(path)}
                        />
                        <TeamActionCards
                          cards={extractTeamCards(
                            isLiveRunMsg ? live.toolCalls : undefined,
                            msg.run_uid ? sessionDetail?.tool_invocations?.[msg.run_uid] : undefined,
                          )}
                          activeTeamUid={selectedTeamUid}
                          onActivateTeam={(uid) => void handleSwitchSessionTeam(uid)}
                          onNavigate={(path) => navigate(path)}
                        />
                        <CitationsFooter citations={msgCitations} onOpenCitation={openCitationPreview} />
                        <TurnArtifactCards
                          artifacts={turnArtifactsByMessageUid.get(msg.message_uid) || []}
                          onOpen={handleOpenArtifact}
                          label={
                            (turnArtifactsByMessageUid.get(msg.message_uid)?.length || 0) > 0
                              ? `本轮产物 (${turnArtifactsByMessageUid.get(msg.message_uid)!.length})`
                              : undefined
                          }
                        />
                        <MessageActionBar
                          msg={msg}
                          sessionUid={currentSessionUid}
                          sessionTitle={sessionDetail?.title || null}
                          canRegenerate={Boolean(turnPrompt)}
                          isStreaming={live.status === "streaming"}
                          speakingMessageUid={speakingMessageUid}
                          onRegenerate={() => {
                            if (turnPrompt) {
                              runAgUiSubmit(turnPrompt, {
                                triggerType: "retry_continue",
                                resumedFromRunUid: msg.run_uid,
                              });
                            }
                          }}
                          onFeedbackSaved={handleFeedbackSaved}
                          onToggleSpeak={handleToggleSpeak}
                          onQuote={handleQuoteReply}
                          onInspectRun={(uid) => openRunInspector(uid)}
                          onFork={(uid) => void handleForkFromMessage(uid)}
                        />
                        <TurnMetricsPanel usage={msg.token_usage} createTime={msg.create_time} />
                      </div>
                      {compactionAnchor}
                    </Fragment>
                  );
                });
              })()}

              {showPendingUserMsg && pendingUserMsg ? (
                <div className="yp-msg-user-wrap">
                  {pendingUserMsg.attachments?.length ? (
                    <div className="yp-msg-attachments">
                      {pendingUserMsg.attachments.map((att) =>
                        att.kind === "image" ? (
                          <img
                            key={att.attachment_uid}
                            src={att.content_url}
                            alt={att.filename}
                            className="yp-msg-image-thumb"
                            onClick={() => setPreviewImage({ url: att.content_url, name: att.filename })}
                          />
                        ) : (
                          <span key={att.attachment_uid} className="yp-msg-file-pill">
                            <Paperclip size={12} />
                            <span>{att.filename}</span>
                          </span>
                        ),
                      )}
                    </div>
                  ) : null}
                  <div className="yp-msg-user">{pendingUserMsg.content}</div>
                </div>
              ) : null}

              {live.status !== "idle" && !hasPersistedLiveAssistant ? (
                <div className="yp-msg-assistant">
                  {rootPlan ? <PlanChecklist title={`${rootPlan.agent_name} · 任务拆解与进度`} tasks={rootPlan.tasks} /> : null}
                  <ReasoningPanel
                    text={live.reasoningText}
                    defaultOpen={live.status === "streaming"}
                    streaming={live.status === "streaming" && live.isReasoningStreaming}
                  />
                  <ToolCallChips calls={live.toolCalls} />
                  {live.subagents.map((sub) => (
                    <SubagentSection key={sub.subagentRunId} sub={sub} plans={live.plans} />
                  ))}
                  {sanitizeAssistantMarkdown(live.contentText) ? (
                    <div className="yp-markdown">
                      <MarkdownWithCitations
                        content={live.contentText}
                        citations={live.citations}
                        onOpenCitation={openCitationPreview}
                        onInternalApiLinkClick={handleInternalApiLinkClick}
                        onInternalRouteClick={(path) => navigate(path)}
                      />
                    </div>
                  ) : null}
                  <AutomationActionCards
                    cards={extractAutomationCards(live.toolCalls)}
                    onNavigate={(path) => navigate(path)}
                  />
                  <TeamActionCards
                    cards={extractTeamCards(live.toolCalls)}
                    activeTeamUid={selectedTeamUid}
                    onActivateTeam={(uid) => void handleSwitchSessionTeam(uid)}
                    onNavigate={(path) => navigate(path)}
                  />
                  <CitationsFooter citations={live.citations} onOpenCitation={openCitationPreview} />
                  <TurnArtifactCards
                    artifacts={live.artifacts}
                    onOpen={handleOpenArtifact}
                    label={live.artifacts.length > 0 ? `本轮产物 (${live.artifacts.length})` : undefined}
                  />
                  {live.status === "streaming" ? (
                    <LiveRunningIndicator live={live} hasRootPlan={Boolean(rootPlan)} />
                  ) : null}
                </div>
              ) : null}

              {unpersistedLiveSupplements.map((supp) => (
                <div key={supp.messageId} className="yp-msg-user-wrap is-supplement">
                  <div className="yp-supplement-header">
                    <span className="yp-supplement-tag">
                      <CornerDownRight size={11} />
                      <span>补充上下文</span>
                    </span>
                    <span className={`yp-supplement-status ${supp.status === "injected" ? "is-injected" : "is-queued"}`}>
                      {supp.status === "injected" ? (
                        <>
                          <Check size={11} />
                          <span>已注入上下文</span>
                        </>
                      ) : (
                        <span>待注入 · 下一步生效</span>
                      )}
                    </span>
                    {supp.status === "queued" && isRunAcceptingSupplements && activeSteerRunUid ? (
                      <button
                        type="button"
                        className="yp-supplement-withdraw"
                        disabled={withdrawingMsgUid === supp.messageId}
                        onClick={() => void handleWithdrawSupplement(supp.messageId)}
                      >
                        <X size={11} />
                        <span>撤回</span>
                      </button>
                    ) : null}
                  </div>
                  {supp.attachments?.length ? (
                    <div className="yp-msg-attachments">
                      {supp.attachments.map((att) =>
                        att.kind === "image" ? (
                          <img
                            key={att.attachment_uid}
                            src={att.content_url}
                            alt={att.filename}
                            className="yp-msg-image-thumb"
                            onClick={() => setPreviewImage({ url: att.content_url, name: att.filename })}
                          />
                        ) : (
                          <span key={att.attachment_uid} className="yp-msg-file-pill">
                            <Paperclip size={12} />
                            <span>{att.filename}</span>
                          </span>
                        ),
                      )}
                    </div>
                  ) : null}
                  <div className="yp-msg-user">{supp.content}</div>
                </div>
              ))}

              {activeInterrupts.map((intr) => {
                if (intr.kind === "user_input") {
                  return (
                    <AskUserInterruptCard
                      key={intr.interrupt_uid}
                      interrupt={intr}
                      submitting={live.status === "streaming"}
                      onSubmit={(interruptUid, toolCallId, payload, status) =>
                        void handleResumeInterrupt(interruptUid, toolCallId, { ...payload }, status)
                      }
                    />
                  );
                }
                const reqToolName = intr.request_payload?.tool_name;
                const reqToolSource = intr.request_payload?.tool_source;
                const reqArgs = intr.request_payload?.arguments;
                const hasArgs = reqArgs && Object.keys(reqArgs).length > 0;
                const toolDisplay = reqToolName ? formatToolDisplay(reqToolName, reqToolSource) : null;
                return (
                  <Alert
                    key={intr.interrupt_uid}
                    type="warning"
                    showIcon
                    icon={<ShieldAlert size={16} />}
                    message={
                      <Space size={6} wrap>
                        <span>{intr.title}</span>
                        {toolDisplay?.badge ? (
                          <Tag color={toolDisplay.badgeColor} style={{ marginInlineEnd: 0 }}>
                            {toolDisplay.badge}
                          </Tag>
                        ) : null}
                      </Space>
                    }
                    description={
                      <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 4 }}>
                        <span>{intr.prompt_text}</span>
                        {hasArgs ? (
                          <pre
                            className="yp-mono"
                            style={{
                              margin: 0,
                              padding: "8px 10px",
                              borderRadius: "var(--yp-radius-sm)",
                              backgroundColor: "var(--yp-color-surface)",
                              border: "var(--yp-border-width) solid var(--yp-color-border)",
                              fontSize: 12,
                              maxHeight: 180,
                              overflow: "auto",
                              whiteSpace: "pre-wrap",
                              wordBreak: "break-word",
                            }}
                          >
                            {JSON.stringify(reqArgs, null, 2)}
                          </pre>
                        ) : null}
                        <Space>
                          <Button
                            type="primary"
                            size="small"
                            loading={live.status === "streaming"}
                            onClick={() => handleApproveInterrupt(intr.interrupt_uid, intr.tool_call_id, true)}
                          >
                            批准执行
                          </Button>
                          <Button
                            size="small"
                            danger
                            disabled={live.status === "streaming"}
                            onClick={() => handleApproveInterrupt(intr.interrupt_uid, intr.tool_call_id, false)}
                          >
                            拒绝并跳过
                          </Button>
                        </Space>
                      </div>
                    }
                  />
                );
              })}

              {live.status === "error" && live.errorMessage ? (
                <Alert
                  type="error"
                  showIcon
                  message="运行中断或失败"
                  description={
                    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                      <span>{live.errorMessage}</span>
                      <Space>
                        <Button
                          size="small"
                          type="primary"
                          icon={<RefreshCw size={13} />}
                          onClick={() =>
                            runAgUiSubmit(lastUserPromptRef.current || "请基于当前上下文继续完成任务", {
                              triggerType: "retry_continue",
                              resumedFromRunUid: live.runUid,
                            })
                          }
                        >
                          修复上下文并继续对话
                        </Button>
                      </Space>
                    </div>
                  }
                />
              ) : null}

              {unmatchedSessionArtifacts.length > 0 ? (
                <TurnArtifactCards
                  artifacts={unmatchedSessionArtifacts}
                  onOpen={handleOpenArtifact}
                  label={`其他会话产物 (${unmatchedSessionArtifacts.length})`}
                />
              ) : null}

              {visibleArtifacts.length > 0 && currentSessionUid ? (
                <div className="yp-session-artifacts-bar">
                  <Space size={8} wrap>
                    <FileText size={15} style={{ color: "var(--yp-color-brand)" }} />
                    <span style={{ fontSize: 13, fontWeight: 500 }}>
                      本会话共生成 {visibleArtifacts.length} 份产物
                    </span>
                    <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                      点击任意产物卡片可分栏预览，支持画布内一键翻页切换
                    </span>
                  </Space>
                  <Button
                    size="small"
                    icon={<Download size={13} />}
                    loading={downloadingArtifactsZip}
                    onClick={async () => {
                      if (!currentSessionUid || downloadingArtifactsZip) return;
                      setDownloadingArtifactsZip(true);
                      try {
                        const safeName = `${(sessionDetail?.title || "y-point-artifacts").trim() || "y-point-artifacts"}-artifacts.zip`;
                        await downloadSessionArtifactsZip(currentSessionUid, safeName);
                        message.success("已开始下载全部产物压缩包 (.zip)");
                      } catch (err) {
                        message.error(err instanceof ApiError ? err.message : "打包下载产物失败");
                      } finally {
                        setDownloadingArtifactsZip(false);
                      }
                    }}
                  >
                    打包下载全部 (.zip)
                  </Button>
                </div>
              ) : null}

              {loadingSessionDetail && sessionDetail?.session_uid !== currentSessionUid ? (
                <div className="yp-session-loading">
                  <Skeleton active paragraph={{ rows: 4 }} />
                </div>
              ) : null}

              {!loadingSessionDetail && !sessionDetail?.messages.length && live.status === "idle" && !showPendingUserMsg ? (
                <div className="yp-welcome-canvas" style={activeTeam ? { paddingTop: 28 } : undefined}>
                  <div className="yp-welcome-logo">
                    <BrandLogo size={42} showWordmark={false} />
                  </div>
                  <h2 className="yp-welcome-title">
                    {activeTeam?.name ||
                      agents.find((a) => a.agent_uid === selectedAgentUid)?.name ||
                      "开始一次多 Agent 协同对话"}
                  </h2>
                  <p className="yp-welcome-subtitle">
                    {activeTeam?.description ||
                      agents.find((a) => a.agent_uid === selectedAgentUid)?.description ||
                      "主 Agent 将按目标拆解任务并透明呈现思考与进度，按需动态调度专家子 Agent、知识库与工具协同完成。"}
                  </p>
                  <div className="yp-runtime-pills" aria-label="平台运行时能力">
                    {["PydanticAI", "AG-UI SSE", "OpenSandbox", "pgvector", "Vision OCR"].map((cap) => (
                      <span key={cap} className="yp-runtime-pill">
                        <span className="yp-runtime-pill-dot" aria-hidden="true" />
                        <span>{cap}</span>
                      </span>
                    ))}
                  </div>
                  <div className="yp-welcome-starters">
                    {WELCOME_STARTERS.map((starter) => {
                      const Icon = starter.icon;
                      return (
                        <button
                          key={starter.title}
                          type="button"
                          className="yp-welcome-starter"
                          onClick={() => {
                            setDraft(starter.prompt);
                            window.requestAnimationFrame(() => composerRef.current?.focus());
                          }}
                        >
                          <span className="yp-welcome-starter-icon">
                            <Icon size={15} />
                          </span>
                          <span className="yp-welcome-starter-title">{starter.title}</span>
                          <span className="yp-welcome-starter-desc">{starter.desc}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ) : null}
            </div>
          </div>

          {showScrollToBottom ? (
            <button
              type="button"
              className="yp-scroll-bottom-btn"
              onClick={() => scrollToBottom(true)}
            >
              <ArrowDown size={14} />
              <span>{live.status === "streaming" ? "有新输出 · 回到最新消息" : "回到最新消息"}</span>
            </button>
          ) : null}
        </div>

        <div className="yp-chat-composer-wrap">
          <input
            ref={fileInputRef}
            type="file"
            multiple
            style={{ display: "none" }}
            onChange={(ev) => {
              void handleUploadFiles(ev.target.files);
              ev.target.value = "";
            }}
          />
          <input
            ref={imageInputRef}
            type="file"
            accept="image/*"
            multiple
            style={{ display: "none" }}
            onChange={(ev) => {
              void handleUploadFiles(ev.target.files);
              ev.target.value = "";
            }}
          />

          <div
            className={`yp-chat-composer${composerExpanded ? " is-expanded" : ""}${composerDragOver ? " is-dragover" : ""}${live.status === "streaming" ? " is-streaming" : ""}`}
            onDragOver={(ev) => {
              if (Array.from(ev.dataTransfer.types || []).includes("Files")) {
                ev.preventDefault();
                setComposerDragOver(true);
              }
            }}
            onDragLeave={() => setComposerDragOver(false)}
            onDrop={(ev) => {
              if (ev.dataTransfer.files?.length) {
                ev.preventDefault();
                ev.stopPropagation();
                stageDragDepthRef.current = 0;
                setStageDragOver(false);
                setComposerDragOver(false);
                void handleUploadFiles(ev.dataTransfer.files);
              } else {
                setComposerDragOver(false);
              }
            }}
          >
            {isTriggerOpen && triggerState ? (
              <ComposerTriggerPopover
                trigger={triggerState}
                mentionItems={filteredMentionItems}
                selectedSubagentUids={selectedSubagentUids}
                slashItems={filteredSlashItems}
                activeIndex={triggerActiveIndex}
                onHoverIndex={setTriggerActiveIndex}
                onSelectAgent={handleSelectMentionAgent}
                onSelectTemplate={handleApplyPromptTemplate}
                onSelectSkill={handleSelectSlashSkill}
                onOpenTemplateManager={(startInCreate) => {
                  setTriggerState(null);
                  setTriggerDismissedKey(null);
                  setTemplateModalStartInCreate(startInCreate);
                  setTemplateModalOpen(true);
                }}
              />
            ) : null}
            {hasComposerChips ? (
              <div className="yp-composer-chips">
                {selectedSubagentUids.map((uid) => {
                  const sub = mentionableAgents.find((a) => a.agent_uid === uid);
                  return (
                    <span key={`sub_${uid}`} className="yp-composer-chip is-mention">
                      <AtSign size={12} />
                      <span>{sub?.name || uid}</span>
                      <button
                        type="button"
                        className="yp-composer-chip-close"
                        aria-label="移除点名 Agent"
                        onClick={() => toggleSelection(selectedSubagentUids, uid, setSelectedSubagentUids)}
                      >
                        <X size={12} />
                      </button>
                    </span>
                  );
                })}
                {uploadedAttachments.map((att) => {
                  const chars = att.extracted_chars || 0;
                  const charLabel = chars >= 10_000 ? `${(chars / 10_000).toFixed(1)}万字` : chars > 0 ? `${chars}字` : "";
                  const isScanned = att.parse_status === "needs_ocr" || att.parse_status === "partial_ocr";
                  const metaHint =
                    att.kind === "file"
                      ? isScanned
                        ? `扫描件 ${att.scanned_page_count || att.page_count || 0}页`
                        : att.is_long_document
                          ? `${charLabel}${att.section_count ? ` · ${att.section_count}章` : ""}`
                          : charLabel
                      : "";
                  return (
                    <span key={att.attachment_uid} className="yp-composer-chip">
                      {att.kind === "image" ? (
                        <img
                          src={att.content_url}
                          alt={att.filename}
                          className="yp-composer-thumb"
                          onClick={() => setPreviewImage({ url: att.content_url, name: att.filename })}
                        />
                      ) : (
                        <Paperclip size={12} />
                      )}
                      {att.kind === "file" ? (
                        <Tooltip title="查看文档目录索引与解析状态">
                          <button
                            type="button"
                            onClick={() => void handleOpenAttachmentOutline(att.attachment_uid)}
                            style={{
                              border: "none",
                              background: "transparent",
                              padding: 0,
                              cursor: "pointer",
                              color: "inherit",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 6,
                              font: "inherit",
                            }}
                          >
                            <span>{att.filename}</span>
                            {metaHint ? (
                              <span
                                className="yp-mono"
                                style={{
                                  fontSize: 10,
                                  padding: "1px 5px",
                                  borderRadius: 999,
                                  background: isScanned ? "var(--yp-color-warning-bg, #fef3c7)" : "var(--yp-color-surface-muted)",
                                  color: isScanned ? "var(--yp-color-warning-text, #b45309)" : "var(--yp-color-text-muted)",
                                }}
                              >
                                {metaHint}
                              </span>
                            ) : null}
                          </button>
                        </Tooltip>
                      ) : (
                        <span>{att.filename}</span>
                      )}
                      <button
                        type="button"
                        className="yp-composer-chip-close"
                        aria-label="移除"
                        onClick={() => void handleRemoveAttachment(att.attachment_uid)}
                      >
                        <X size={12} />
                      </button>
                    </span>
                  );
                })}
                {uploadingFiles ? (
                  <span className="yp-composer-chip">
                    <Spin size="small" />
                    <span>正在上传解析…</span>
                  </span>
                ) : null}
                {selectedSkillUids.map((uid) => {
                  const sk = skills.find((s) => s.skill_uid === uid);
                  return (
                    <span key={uid} className="yp-composer-chip">
                      <Sparkles size={12} />
                      <span>技能 · {sk?.name || uid}</span>
                      <button
                        type="button"
                        className="yp-composer-chip-close"
                        aria-label="移除"
                        onClick={() => toggleSelection(selectedSkillUids, uid, setSelectedSkillUids)}
                      >
                        <X size={12} />
                      </button>
                    </span>
                  );
                })}
                {selectedMcpUids.map((uid) => {
                  const m = mcpServers.find((x) => x.mcp_uid === uid);
                  return (
                    <span key={uid} className="yp-composer-chip">
                      <Plug size={12} />
                      <span>MCP · {m?.name || uid}</span>
                      <button
                        type="button"
                        className="yp-composer-chip-close"
                        aria-label="移除"
                        onClick={() => toggleSelection(selectedMcpUids, uid, setSelectedMcpUids)}
                      >
                        <X size={12} />
                      </button>
                    </span>
                  );
                })}
                {selectedKbUids.map((uid) => {
                  const kb = kbs.find((x) => x.kb_uid === uid);
                  return (
                    <span key={uid} className="yp-composer-chip">
                      <Database size={12} />
                      <span>知识库 · {kb?.name || uid}</span>
                      <button
                        type="button"
                        className="yp-composer-chip-close"
                        aria-label="移除"
                        onClick={() => toggleSelection(selectedKbUids, uid, setSelectedKbUids)}
                      >
                        <X size={12} />
                      </button>
                    </span>
                  );
                })}
                {selectedToolUids.map((uid) => {
                  const tool = customTools.find((x) => x.tool_uid === uid);
                  return (
                    <span key={uid} className="yp-composer-chip">
                      <Wrench size={12} />
                      <span>工具 · {tool?.name || uid}</span>
                      <button
                        type="button"
                        className="yp-composer-chip-close"
                        aria-label="移除"
                        onClick={() => toggleSelection(selectedToolUids, uid, setSelectedToolUids)}
                      >
                        <X size={12} />
                      </button>
                    </span>
                  );
                })}
              </div>
            ) : null}

            <Input.TextArea
              ref={composerRef}
              value={draft}
              onChange={(e) => {
                const next = e.target.value;
                setDraft(next);
                if (!next.trim() && composerExpanded) {
                  setComposerExpanded(false);
                }
                syncTriggerFromValue(next, e.target.selectionStart ?? next.length);
              }}
              onClick={(e) => {
                const ta = e.currentTarget;
                syncTriggerFromValue(ta.value, ta.selectionStart ?? ta.value.length);
              }}
              onKeyUp={(e) => {
                if (
                  e.nativeEvent.isComposing ||
                  e.key === "ArrowUp" ||
                  e.key === "ArrowDown" ||
                  e.key === "Enter" ||
                  e.key === "Tab" ||
                  e.key === "Escape"
                ) {
                  return;
                }
                const ta = e.currentTarget;
                syncTriggerFromValue(ta.value, ta.selectionStart ?? ta.value.length);
              }}
              placeholder={
                hasPendingUserInputInterrupt
                  ? "请先在上方卡片回答 Agent 的问题（也可在此补充额外背景上下文）"
                  : isRunAcceptingSupplements
                    ? "补充上下文或追加要求（Enter 动态注入当前运行，Shift + Enter 换行；支持拖拽文件或粘贴截图）"
                    : "输入任务目标（输入 @ 点名协同子 Agent，任意行首输入 / 选用快捷模板或挂载技能；Enter 发送，Shift + Enter 换行）"
              }
              autoSize={composerExpanded ? { minRows: 7, maxRows: 16 } : { minRows: 2, maxRows: 8 }}
              variant="borderless"
              onPaste={(ev) => {
                const items = ev.clipboardData?.items;
                if (!items) return;
                const pastedFiles: File[] = [];
                for (const item of Array.from(items)) {
                  if (item.kind === "file") {
                    const f = item.getAsFile();
                    if (f) pastedFiles.push(f);
                  }
                }
                if (pastedFiles.length > 0) {
                  void handleUploadFiles(pastedFiles);
                }
              }}
              onKeyDown={(ev) => {
                if (ev.nativeEvent.isComposing) {
                  return;
                }
                if (isTriggerOpen && triggerState) {
                  if (ev.key === "Escape") {
                    ev.preventDefault();
                    setTriggerDismissedKey(currentTriggerKey);
                    return;
                  }
                  if (activeTriggerCount > 0) {
                    if (ev.key === "ArrowDown") {
                      ev.preventDefault();
                      setTriggerActiveIndex((cur) => (cur + 1) % activeTriggerCount);
                      return;
                    }
                    if (ev.key === "ArrowUp") {
                      ev.preventDefault();
                      setTriggerActiveIndex((cur) => (cur - 1 + activeTriggerCount) % activeTriggerCount);
                      return;
                    }
                    if ((ev.key === "Enter" && !ev.shiftKey) || ev.key === "Tab") {
                      ev.preventDefault();
                      if (triggerState.kind === "mention") {
                        const target = filteredMentionItems[triggerActiveIndex];
                        if (target) handleSelectMentionAgent(target);
                      } else {
                        const target = filteredSlashItems[triggerActiveIndex];
                        if (target?.kind === "template") {
                          handleApplyPromptTemplate(target.template);
                        } else if (target?.kind === "skill") {
                          handleSelectSlashSkill(target.skill);
                        }
                      }
                      return;
                    }
                  }
                }
                if (ev.key === "ArrowUp" && !draft && lastUserPromptRef.current) {
                  ev.preventDefault();
                  setDraft(lastUserPromptRef.current);
                }
              }}
              onPressEnter={(ev) => {
                if (ev.nativeEvent.isComposing) {
                  return;
                }
                if (isTriggerOpen && activeTriggerCount > 0) {
                  ev.preventDefault();
                  return;
                }
                if (!ev.shiftKey) {
                  ev.preventDefault();
                  if (uploadingFiles || sendingSupplement) {
                    return;
                  }
                  void handleComposerSubmit(draft);
                }
              }}
            />
            <div className="yp-composer-actions">
              <Space size={8} wrap>
                <Popover
                  trigger="click"
                  placement="topLeft"
                  open={plusMenuOpen}
                  onOpenChange={(v) => {
                    setPlusMenuOpen(v);
                    if (!v) {
                      setPlusSubTab(null);
                      setPlusSideSearch("");
                    }
                  }}
                  content={plusPopoverContent}
                >
                  <Tooltip title="附件、图片、Skills 与 MCP 连接器">
                    <Button
                      size="small"
                      shape="circle"
                      aria-label="添加扩展"
                      icon={<Plus size={15} />}
                    />
                  </Tooltip>
                </Popover>

                <Tooltip title="快捷 Prompt 模板（行首输入 / 快速呼出）">
                  <Button
                    size="small"
                    shape="circle"
                    aria-label="快捷 Prompt 模板"
                    icon={<Slash size={13} />}
                    onClick={() => {
                      setTemplateModalStartInCreate(false);
                      setTemplateModalOpen(true);
                    }}
                  />
                </Tooltip>

                <Tooltip title={composerExpanded ? "收起输入框" : "展开大输入框"}>
                  <Button
                    size="small"
                    shape="circle"
                    type={composerExpanded ? "primary" : "default"}
                    ghost={composerExpanded}
                    aria-label={composerExpanded ? "收起输入框" : "展开大输入框"}
                    icon={composerExpanded ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
                    onClick={() => {
                      setComposerExpanded((v) => !v);
                      window.requestAnimationFrame(() => composerRef.current?.focus());
                    }}
                  />
                </Tooltip>

                <div className="yp-composer-controls">
                  <Select
                    size="small"
                    allowClear
                    style={{ minWidth: 180, maxWidth: 240 }}
                    value={selectedModelUid || undefined}
                    placeholder={activeAgentDefaultModelLabel ? `默认：${activeAgentDefaultModelLabel}` : "跟随默认模型"}
                    suffixIcon={<Cpu size={13} />}
                    onChange={(val) => setSelectedModelUid(val || "")}
                    options={enabledModels.map((m) => ({
                      value: m.model_uid,
                      label: m.display_name || m.model_code,
                    }))}
                  />
                  <Tooltip
                    title={
                      !selectedModelUid
                        ? "当前跟随各 Agent 自身配置模型；如需临时覆盖主/子 Agent 模型，请先在左侧选择覆盖模型"
                        : applyModelToSubagents
                          ? "已开启：本轮协同子 Agent 也将同步使用上方所选模型，点击关闭（子 Agent 将沿用各自配置模型）"
                          : "已关闭：仅主协调 Agent 使用所选模型，子 Agent 沿用各自配置的默认模型，点击开启"
                    }
                  >
                    <button
                      type="button"
                      disabled={!selectedModelUid}
                      className={`yp-composer-web-toggle${Boolean(selectedModelUid && applyModelToSubagents) ? " is-active" : ""}`}
                      aria-pressed={Boolean(selectedModelUid && applyModelToSubagents)}
                      onClick={toggleApplyModelToSubagents}
                    >
                      <UsersRound size={13} />
                      <span>含子Agent</span>
                    </button>
                  </Tooltip>
                  <Select
                    size="small"
                    style={{ width: 112 }}
                    value={thinkingMode}
                    onChange={(val) => setThinkingMode(val)}
                    options={[
                      { value: "enabled", label: "思考：开启" },
                      { value: "auto", label: "思考：自动" },
                      { value: "disabled", label: "思考：关闭" },
                    ]}
                  />
                  {(() => {
                    const serverAllowsWeb = !webStatus || webStatus.search_enabled || webStatus.fetch_enabled;
                    const active = serverAllowsWeb && webSearchEnabled;
                    const providersHint =
                      webStatus && webStatus.active_providers?.length
                        ? `引擎：${webStatus.active_providers.join(" → ")}`
                        : "支持联网搜索与网页正文抓取";
                    const tip = !serverAllowsWeb
                      ? "服务端已关闭内置联网搜索与网页抓取"
                      : active
                        ? `本轮已开启联网搜索与网页抓取（${providersHint}），点击关闭`
                        : "本轮已关闭联网搜索与网页抓取，点击开启";
                    return (
                      <Tooltip title={tip}>
                        <button
                          type="button"
                          disabled={!serverAllowsWeb}
                          className={`yp-composer-web-toggle${active ? " is-active" : ""}`}
                          aria-pressed={active}
                          onClick={() => setWebSearchEnabled((v) => !v)}
                        >
                          <Globe size={13} />
                          <span>联网</span>
                        </button>
                      </Tooltip>
                    );
                  })()}
                </div>
              </Space>

              <div className="yp-composer-btn-group">
                {live.status === "streaming" ? (
                  <>
                    {draft.trim() || uploadedAttachments.length > 0 ? (
                      <Tooltip title="动态补充上下文 (Enter)">
                        <button
                          type="button"
                          className="yp-send-circle-btn is-ready"
                          aria-label="动态补充上下文"
                          disabled={uploadingFiles || sendingSupplement}
                          onClick={() => void handleComposerSubmit(draft)}
                        >
                          <ArrowUp size={16} strokeWidth={2.25} />
                        </button>
                      </Tooltip>
                    ) : null}
                    <Tooltip title="停止生成 (Esc)">
                      <button
                        type="button"
                        className="yp-send-circle-btn is-stop"
                        aria-label="停止生成"
                        onClick={handleCancelRun}
                      >
                        <Square size={12} fill="currentColor" />
                      </button>
                    </Tooltip>
                  </>
                ) : (
                  <Tooltip
                    title={
                      live.status === "waiting_resume"
                        ? "补充上下文，审批恢复后立即生效 (Enter)"
                        : "发送 (Enter)"
                    }
                  >
                    <button
                      type="button"
                      className={`yp-send-circle-btn${draft.trim() || uploadedAttachments.length > 0 ? " is-ready" : ""}`}
                      aria-label={live.status === "waiting_resume" ? "补充上下文" : "发送消息"}
                      disabled={
                        uploadingFiles ||
                        sendingSupplement ||
                        (!draft.trim() && uploadedAttachments.length === 0)
                      }
                      onClick={() => void handleComposerSubmit(draft)}
                    >
                      <ArrowUp size={16} strokeWidth={2.25} />
                    </button>
                  </Tooltip>
                )}
              </div>
            </div>
          </div>
        </div>
      </section>

      <Modal
        title={previewImage?.name || "图片预览"}
        open={Boolean(previewImage)}
        footer={null}
        onCancel={() => setPreviewImage(null)}
        width={760}
      >
        {previewImage ? (
          <img
            src={previewImage.url}
            alt={previewImage.name}
            style={{ width: "100%", maxHeight: "72vh", objectFit: "contain", borderRadius: 6 }}
          />
        ) : null}
      </Modal>

      {previewArt ? (
        <Suspense fallback={null}>
          <ArtifactPreviewDrawer
            artifact={previewArt}
            artifacts={visibleArtifacts}
            onSelectArtifact={handleOpenArtifact}
            mode={isWideDesktop ? "split" : "drawer"}
            onClose={() => setPreviewArt(null)}
          />
        </Suspense>
      ) : null}

      <Drawer
        title={outlineData ? `文档目录 · ${outlineData.filename}` : "文档目录与解析状态"}
        open={outlineOpen}
        onClose={() => setOutlineOpen(false)}
        width={520}
      >
        <Spin spinning={outlineLoading}>
          {outlineData ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <Space size={6} wrap>
                <Tag>{outlineData.total_chars.toLocaleString()} 字</Tag>
                {outlineData.page_count > 0 ? <Tag>{outlineData.page_count} 页</Tag> : null}
                <Tag>{outlineData.section_count} 个章节/分段</Tag>
                {outlineData.is_long_document ? <Tag color="blue">长文档分段索引</Tag> : null}
                {outlineData.parse_status === "needs_ocr" ? <Tag color="orange">扫描 PDF · 待 OCR</Tag> : null}
                {outlineData.parse_status === "partial_ocr" ? <Tag color="gold">部分扫描页待 OCR</Tag> : null}
                {outlineData.parse_status === "ocr_parsed" ? <Tag color="green">已完成视觉 OCR</Tag> : null}
              </Space>

              {outlineData.is_scanned_pdf ? (
                <div
                  style={{
                    padding: 12,
                    borderRadius: "var(--yp-radius-md)",
                    border: "1px solid var(--yp-color-border)",
                    background: "var(--yp-color-surface-muted)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 10,
                  }}
                >
                  <div style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>
                    {outlineData.scanned_pages.length > 0
                      ? `待识别扫描页：第 ${outlineData.scanned_pages.slice(0, 15).join(", ")} 页${outlineData.scanned_pages.length > 15 ? ` 等共 ${outlineData.scanned_pages.length} 页` : ""}`
                      : "全部扫描页均已完成 OCR 识别"}
                    {outlineData.ocr_pages.length > 0 ? `（已识别 ${outlineData.ocr_pages.length} 页）` : ""}
                  </div>
                  <Space size={8} wrap>
                    <span style={{ fontSize: 12 }}>页码范围：</span>
                    <InputNumber
                      size="small"
                      min={1}
                      max={Math.max(1, outlineData.page_count)}
                      value={ocrStartPage}
                      onChange={(v) => setOcrStartPage(Number(v || 1))}
                      style={{ width: 68 }}
                    />
                    <span>-</span>
                    <InputNumber
                      size="small"
                      min={ocrStartPage}
                      max={Math.max(ocrStartPage, outlineData.page_count)}
                      value={ocrEndPage}
                      onChange={(v) => setOcrEndPage(Number(v || ocrStartPage))}
                      style={{ width: 68 }}
                    />
                    <Button
                      type="primary"
                      size="small"
                      loading={ocrRunning}
                      onClick={() => void handleTriggerAttachmentOcr()}
                    >
                      视觉 OCR 识别（单次最多10页）
                    </Button>
                  </Space>
                </div>
              ) : null}

              <div>
                <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 8 }}>章节 / 分段索引</div>
                {outlineData.sections.length === 0 ? (
                  <Empty description="暂无目录索引" image={Empty.PRESENTED_IMAGE_SIMPLE} />
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    {outlineData.sections.map((sec) => (
                      <div
                        key={sec.section_id}
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 8,
                          padding: "6px 10px",
                          paddingLeft: 10 + Math.max(0, sec.level - 1) * 14,
                          borderRadius: "var(--yp-radius-sm)",
                          border: "1px solid var(--yp-color-border-subtle)",
                          fontSize: 12,
                        }}
                      >
                        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          <span className="yp-mono" style={{ color: "var(--yp-color-text-muted)", marginRight: 6 }}>
                            {sec.section_id}
                          </span>
                          {sec.title}
                        </span>
                        <span className="yp-mono" style={{ flexShrink: 0, fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                          {sec.page_start
                            ? sec.page_end && sec.page_end !== sec.page_start
                              ? `P${sec.page_start}-${sec.page_end} · `
                              : `P${sec.page_start} · `
                            : ""}
                          {sec.char_count}字
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          ) : null}
        </Spin>
      </Drawer>

      <Drawer
        title="运行检查（Run Inspector）"
        open={inspectorOpen}
        onClose={() => setInspectorOpen(false)}
        width={520}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div className="yp-mono" style={{ fontSize: 12, lineHeight: 1.7 }}>
            会话：{currentSessionUid || "-"}
            <br />
            目标 Run：{inspectorTree?.root_run_uid || inspectorRunUid || live.runUid || sessionDetail?.last_run_uid || "-"}
            <br />
            最近事件游标：#{live.lastEventId}
            <br />
            会话累计：{sessionMetrics.turn_count} 轮 · {sessionMetrics.total_duration_ms.toLocaleString()} ms ·{" "}
            {sessionMetrics.total_tokens.toLocaleString()} Token
          </div>

          {inspectorLoading ? (
            <div style={{ padding: "24px 0", textAlign: "center" }}>
              <Spin size="small" />
            </div>
          ) : inspectorTree ? (
            <>
              <div className="yp-inspector-section">
                <div className="yp-inspector-section-title">
                  主 / 子 Agent 执行树（{inspectorTree.runs.length}）
                </div>
                {inspectorTree.runs.map((r) => (
                  <div
                    key={r.run_uid}
                    className="yp-inspector-run-row"
                    style={{ marginLeft: Math.min(r.depth, 3) * 14 }}
                  >
                    <div style={{ minWidth: 0 }}>
                      <div style={{ fontWeight: 500, display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span>
                          {r.run_kind === "subagent" ? "↳ " : ""}
                          {r.agent_name}
                        </span>
                        {r.fallback_used ? (
                          <Tooltip
                            title={`主模型「${r.fallback_from_display_name || "原模型"}」异常（${r.fallback_reason || "服务不可用"}），已自动降级为「${r.model_display_name || r.model_code || "备用模型"}」`}
                          >
                            <Tag color="warning" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                              已降级
                            </Tag>
                          </Tooltip>
                        ) : null}
                      </div>
                      <div className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                        {r.run_uid} · 步数 {r.step_count} · 思考 {r.thinking_mode}
                      </div>
                      {r.error_message ? (
                        <div style={{ fontSize: 11, color: "#dc2626", marginTop: 2 }}>{r.error_message}</div>
                      ) : null}
                    </div>
                    <StatusBadge value={r.state} />
                  </div>
                ))}
              </div>

              {inspectorTree.team && inspectorTree.team.name ? (
                <div className="yp-inspector-section">
                  <div className="yp-inspector-section-title">
                    激活智能体团队 · {inspectorTree.team.name}
                  </div>
                  <div className="yp-inspector-run-row" style={{ flexDirection: "column", alignItems: "flex-start", gap: 6 }}>
                    <Space size={6} wrap>
                      <Tag
                        color={
                          (TEAM_MODE_LABELS[inspectorTree.team.collaboration_mode || "coordinator"] || TEAM_MODE_LABELS.coordinator)
                            .color
                        }
                        style={{ marginInlineEnd: 0 }}
                      >
                        {
                          (TEAM_MODE_LABELS[inspectorTree.team.collaboration_mode || "coordinator"] || TEAM_MODE_LABELS.coordinator)
                            .label
                        }
                      </Tag>
                      {inspectorTree.team.reviewer_agent_name ? (
                        <Tag color="gold" style={{ marginInlineEnd: 0 }}>
                          质检审核官：{inspectorTree.team.reviewer_agent_name}（最多返工 {inspectorTree.team.max_review_rounds ?? 1} 轮）
                        </Tag>
                      ) : null}
                    </Space>
                    {inspectorTree.team.members?.length ? (
                      <Space size={4} wrap>
                        {inspectorTree.team.members.map((m) => (
                          <Tag key={m.agent_uid} color={m.role_kind === "reviewer" ? "gold" : "default"} style={{ marginInlineEnd: 0 }}>
                            {m.role_title || m.name}
                          </Tag>
                        ))}
                      </Space>
                    ) : null}
                    {inspectorTree.team.sop_steps?.length ? (
                      <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                        SOP 顺序：{inspectorTree.team.sop_steps.map((s) => s.title).join(" → ")}
                      </div>
                    ) : null}
                  </div>
                </div>
              ) : null}

              {inspectorTree.subagent_routing && (inspectorTree.subagent_routing.items?.length || 0) > 0 ? (
                <div className="yp-inspector-section">
                  <div className="yp-inspector-section-title">
                    子 Agent 路由决策（@ 点名 {inspectorTree.subagent_routing.pinned_count || 0} · 推荐{" "}
                    {inspectorTree.subagent_routing.recommended_uids?.length || 0} · 候选{" "}
                    {inspectorTree.subagent_routing.selected_count || 0}）
                  </div>
                  {(inspectorTree.subagent_routing.items || []).map((item) => {
                    const meta = item.pinned
                      ? { label: "用户 @ 点名", color: "blue" }
                      : item.recommended
                        ? { label: "自动匹配", color: "green" }
                        : { label: "语义候选", color: "default" };
                    return (
                      <div key={item.agent_uid} className="yp-inspector-run-row">
                        <div style={{ minWidth: 0 }}>
                          <Space size={6} wrap>
                            <span style={{ fontWeight: 500 }}>{item.name}</span>
                            <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
                              {meta.label}
                            </Tag>
                          </Space>
                          {item.match_reasons?.length ? (
                            <div style={{ fontSize: 11, color: "var(--yp-color-text-muted)", marginTop: 2 }}>
                              {item.match_reasons.join(" · ")}
                            </div>
                          ) : null}
                        </div>
                        <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                          @{item.code}
                        </span>
                      </div>
                    );
                  })}
                </div>
              ) : null}

              {inspectorTree.mcp_routing ? (
                <div className="yp-inspector-section">
                  <div className="yp-inspector-section-title">
                    MCP 路由决策（必选 {inspectorTree.mcp_routing.pinned_count} · 自动匹配{" "}
                    {inspectorTree.mcp_routing.auto_matched_count} · 跳过 {inspectorTree.mcp_routing.skipped_count}）
                  </div>
                  {inspectorTree.mcp_routing.items.length === 0 ? (
                    <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                      本轮未命中需要挂载的外部 MCP（零额外握手开销）
                    </div>
                  ) : (
                    inspectorTree.mcp_routing.items.map((item) => {
                      const srcMap: Record<string, { label: string; color?: string }> = {
                        pinned_user: { label: "手动勾选", color: "blue" },
                        agent_bound: { label: "Agent 绑定", color: "purple" },
                        auto_matched: { label: "自动匹配", color: "green" },
                      };
                      const meta = srcMap[item.match_source] || { label: item.match_source };
                      return (
                        <div key={item.mcp_uid} className="yp-inspector-run-row">
                          <div style={{ minWidth: 0 }}>
                            <Space size={6} wrap>
                              <span style={{ fontWeight: 500 }}>{item.name}</span>
                              <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
                                {meta.label}
                              </Tag>
                            </Space>
                            {item.match_reasons?.length ? (
                              <div style={{ fontSize: 11, color: "var(--yp-color-text-muted)", marginTop: 2 }}>
                                {item.match_reasons.join(" · ")}
                              </div>
                            ) : null}
                          </div>
                          <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                            {item.code}
                          </span>
                        </div>
                      );
                    })
                  )}
                </div>
              ) : null}

              {inspectorTree.kb_routing ? (
                <div className="yp-inspector-section">
                  <div className="yp-inspector-section-title">
                    知识库路由决策（必选 {inspectorTree.kb_routing.pinned_count} · 自动匹配{" "}
                    {inspectorTree.kb_routing.auto_matched_count} · 跳过 {inspectorTree.kb_routing.skipped_count}）
                  </div>
                  {inspectorTree.kb_routing.items.length === 0 ? (
                    <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                      本轮未命中需要挂载的知识库（不注入检索工具）
                    </div>
                  ) : (
                    inspectorTree.kb_routing.items.map((item) => {
                      const srcMap: Record<string, { label: string; color?: string }> = {
                        pinned_user: { label: "手动勾选", color: "blue" },
                        agent_bound: { label: "Agent 绑定", color: "purple" },
                        auto_matched: { label: "自动匹配", color: "green" },
                      };
                      const meta = srcMap[item.match_source] || { label: item.match_source };
                      return (
                        <div key={item.kb_uid} className="yp-inspector-run-row">
                          <div style={{ minWidth: 0 }}>
                            <Space size={6} wrap>
                              <span style={{ fontWeight: 500 }}>{item.name}</span>
                              <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
                                {meta.label}
                              </Tag>
                            </Space>
                            {item.match_reasons?.length ? (
                              <div style={{ fontSize: 11, color: "var(--yp-color-text-muted)", marginTop: 2 }}>
                                {item.match_reasons.join(" · ")}
                              </div>
                            ) : null}
                          </div>
                          <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                            {item.code}
                          </span>
                        </div>
                      );
                    })
                  )}
                </div>
              ) : null}

              {inspectorTree.skill_routing ? (
                <div className="yp-inspector-section">
                  <div className="yp-inspector-section-title">
                    技能路由决策（必选 {inspectorTree.skill_routing.pinned_count} · 自动匹配{" "}
                    {inspectorTree.skill_routing.auto_matched_count} · 跳过 {inspectorTree.skill_routing.skipped_count}）
                  </div>
                  {inspectorTree.skill_routing.items.length === 0 ? (
                    <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                      本轮未命中需要挂载的技能（零额外指令开销）
                    </div>
                  ) : (
                    inspectorTree.skill_routing.items.map((item) => {
                      const srcMap: Record<string, { label: string; color?: string }> = {
                        pinned_user: { label: "手动勾选", color: "blue" },
                        agent_bound: { label: "Agent 绑定", color: "purple" },
                        auto_matched: { label: "自动匹配", color: "green" },
                      };
                      const meta = srcMap[item.match_source] || { label: item.match_source };
                      return (
                        <div key={item.skill_uid} className="yp-inspector-run-row">
                          <div style={{ minWidth: 0 }}>
                            <Space size={6} wrap>
                              <span style={{ fontWeight: 500 }}>{item.name}</span>
                              <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
                                {meta.label}
                              </Tag>
                              <Tag style={{ marginInlineEnd: 0 }}>
                                {item.load_mode === "always_inject" ? "常驻" : "按需"}
                              </Tag>
                            </Space>
                            {item.match_reasons?.length ? (
                              <div style={{ fontSize: 11, color: "var(--yp-color-text-muted)", marginTop: 2 }}>
                                {item.match_reasons.join(" · ")}
                              </div>
                            ) : null}
                          </div>
                          <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                            {item.code}
                          </span>
                        </div>
                      );
                    })
                  )}
                </div>
              ) : null}

              {inspectorTree.tool_routing ? (
                <div className="yp-inspector-section">
                  <div className="yp-inspector-section-title">
                    自定义工具路由（必选 {inspectorTree.tool_routing.pinned_count} · 自动匹配{" "}
                    {inspectorTree.tool_routing.auto_matched_count} · 跳过 {inspectorTree.tool_routing.skipped?.length || 0}）
                  </div>
                  {inspectorTree.tool_routing.selected.length === 0 ? (
                    <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                      本轮未命中需要挂载的自定义工具（零额外工具开销）
                    </div>
                  ) : (
                    inspectorTree.tool_routing.selected.map((item) => {
                      const srcMap: Record<string, { label: string; color?: string }> = {
                        pinned_user: { label: "手动勾选", color: "blue" },
                        agent_bound: { label: "Agent 绑定", color: "purple" },
                        auto_matched: { label: "自动匹配", color: "green" },
                      };
                      const meta = srcMap[item.match_source] || { label: item.match_source };
                      const typeLabel =
                        item.execution_type === "python_script"
                          ? "Python"
                          : item.execution_type === "shell_script"
                            ? "Shell"
                            : "HTTP";
                      return (
                        <div key={item.tool_uid} className="yp-inspector-run-row">
                          <div style={{ minWidth: 0 }}>
                            <Space size={6} wrap>
                              <span style={{ fontWeight: 500 }}>{item.name}</span>
                              <Tag style={{ marginInlineEnd: 0 }}>{typeLabel}</Tag>
                              <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
                                {meta.label}
                              </Tag>
                              {item.requires_approval ? (
                                <Tag color="orange" style={{ marginInlineEnd: 0 }}>
                                  需审批
                                </Tag>
                              ) : null}
                            </Space>
                            {item.match_reasons?.length ? (
                              <div style={{ fontSize: 11, color: "var(--yp-color-text-muted)", marginTop: 2 }}>
                                {item.match_reasons.join(" · ")}
                              </div>
                            ) : null}
                          </div>
                          <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                            {item.code}
                          </span>
                        </div>
                      );
                    })
                  )}
                </div>
              ) : null}

              {inspectorTree.plan_tasks.length > 0 ? (
                <div className="yp-inspector-section">
                  <div className="yp-inspector-section-title">
                    任务拆解（{inspectorTree.plan_tasks.length}）
                  </div>
                  {(() => {
                    const nameMap = new Map(inspectorTree.runs.map((r) => [r.run_uid, r.agent_name]));
                    const grouped = new Map<string, PlanTaskItem[]>();
                    for (const t of inspectorTree.plan_tasks) {
                      const list = grouped.get(t.run_uid) || [];
                      list.push(t);
                      grouped.set(t.run_uid, list);
                    }
                    return Array.from(grouped.entries()).map(([rUid, tasks]) => (
                      <PlanChecklist
                        key={rUid}
                        title={`${nameMap.get(rUid) || "Agent"} (${rUid})`}
                        tasks={tasks}
                      />
                    ));
                  })()}
                </div>
              ) : null}

              {inspectorTree.tool_invocations.length > 0 ? (
                <div className="yp-inspector-section">
                  <div className="yp-inspector-section-title">
                    工具调用审计（{inspectorTree.tool_invocations.length}）
                  </div>
                  {inspectorTree.tool_invocations.map((inv) => (
                    <div key={inv.invocation_uid} className="yp-inspector-tool-row">
                      <div className="yp-inspector-tool-head">
                        <Space size={6}>
                          <Wrench size={12} />
                          <span className="yp-mono" style={{ fontWeight: 500 }}>
                            {inv.tool_name}
                          </span>
                          <Tag style={{ marginInlineEnd: 0 }}>{inv.tool_source}</Tag>
                        </Space>
                        <Space size={6}>
                          {typeof inv.duration_ms === "number" ? (
                            <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                              {formatDurationMs(inv.duration_ms)}
                            </span>
                          ) : null}
                          <StatusBadge value={inv.state} />
                        </Space>
                      </div>
                      {inv.error_message ? (
                        <div className="yp-inspector-tool-preview" style={{ color: "#dc2626" }}>
                          {inv.error_message}
                        </div>
                      ) : inv.result_preview ? (
                        <div className="yp-inspector-tool-preview">{inv.result_preview}</div>
                      ) : null}
                    </div>
                  ))}
                </div>
              ) : null}

              {inspectorTree.artifacts.length > 0 ? (
                <div className="yp-inspector-section">
                  <div className="yp-inspector-section-title">关联产物（{inspectorTree.artifacts.length}）</div>
                  <Space wrap>
                    {inspectorTree.artifacts.map((art) => (
                      <Button
                        key={art.artifact_uid}
                        size="small"
                        icon={<FileText size={13} />}
                        onClick={() => handleOpenArtifact(art)}
                      >
                        {art.name}
                      </Button>
                    ))}
                  </Space>
                </div>
              ) : null}
            </>
          ) : (
            Object.values(live.plans).map((plan) => (
              <PlanChecklist key={plan.run_uid} title={`${plan.agent_name} (${plan.run_uid})`} tasks={plan.tasks} />
            ))
          )}
        </div>
      </Drawer>

      <Drawer
        title={
          previewCitation ? (
            <Space size={8}>
              <span className="yp-cite-badge" style={{ margin: 0 }}>
                {previewCitation.citation_index}
              </span>
              <span>《{previewCitation.doc_title}》</span>
            </Space>
          ) : (
            "知识库原文预览"
          )
        }
        open={Boolean(previewCitation)}
        onClose={() => setPreviewCitation(null)}
        width={660}
      >
        {previewCitation ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <div className="yp-inspector-section" style={{ gap: 6 }}>
              {previewCitation.section_title ? (
                <div style={{ fontWeight: 600, fontSize: 14 }}>{previewCitation.section_title}</div>
              ) : null}
              <Space size={6} wrap>
                <Tag color="green" style={{ marginInlineEnd: 0 }}>
                  {previewCitation.kb_name}
                </Tag>
                <Tag className="yp-mono" style={{ marginInlineEnd: 0 }}>
                  {previewCitation.filename} · #{previewCitation.chunk_index}
                </Tag>
                <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                  综合 {previewCitation.score.toFixed(3)}
                  {typeof previewCitation.semantic_score === "number"
                    ? ` · 语义 ${previewCitation.semantic_score.toFixed(3)}`
                    : ""}
                  {typeof previewCitation.keyword_score === "number"
                    ? ` · 关键词 ${previewCitation.keyword_score.toFixed(3)}`
                    : ""}
                </span>
              </Space>
            </div>

            {loadingPreviewChunks ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <div className="yp-cite-chunk-card yp-cite-chunk-card--active">
                  <Space size={6}>
                    <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                      引用命中段落 · #{previewCitation.chunk_index}
                    </Tag>
                  </Space>
                  <div style={{ fontSize: 13, lineHeight: 1.7, whiteSpace: "pre-wrap" }}>
                    {previewCitation.content_text}
                  </div>
                </div>
                <div style={{ textAlign: "center", padding: "8px 0", color: "var(--yp-color-text-muted)", fontSize: 12 }}>
                  <Spin size="small" /> 正在加载完整文档上下文...
                </div>
              </div>
            ) : previewDocChunks.length > 0 ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  文档全文共 {previewDocChunks.length} 个段落，已自动定位并高亮本次引用来源：
                </div>
                {previewDocChunks.map((ch) => {
                  const isHit =
                    ch.chunk_uid === previewCitation.chunk_uid || ch.chunk_index === previewCitation.chunk_index;
                  return (
                    <div
                      key={ch.chunk_uid}
                      ref={isHit ? activeCiteChunkRef : undefined}
                      className={`yp-cite-chunk-card${isHit ? " yp-cite-chunk-card--active" : ""}`}
                    >
                      <Space size={6}>
                        <Tag color={isHit ? "blue" : "default"} className="yp-mono" style={{ marginInlineEnd: 0 }}>
                          #{ch.chunk_index}
                        </Tag>
                        {isHit ? (
                          <Tag color="green" style={{ marginInlineEnd: 0 }}>
                            本次引用段落
                          </Tag>
                        ) : null}
                      </Space>
                      <div style={{ fontSize: 13, lineHeight: 1.7, whiteSpace: "pre-wrap" }}>{ch.content_text}</div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="yp-cite-chunk-card yp-cite-chunk-card--active">
                <Tag color="blue" className="yp-mono" style={{ alignSelf: "flex-start", marginInlineEnd: 0 }}>
                  #{previewCitation.chunk_index} · 引用原文
                </Tag>
                <div style={{ fontSize: 13, lineHeight: 1.7, whiteSpace: "pre-wrap" }}>
                  {previewCitation.content_text}
                </div>
              </div>
            )}
          </div>
        ) : null}
      </Drawer>

      <PromptTemplateManagerModal
        open={templateModalOpen}
        startInCreate={templateModalStartInCreate}
        mentionableAgents={mentionableAgents}
        onClose={() => setTemplateModalOpen(false)}
        onApplyTemplate={handleApplyPromptTemplate}
        onChanged={() => void loadPromptTemplates()}
      />

      <SessionShareModal
        open={shareModalOpen}
        sessionUid={currentSessionUid}
        sessionTitle={sessionDetail?.title || null}
        onClose={() => setShareModalOpen(false)}
      />
    </div>
  );
}
