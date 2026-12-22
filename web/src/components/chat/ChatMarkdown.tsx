import { Tooltip } from "antd";
import { Check, ChevronRight, Copy, FileText } from "lucide-react";
import { isValidElement, memo, type ReactNode, useMemo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import type { ArtifactMeta, KbCitationItem, MessagePartItem } from "../../api";
import { isSafeHref, sanitizeAssistantMarkdown } from "../../utils/sanitize";

export const EMPTY_CITATIONS: KbCitationItem[] = [];
export const EMPTY_ARTIFACTS: ArtifactMeta[] = [];

const HIGH_FREQ_DELTA_EVENT_TYPES = new Set([
  "TEXT_MESSAGE_CONTENT",
  "REASONING_MESSAGE_CONTENT",
  "TOOL_CALL_ARGS",
]);

export interface BufferedAgUiEvent {
  ev: Record<string, unknown>;
  evId?: number;
}

export interface RafEventBatcher {
  push: (ev: Record<string, unknown>, evId?: number) => void;
  flush: () => void;
  cancel: () => void;
}

/**
 * 将高频流式增量事件（文本/思考/工具参数 delta）按浏览器动画帧（~16ms）合并提交，
 * 边界/状态切换事件立即同步刷新，兼顾 60fps 流畅度与状态机零延迟。
 */
export function createRafEventBatcher(options: {
  isActive: () => boolean;
  onFlush: (batch: BufferedAgUiEvent[]) => void;
}): RafEventBatcher {
  const queue: BufferedAgUiEvent[] = [];
  let rafHandle: number | null = null;
  let timerHandle: ReturnType<typeof setTimeout> | null = null;

  const cancelScheduled = () => {
    if (rafHandle !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(rafHandle);
      rafHandle = null;
    }
    if (timerHandle !== null) {
      clearTimeout(timerHandle);
      timerHandle = null;
    }
  };

  const flush = () => {
    cancelScheduled();
    if (queue.length === 0) {
      return;
    }
    const batch = queue.splice(0, queue.length);
    if (!options.isActive()) {
      return;
    }
    options.onFlush(batch);
  };

  const scheduleFlush = () => {
    if (rafHandle !== null || timerHandle !== null) {
      return;
    }
    if (typeof requestAnimationFrame === "function") {
      rafHandle = requestAnimationFrame(() => {
        rafHandle = null;
        flush();
      });
    } else {
      timerHandle = setTimeout(() => {
        timerHandle = null;
        flush();
      }, 16);
    }
  };

  const push = (ev: Record<string, unknown>, evId?: number) => {
    if (!options.isActive()) {
      return;
    }
    queue.push({ ev, evId });
    const evType = typeof ev.type === "string" ? ev.type : "";
    if (HIGH_FREQ_DELTA_EVENT_TYPES.has(evType)) {
      scheduleFlush();
    } else {
      flush();
    }
  };

  const cancel = () => {
    cancelScheduled();
    queue.length = 0;
  };

  return { push, flush, cancel };
}

export async function copyToClipboard(text: string): Promise<boolean> {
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

export function extractMessageCitations(parts?: MessagePartItem[] | null): KbCitationItem[] {
  if (!parts || parts.length === 0) {
    return EMPTY_CITATIONS;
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
  return result.length > 0 ? result : EMPTY_CITATIONS;
}

/** 仅在非代码块区域将匹配已有编号的 [N] 转为可拦截锚点 [[N]](#yp-cite-N)。 */
export function injectCitationLinks(markdown: string, citations: KbCitationItem[]): string {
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

export function MarkdownCodeBlock({ language, codeText }: { language: string; codeText: string }) {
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

export const MarkdownWithCitations = memo(function MarkdownWithCitations({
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
            /^\/(inbox|teams|automations|runs|sandbox|agents|chat|models|tools|skills|knowledge-bases|api-keys|users)(\/|\?|$)/i.test(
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
});

export const TurnArtifactCards = memo(function TurnArtifactCards({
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
});
