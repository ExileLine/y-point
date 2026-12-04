import { Input } from "antd";
import type { TextAreaProps } from "antd/es/input";

export default function ConversationInput({ onSubmit, canSubmit, ...props }: Omit<TextAreaProps, "onKeyDown" | "onPressEnter"> & {
  onSubmit: () => void;
  canSubmit: boolean;
}) {
  return <Input.TextArea {...props} maxLength={32768} onKeyDown={event => {
    if (event.key !== "Enter" || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat && canSubmit) onSubmit();
  }} />;
}
