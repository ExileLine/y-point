import { useEffect, useState } from "react";
import { observeProcess } from "../ag-ui";
import { ApiError, getRun, getRunCalls, type RunCall, type SessionRun } from "../api";
import { mergeRunSnapshot, pollVisible, terminalRunStates } from "../run-diagnostics";
import { mergeTraceNodes, recordTraceFrame, type TraceEvents, type TraceNode } from "./run-view";

export function useRunTrace(id: string) {
  const [run, setRun] = useState<SessionRun>();
  const [events, setEvents] = useState<{ nodes: TraceNode[]; start?: number }>({ nodes: [] });
  const [error, setError] = useState("");
  const [detailError, setDetailError] = useState("");
  const [callsError, setCallsError] = useState("");
  const [stream, setStream] = useState<"loading" | "ready" | "retry">("loading");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const trace: TraceEvents = { nodes: new Map(), redacted: new Set() };
    let calls: RunCall[] = [];
    let latest: SessionRun | undefined;
    let animation = 0;
    let stop: (() => void) | undefined;
    let poll: ReturnType<typeof pollVisible> | undefined;
    let readingCalls = false;
    let readCallsAgain = false;
    const denied = (failure: unknown) => failure instanceof ApiError && [401, 403, 404].includes(failure.status);
    function close() {
      controller.abort();
      stop?.();
      poll?.stop();
      cancelAnimationFrame(animation);
    }
    function revoke() {
      close();
      setRun(undefined);
      setEvents({ nodes: [] });
      setError("运行记录不存在或不可访问");
    }
    function publishEvents() {
      if (animation || controller.signal.aborted) return;
      animation = requestAnimationFrame(() => {
        animation = 0;
        setEvents({ nodes: mergeTraceNodes(trace, calls), start: trace.startedAt });
      });
    }
    async function readCalls() {
      if (controller.signal.aborted) return;
      if (readingCalls) { readCallsAgain = true; return; }
      readingCalls = true;
      try {
        const next = await getRunCalls(id, controller.signal);
        if (controller.signal.aborted) return;
        calls = next;
        setCallsError("");
        publishEvents();
      } catch (failure) {
        if (controller.signal.aborted) return;
        if (denied(failure)) revoke();
        else setCallsError("调用记录暂时无法读取");
      } finally {
        readingCalls = false;
        if (readCallsAgain) { readCallsAgain = false; void readCalls(); }
      }
    }
    function publishRun(next: SessionRun) {
      if (controller.signal.aborted || next.id !== id) return;
      const terminalBefore = latest && terminalRunStates.has(latest.state);
      latest = latest ? mergeRunSnapshot(latest, next) : next;
      setRun(latest);
      if (!terminalBefore && terminalRunStates.has(latest.state)) void readCalls();
    }
    async function readDetail(signal: AbortSignal) {
      try {
        const next = await getRun(id, signal);
        if (signal.aborted || controller.signal.aborted) return;
        publishRun(next);
        setDetailError("");
      } catch (failure) {
        if (signal.aborted || controller.signal.aborted) return;
        if (denied(failure)) revoke();
        else if (latest) setDetailError("运行状态暂时无法同步");
        else setError(failure instanceof Error ? failure.message : "运行记录加载失败");
      }
    }
    function verifyAccess() {
      if (!document.hidden) {
        if (poll) poll.refresh();
        else void readDetail(controller.signal);
      }
    }
    async function start() {
      await readDetail(controller.signal);
      if (!latest || controller.signal.aborted) return;
      if (!terminalRunStates.has(latest.state)) {
        void readCalls();
        poll = pollVisible(async signal => {
          await readDetail(signal);
          if (latest && terminalRunStates.has(latest.state)) { poll?.stop(); poll = undefined; }
        }, 5000, performance.now());
      }
      stop = observeProcess(id, {
        onFrame: (frame, replay) => {
          if (recordTraceFrame(trace, frame)) publishEvents();
          if (!replay && (frame.event.type === "RUN_FINISHED" || frame.event.type === "RUN_ERROR")) poll?.refresh();
        },
        onRun: next => { publishRun(next); setStream("ready"); },
        onResource: () => { void readCalls(); },
        onConnection: interrupted => setStream(interrupted ? "retry" : "ready"),
        onDenied: revoke,
        shouldSubscribe: snapshot => {
          const current = latest ?? snapshot.run;
          return !terminalRunStates.has(current.state)
            || current.state === "completed" && Boolean(current.publish_answer_artifact) && !snapshot.resources_complete;
        },
      });
    }

    setError("");
    setDetailError("");
    setCallsError("");
    setStream("loading");
    void start();
    window.addEventListener("focus", verifyAccess);
    return () => { window.removeEventListener("focus", verifyAccess); close(); };
  }, [id, revision]);

  return { run, events, error, detailError, callsError, stream, refresh: () => setRevision(value => value + 1) };
}
