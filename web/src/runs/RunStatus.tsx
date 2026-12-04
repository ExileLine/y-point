import { Tag } from "antd";
import { runLabels } from "./run-view";

export default function RunStatus({ state }: { state: string }) {
  const color = state === "completed" ? "success" : ["failed", "timed_out"].includes(state) ? "error"
    : state === "waiting_for_approval" ? "warning" : state === "cancelled" ? "default" : "processing";
  return <Tag className="trace-status" color={color}>{runLabels[state] ?? state}</Tag>;
}
