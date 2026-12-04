import { Button } from "antd";
import { GitBranch } from "lucide-react";
import { CopyButton } from "./MessageContent";

export default function MessageActions({ text, onBranch, copyLabel = "复制消息" }: {
  text: string; onBranch?: () => void; copyLabel?: string;
}) {
  return <div className="session-message-actions" role="group" aria-label="消息操作">
    <CopyButton text={text} label={copyLabel} />
    {onBranch && <Button type="link" size="small" icon={<GitBranch size={14} />} onClick={onBranch}>从此轮新建分支</Button>}
  </div>;
}
