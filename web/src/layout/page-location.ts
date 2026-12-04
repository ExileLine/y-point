import { createContext, useContext, useLayoutEffect } from "react";
import { useLocation } from "react-router-dom";

export type PageLocation = {
  title?: string;
  parentTitle?: string;
  confirmLeave?: (proceed: () => void) => void;
};

export type LocatedPage = PageLocation & { pathname: string };

export const PageLocationContext = createContext<((page?: LocatedPage) => void) | null>(null);

export function usePageLocation({ title, parentTitle, confirmLeave }: PageLocation) {
  const publish = useContext(PageLocationContext);
  const { pathname } = useLocation();
  useLayoutEffect(() => {
    if (!publish || (!title && !parentTitle && !confirmLeave)) return;
    publish({ pathname, title, parentTitle, confirmLeave });
    return () => publish();
  }, [publish, pathname, title, parentTitle, confirmLeave]);
}

export function agentDirectoryHref(state: unknown) {
  if (typeof state === "object" && state !== null && "agentDirectorySearch" in state
    && typeof state.agentDirectorySearch === "string" && state.agentDirectorySearch.startsWith("?")) {
    return `/agents${state.agentDirectorySearch}`;
  }
  return "/agents";
}

export function playgroundEntryHref(state: unknown) {
  if (typeof state !== "object" || state === null || !("playground" in state)) return undefined;
  const href = state.playground;
  if (typeof href === "string" && (href === "/playground" || href.startsWith("/playground?"))) return href;
  return undefined;
}

export function sessionDirectoryParams(search: string) {
  const location = new URLSearchParams(search);
  const directory = new URLSearchParams();
  for (const key of ["archive", "page", "q"]) {
    const value = location.get(key);
    if (value !== null) directory.set(key, value);
  }
  return directory;
}

export function resourceDirectoryHref(path: "/skills" | "/knowledge-bases" | "/tools", state: unknown) {
  if (typeof state === "object" && state !== null && "directorySearch" in state
    && typeof state.directorySearch === "string" && state.directorySearch.startsWith("?")) {
    return path + state.directorySearch;
  }
  return path;
}
