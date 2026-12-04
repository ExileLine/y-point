import { createContext, useContext, useRef, type ReactNode } from "react";

type SessionView = {
  draft?: string;
  scrollTop?: number;
};

const SessionViews = createContext<Map<string, SessionView> | null>(null);

export function SessionViewProvider({ children }: { children: ReactNode }) {
  const views = useRef(new Map<string, SessionView>());
  return <SessionViews.Provider value={views.current}>{children}</SessionViews.Provider>;
}

export function useSessionViews() {
  return useContext(SessionViews);
}
