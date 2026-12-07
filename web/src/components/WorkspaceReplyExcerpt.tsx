import { useEffect, useRef } from "react";
import { Button } from "antd";

export type WorkspaceExcerpt = { source_id: string; start: number; end: number };
export type WorkspaceExcerptSelection = WorkspaceExcerpt & { dismiss: () => void };

export default function WorkspaceReplyExcerpt({ text, selection }: { text: string; selection: WorkspaceExcerptSelection }) {
  const mark = useRef<HTMLElement>(null);
  // The server measures Python string offsets in Unicode code points.
  const characters = Array.from(text);
  const { start, end, dismiss } = selection;
  const valid = Number.isInteger(start) && Number.isInteger(end) && start >= 0 && end > start && end <= characters.length;

  useEffect(() => {
    if (!valid) return;
    mark.current?.focus({ preventScroll: true });
    mark.current?.scrollIntoView({ block: "center" });
  }, [selection, valid]);

  return <>
    <Button size="small" type="link" onClick={dismiss}>返回格式化回复</Button>
    <div className="workspace-reply-source" aria-label="成员原答">
      {valid ? <>{characters.slice(0, start).join("")}<mark ref={mark} tabIndex={-1}>{characters.slice(start, end).join("")}</mark>
        {characters.slice(end).join("")}</> : text}
    </div>
  </>;
}
