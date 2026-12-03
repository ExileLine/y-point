import { useEffect, useState } from "react";
import { Alert, Button, Spin } from "antd";
import { Bot, Square } from "lucide-react";
import { emptyProcess, observeProcess, processAnswer, reduceProcess } from "../ag-ui";
import { cancelRun, getRun, request, type SessionMessage, type SessionRun } from "../api";
import { mergeRunSnapshot, pollVisible, terminalRunStates } from "../run-diagnostics";
import MessageActions from "./MessageActions";
import { MessageContent } from "./MessageContent";
import MessageFiles from "./MessageFiles";
import RunActivity from "./RunActivity";
import RunApproval from "./RunApproval";
import RunDiagnosticStatus from "./RunDiagnosticStatus";
import RunMetrics from "./RunMetrics";
import StreamingMessage from "./StreamingMessage";

type RunMessage = Pick<SessionMessage, "role" | "content" | "attachments" | "artifacts">;

export default function WorkspaceModelReply({ runId, path, modelName, state, onState }: {
  runId: string; path: string; modelName: string; state: string;
  onState: (runId: string, state: string) => void;
}) {
  const [process, setProcess] = useState(emptyProcess);
  const [run, setRun] = useState<SessionRun>();
  const [messages, setMessages] = useState<RunMessage[]>([]);
  const [error, setError] = useState("");
  const [messagesError, setMessagesError] = useState("");
  const [revision, refresh] = useState(0);
  const [cancelling, setCancelling] = useState(false);
  const current = run && terminalRunStates.has(run.state) ? run.state : terminalRunStates.has(state) ? state : run?.state ?? state;
  const live = !terminalRunStates.has(current);
  const runPath = "/runs/" + encodeURIComponent(runId);

  useEffect(() => {
    let next = emptyProcess();
    return observeProcess(runId, {
      onFrame: frame => {
        next = reduceProcess(next, frame);
        setProcess(next);
      },
      onRun: result => {
        setRun(old => old ? mergeRunSnapshot(old, result) : result);
        onState(runId, result.state);
      },
      onDenied: () => {
        setMessages([]);
        setProcess(emptyProcess());
        setError("本轮对话不可访问");
      },
    }, live);
  }, [runId, live, onState]);

  useEffect(() => {
    if (!live) return;
    const poll = pollVisible(async signal => {
      try {
        const result = await getRun(runId, signal);
        if (!signal.aborted) {
          setRun(old => old ? mergeRunSnapshot(old, result) : result);
          onState(runId, result.state);
        }
      } catch {
        // 主对话和事件流也会同步状态。
      }
    }, 5000);
    return poll.stop;
  }, [runId, live, onState]);

  useEffect(() => {
    const controller = new AbortController();
    request<RunMessage[]>(runPath + "/messages", { signal: controller.signal }).then(items => {
      if (!controller.signal.aborted) { setMessages(items); setMessagesError(""); }
    }).catch(failure => {
      if (!controller.signal.aborted) setMessagesError(failure instanceof Error ? failure.message : "本轮消息加载失败");
    });
    return () => controller.abort();
  }, [runPath, live, revision]);

  async function stop() {
    setCancelling(true);
    setError("");
    try {
      const next = await cancelRun(runId);
      setRun(old => old ? mergeRunSnapshot(old, next) : next);
      onState(runId, next.state);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "取消失败");
    } finally {
      setCancelling(false);
    }
  }

  const reply = messages.find(item => item.role === "assistant");
  const text = reply?.content || processAnswer(process);
  return <>
    <MessageFiles files={messages.find(item => item.role === "user")?.attachments ?? []} />
    <div className="session-message session-message-assistant workspace-model-reply">
      <div className="session-message-avatar"><Bot size={18} /></div>
      <div className="session-message-main">
        <div className="session-message-meta"><strong>{modelName}</strong><span className="session-message-model">普通对话</span></div>
        {error && <Alert type="error" showIcon message={error} />}
        {messagesError && <Alert type="error" showIcon message={messagesError} action={<Button size="small" onClick={() => refresh(value => value + 1)}>重试</Button>} />}
        {current === "queued" ? <Spin size="small" aria-label="等待回复" /> : <RunActivity state={process} runId={runId} active={live} />}
        {!live && current !== "completed" && <Alert type="warning" showIcon message={
          current === "cancelled" ? "本轮已取消" : current === "timed_out" ? "本轮运行超时" : "本轮回复未完成"
        } />}
        {text && <>
          <div className="session-message-content">{live ? <StreamingMessage runId={runId} text={text} /> : <MessageContent text={text} runId={runId} />}</div>
          <MessageActions text={text} assistant />
        </>}
        <MessageFiles files={reply?.artifacts ?? []} generated />
        {current === "waiting_for_approval" && <RunApproval runId={runId} onRefreshRun={() => refresh(value => value + 1)}
          onResume={async (approvalId, decision, decisions) => {
            await request(path + runPath + "/approval", {
              method: "POST", body: JSON.stringify({ approval_id: approvalId, decision, decisions }),
            });
          }} />}
        {run && <RunMetrics run={run} active={live} />}
        {live && <div className="sessions-run-status">
          {run && <RunDiagnosticStatus run={run} />}
          <Button size="small" icon={<Square size={13} />} loading={cancelling} disabled={current === "cancel_requested"} onClick={() => void stop()}>取消</Button>
        </div>}
      </div>
    </div>
  </>;
}
