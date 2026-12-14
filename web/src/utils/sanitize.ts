/** 判断超链接 href 是否属于安全协议（阻断 javascript: / vbscript: / data: 等危险协议）。 */
export function isSafeHref(href: string | undefined): boolean {
  if (!href) return false;
  const trimmed = href.trim();
  if (!trimmed) return false;
  if (trimmed.startsWith("#")) return true;
  if (trimmed.startsWith("/") && !trimmed.startsWith("//")) return true;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "http:" || parsed.protocol === "https:" || parsed.protocol === "mailto:";
  } catch {
    return false;
  }
}

/** 清理 docx-preview 渲染出的 DOM，移除潜在嵌入式脚本/iframe 并清洗不安全超链接。 */
export function sanitizeDocxContainer(container: HTMLElement): void {
  const dangerousNodes = container.querySelectorAll("script, iframe, object, embed, base, meta");
  dangerousNodes.forEach((node) => node.remove());

  const links = container.querySelectorAll("a[href]");
  links.forEach((el) => {
    const href = el.getAttribute("href") || undefined;
    if (!isSafeHref(href)) {
      el.removeAttribute("href");
      return;
    }
    if (href && !href.trim().startsWith("#")) {
      el.setAttribute("target", "_blank");
      el.setAttribute("rel", "noopener noreferrer");
    }
  });
}

const CODE_SEGMENT_RE = /^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?\n[ \t]{0,3}\1[ \t]*(?=\r?\n|$)|`[^`\n]+`/gm;
const EMPTY_THINK_BLOCK_RE = /<(?:think|thought)>\s*<\/(?:think|thought)>[ \t]*\r?\n?/gi;
const COMPLETE_TOOL_CALL_BLOCK_RE =
  /<tool_call>\s*(?:\{[\s\S]*?\}|<function=[\s\S]*?<\/function>)\s*<\/tool_call>[ \t]*\r?\n?/gi;
const COMPLETE_TOOL_CALLS_BLOCK_RE = /<tool_calls>\s*\[[\s\S]*?\]\s*<\/tool_calls>[ \t]*\r?\n?/gi;
const COMPLETE_XML_FUNCTION_BLOCK_RE = /<function=[^>\n]+>[\s\S]*?<\/function>[ \t]*\r?\n?/gi;
const COMPLETE_XML_INVOKE_BLOCK_RE = /<invoke\b[^>\n]*>[\s\S]*?<\/invoke>[ \t]*\r?\n?/gi;
const ORPHAN_PROTOCOL_TAG_RE =
  /(?:<\/?tool_calls?>|<\|\/?tool_call(?:_start|_end)?\|>|<\|tool_calls_section_(?:begin|end)\|>|<｜tool▁calls?▁(?:begin|end)｜>|<\/?tool_response>|<\|\/?tool_response\|>|<\/?function_calls>|<\/(?:function|parameter|invoke)>|<\/?(?:think|thought)>|<\|(?:im_end|im_start|endoftext|eot_id|end_of_text)\|>|<｜(?:end|begin)▁of▁sentence｜>)[ \t]*\r?\n?/gi;

function cleanProseSegment(seg: string): string {
  return seg
    .replace(EMPTY_THINK_BLOCK_RE, "")
    .replace(COMPLETE_TOOL_CALL_BLOCK_RE, "")
    .replace(COMPLETE_TOOL_CALLS_BLOCK_RE, "")
    .replace(COMPLETE_XML_FUNCTION_BLOCK_RE, "")
    .replace(COMPLETE_XML_INVOKE_BLOCK_RE, "")
    .replace(ORPHAN_PROTOCOL_TAG_RE, "")
    .replace(/\n{3,}/g, "\n\n");
}

/** 清洗助手 Markdown 或思考文本中由模型/网关泄漏的协议标签（如 <tool_call> / </think> / <|im_end|>），完整保留围栏代码块（含 4+ 反引号嵌套）与行内代码内容。 */
export function sanitizeAssistantMarkdown(text: string | null | undefined): string {
  if (!text) return "";
  const out: string[] = [];
  let lastEnd = 0;
  CODE_SEGMENT_RE.lastIndex = 0;
  let match: RegExpExecArray | null = CODE_SEGMENT_RE.exec(text);
  while (match !== null) {
    const start = match.index;
    const end = start + match[0].length;
    if (start > lastEnd) {
      out.push(cleanProseSegment(text.slice(lastEnd, start)));
    }
    out.push(match[0]);
    lastEnd = end;
    match = CODE_SEGMENT_RE.exec(text);
  }
  if (lastEnd < text.length) {
    out.push(cleanProseSegment(text.slice(lastEnd)));
  }
  return out.join("").replace(/^[\r\n]+/, "");
}
