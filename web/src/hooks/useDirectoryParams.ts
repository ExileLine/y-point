import { useCallback, useLayoutEffect, useRef } from "react";
import { useLocation, useSearchParams } from "react-router-dom";

export function useDirectoryParams() {
  const [params, setParams] = useSearchParams();
  const { key, state } = useLocation();
  const pending = useRef(params);
  useLayoutEffect(() => { pending.current = params; }, [key, params]);
  const requestedPage = Number(params.get("page"));
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1;

  const update = useCallback((changes: Record<string, string | number | undefined>, replace = true) => {
    // A new input event can arrive before the router renders the preceding update.
    const next = new URLSearchParams(pending.current);
    for (const [key, value] of Object.entries(changes)) {
      if (value === undefined || value === "") next.delete(key);
      else next.set(key, String(value));
    }
    if (next.toString() === pending.current.toString()) return;
    pending.current = next;
    setParams(next, { replace, state });
  }, [setParams, state]);

  const changePage = useCallback((value: number, replace = false) => {
    update({ page: value > 1 ? value : undefined }, replace);
  }, [update]);

  return { params, page, update, changePage };
}
