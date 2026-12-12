import { Spin } from "antd";
import { lazy, Suspense, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { getAuthToken } from "./api";
import { AppShell } from "./layout/AppShell";

const LoginPage = lazy(() => import("./pages/LoginPage"));
const ChatPage = lazy(() => import("./pages/ChatPage"));
const AgentsPage = lazy(() => import("./pages/AgentsPage"));
const AgentEditorPage = lazy(() => import("./pages/AgentEditorPage"));
const ModelsPage = lazy(() => import("./pages/ModelsPage"));
const ToolsResourcesPage = lazy(() => import("./pages/ToolsResourcesPage"));
const SkillsPage = lazy(() => import("./pages/SkillsPage"));
const KnowledgeBasesPage = lazy(() => import("./pages/KnowledgeBasesPage"));
const RunsPage = lazy(() => import("./pages/RunsPage"));
const SandboxPage = lazy(() => import("./pages/SandboxPage"));
const ApiKeysPage = lazy(() => import("./pages/ApiKeysPage"));

function RequireAuth({ children }: { children: ReactNode }) {
  if (!getAuthToken()) {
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
            <Route path="agents" element={<AgentsPage />} />
            <Route path="agents/:agentUid" element={<AgentEditorPage />} />
            <Route path="models" element={<ModelsPage />} />
            <Route path="tools" element={<ToolsResourcesPage />} />
            <Route path="skills" element={<SkillsPage />} />
            <Route path="knowledge-bases" element={<KnowledgeBasesPage />} />
            <Route path="runs" element={<RunsPage />} />
            <Route path="sandbox" element={<SandboxPage />} />
            <Route path="api-keys" element={<ApiKeysPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/chat" replace />} />
        </Routes>
      </Suspense>
    </BrowserRouter>
  );
}
