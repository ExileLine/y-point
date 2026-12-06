import { useState } from "react";
import { Alert, Button, Input, Space } from "antd";
import type { HumanPause } from "../api";

export default function RunPause({ pause, busy, onResume }: {
  pause: HumanPause;
  busy: boolean;
  onResume: (instruction: string, skipTools?: boolean) => Promise<void>;
}) {
  const [instruction, setInstruction] = useState("");

  if (pause.status === "requested") return <Alert showIcon type="info" message="将在下一个安全节点暂停" />;
  if (pause.status === "ready") return <Alert showIcon type="info" message="已确认，等待执行器继续" />;
  if (pause.status !== "waiting") return null;

  const asking = pause.boundary === "ask_user";
  const beforeTools = pause.boundary === "before_tools";
  return <section className="run-approval" aria-label="人工暂停">
    <Alert showIcon type="warning" message={asking ? pause.question : beforeTools ? "已在工具派发前暂停" : "已在模型请求前暂停"}
      description={beforeTools ? `待派发工具 ${pause.tool_names.join("、")}` : undefined} />
    <label htmlFor="pause-instruction">{asking ? "回答 Agent" : "补充指示"}</label>
    <Input.TextArea id="pause-instruction" value={instruction} maxLength={4000} autoSize={{ minRows: 2, maxRows: 5 }}
      disabled={busy} onChange={event => setInstruction(event.target.value)} />
    <Space wrap>
      <Button type="primary" disabled={asking && !instruction.trim()} loading={busy} onClick={() => void onResume(instruction)}>
        {asking ? "提交答复" : beforeTools ? "继续当前计划" : "继续运行"}
      </Button>
      {beforeTools && <Button disabled={!instruction.trim()} loading={busy} onClick={() => void onResume(instruction, true)}>撤下待派发工具并重新规划</Button>}
    </Space>
  </section>;
}
