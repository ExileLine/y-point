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
