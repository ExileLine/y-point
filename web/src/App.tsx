import { Spin } from "antd";
import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { ensureAuthenticatedSession, getCachedUser } from "./api";
import { AppShell } from "./layout/AppShell";

const LoginPage = lazy(() => import("./pages/LoginPage"));
const PublicSharePage = lazy(() => import("./pages/PublicSharePage"));
const ChatPage = lazy(() => import("./pages/ChatPage"));
const InboxPage = lazy(() => import("./pages/InboxPage"));
const AppsPage = lazy(() => import("./pages/AppsPage"));
const AppRunnerPage = lazy(() => import("./pages/AppRunnerPage"));
const AgentsPage = lazy(() => import("./pages/AgentsPage"));
const AgentEditorPage = lazy(() => import("./pages/AgentEditorPage"));
const ModelsPage = lazy(() => import("./pages/ModelsPage"));
const ToolsResourcesPage = lazy(() => import("./pages/ToolsResourcesPage"));
const SkillsPage = lazy(() => import("./pages/SkillsPage"));
const KnowledgeBasesPage = lazy(() => import("./pages/KnowledgeBasesPage"));
const RunsPage = lazy(() => import("./pages/RunsPage"));
const TeamsPage = lazy(() => import("./pages/TeamsPage"));
const WorkshopPage = lazy(() => import("./pages/WorkshopPage"));
const AutomationsPage = lazy(() => import("./pages/AutomationsPage"));
const SandboxPage = lazy(() => import("./pages/SandboxPage"));
const ApiKeysPage = lazy(() => import("./pages/ApiKeysPage"));
const UsersPage = lazy(() => import("./pages/UsersPage"));

function RequireAuth({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<"checking" | "authed" | "unauthed">(() =>
    getCachedUser() ? "authed" : "checking",
  );

  useEffect(() => {
    if (status !== "checking") return;
    let active = true;
    void ensureAuthenticatedSession().then((profile) => {
      if (!active) return;
      setStatus(profile ? "authed" : "unauthed");
    });
    return () => {
      active = false;
    };
  }, [status]);

  if (status === "checking") {
    return <PageLoading />;
  }
  if (status === "unauthed") {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
}

function PageLoading() {
  return (
    <div style={{ display: "flex", justifyContent: "center", alignItems: "center", height: "100%" }}>
      <Spin />
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <Suspense fallback={<PageLoading />}>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/s/:shareToken" element={<PublicSharePage />} />
          <Route
            path="/"
            element={
              <RequireAuth>
                <AppShell />
              </RequireAuth>
            }
          >
            <Route index element={<Navigate to="/chat" replace />} />
            <Route path="chat" element={<ChatPage />} />
            <Route path="inbox" element={<InboxPage />} />
            <Route path="apps" element={<AppsPage />} />
            <Route path="apps/:appRef" element={<AppRunnerPage />} />
            <Route path="teams" element={<TeamsPage />} />
            <Route path="workshop" element={<WorkshopPage />} />
            <Route path="agents" element={<AgentsPage />} />
            <Route path="agents/:agentUid" element={<AgentEditorPage />} />
            <Route path="models" element={<ModelsPage />} />
            <Route path="tools" element={<ToolsResourcesPage />} />
            <Route path="skills" element={<SkillsPage />} />
            <Route path="knowledge-bases" element={<KnowledgeBasesPage />} />
            <Route path="runs" element={<RunsPage />} />
            <Route path="automations" element={<AutomationsPage />} />
            <Route path="sandbox" element={<SandboxPage />} />
            <Route path="api-keys" element={<ApiKeysPage />} />
            <Route path="users" element={<UsersPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/chat" replace />} />
        </Routes>
      </Suspense>
    </BrowserRouter>
  );
}
