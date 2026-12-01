import type { SessionRun } from "./api";
import { serverTime } from "./components/chat-format";

export const terminalRunStates = new Set(["completed", "failed", "cancelled", "timed_out"]);

export function mergeRunSnapshot(current: SessionRun, incoming: SessionRun): SessionRun {
  if (current.id !== incoming.id || incoming.event_seq !== undefined && current.event_seq !== undefined && incoming.event_seq < current.event_seq) return current;
  if (terminalRunStates.has(current.state) && !terminalRunStates.has(incoming.state)) return current;
  const sameVersion = current.event_seq === incoming.event_seq && current.state === incoming.state;
  const currentDiagnostics = sameVersion ? current.diagnostics : undefined;
  const incomingDiagnostics = incoming.diagnostics;
  const diagnostics = currentDiagnostics && (!incomingDiagnostics || serverTime(currentDiagnostics.observed_at) > serverTime(incomingDiagnostics.observed_at))
    ? currentDiagnostics : incomingDiagnostics;
  return { ...current, ...incoming, diagnostics };
}

/** One read at a time, with a coalesced refresh for activity observed during the request. */
export function pollVisible(
  read: (signal: AbortSignal) => Promise<void>,
  interval: number,
  lastStarted = -Infinity,
) {
  let timer: number | undefined;
  let request: AbortController | undefined;
  let pending = false;
  let stopped = false;

  function schedule(soon: boolean) {
    if (stopped || document.hidden) return;
    if (request) {
      pending ||= soon;
      return;
    }
    if (!soon && timer !== undefined) return;
    window.clearTimeout(timer);
    const delay = Math.max(0, (soon ? 1000 : interval) - (performance.now() - lastStarted));
    timer = window.setTimeout(async () => {
      timer = undefined;
      if (stopped || document.hidden) return;
      const controller = new AbortController();
      request = controller;
      lastStarted = performance.now();
      try {
        await read(controller.signal);
      } finally {
        request = undefined;
        const refresh = pending;
        pending = false;
        schedule(refresh);
      }
    }, delay);
  }

  function onVisibility() {
    if (document.hidden) {
      window.clearTimeout(timer);
      timer = undefined;
      request?.abort();
    } else schedule(true);
  }

  document.addEventListener("visibilitychange", onVisibility);
  schedule(false);
  return {
    refresh: () => schedule(true),
    stop: () => {
      stopped = true;
      window.clearTimeout(timer);
      request?.abort();
      document.removeEventListener("visibilitychange", onVisibility);
    },
  };
}
