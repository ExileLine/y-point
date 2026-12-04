import { lazy, type ReactNode } from "react";
import { Activity, Bot, BookOpen, Database, FlaskConical, History, LayoutDashboard, LibraryBig, MessageSquareText, NotebookPen, Plug, Settings2, UsersRound, Workflow, Wrench, type LucideIcon } from "lucide-react";
import { generatePath, matchRoutes, Navigate, type Params } from "react-router-dom";
import type { User } from "../api";
import { agentDirectoryHref, playgroundEntryHref, resourceDirectoryHref, sessionDirectoryParams, type PageLocation } from "./page-location";
import { historyReturnHref } from "../runs/run-view";

const Agents = lazy(() => import("../Agents"));
const Overview = lazy(() => import("../Overview"));
const AgentStudio = lazy(() => import("../agents/AgentStudio"));
const ModelCatalog = lazy(() => import("../ModelCatalog"));
const WorkspaceChat = lazy(() => import("../WorkspaceChat"));
const Workflows = lazy(() => import("../workflows/Workflows"));
const Playground = lazy(() => import("../Playground"));
const Sessions = lazy(() => import("../Sessions"));
const Skills = lazy(() => import("../Skills"));
const SkillWorkspace = lazy(() => import("../SkillWorkspace"));
const Tools = lazy(() => import("../Tools"));
const Knowledge = lazy(() => import("../Knowledge"));
const RunMonitor = lazy(() => import("../RunMonitor"));
const ExecutionHistory = lazy(() => import("../runs/ExecutionHistory"));
const RunTrace = lazy(() => import("../runs/RunTrace"));
const Memories = lazy(() => import("../Memories"));
const Users = lazy(() => import("../Users"));
const AccountSettings = lazy(() => import("../AccountSettings"));

type Page = {
  path: string;
  render: (user: User) => ReactNode;
  conversation?: boolean;
  title?: string;
  parent?: string;
};

export type Destination = {
  label: string;
  icon: LucideIcon;
  page: Page;
  details?: Page[];
  adminOnly?: boolean;
};

type NavigationGroup = {
  label: string;
  destinations: Destination[];
  adminOnly?: boolean;
  account?: boolean;
};

const agentSessions = "/agents/:agentId/sessions";
const defaultPath = "/agents";

function renderChat(user: User) {
  return <WorkspaceChat key={user.id} />;
}

const groups: NavigationGroup[] = [
  {
    label: "工作区",
    destinations: [
      { label: "概览", icon: LayoutDashboard, page: { path: "/overview", render: user => <Overview key={user.id} admin={user.role === "admin"} /> } },
      {
        label: "Agent", icon: Bot, page: { path: defaultPath, render: () => <Agents /> },
        details: [
          { path: "/agents/new", render: () => <AgentStudio />, title: "新建 Agent" },
          { path: "/agents/:agentId/studio", render: () => <AgentStudio />, title: "Agent Studio" },
          { path: agentSessions, render: () => <Sessions />, conversation: true, title: "会话" },
          { path: `${agentSessions}/:sessionId`, render: () => <Sessions />, conversation: true, title: "会话详情", parent: agentSessions },
        ],
      },
      {
        label: "Workflow", icon: Workflow, page: { path: "/workflows", render: user => <Workflows key={user.id} /> },
        details: [
          { path: "/workflows/new", render: user => <Workflows key={user.id} create />, title: "新建 Workflow" },
          { path: "/workflows/:workflowId", render: user => <Workflows key={user.id} />, title: "Workflow 编辑器" },
        ],
      },
      { label: "Playground", icon: FlaskConical, page: { path: "/playground", render: () => <Playground /> } },
      {
        label: "工作区对话", icon: MessageSquareText, page: { path: "/chat", render: renderChat, conversation: true },
        details: [{ path: "/chat/:threadId", render: renderChat, conversation: true, title: "会话" }],
      },
    ],
  },
  {
    label: "资源",
    destinations: [
      {
        label: "知识库", icon: LibraryBig, page: { path: "/knowledge-bases", render: user => <Knowledge key={user.id} user={user} /> },
        details: [{ path: "/knowledge-bases/:knowledgeId", render: user => <Knowledge key={user.id} user={user} />, title: "知识库工作区" }],
      },
      { label: "Tool", icon: Wrench, page: { path: "/tools", render: user => <Tools key={user.id} userId={user.id} /> } },
      { label: "MCP 连接", icon: Plug, page: { path: "/mcp-connections", render: user => <Tools key={user.id} userId={user.id} section="connections" /> } },
      {
        label: "Skill", icon: BookOpen, page: { path: "/skills", render: user => <Skills key={user.id} userId={user.id} /> },
        details: [{ path: "/skills/:skillId", render: user => <SkillWorkspace key={user.id} />, title: "Skill 工作区" }],
      },
    ],
  },
  {
    label: "观测",
    destinations: [
      { label: "执行历史", icon: History, page: { path: "/history", render: user => <ExecutionHistory key={user.id} admin={user.role === "admin"} /> },
        details: [{ path: "/runs/:runId", render: user => <RunTrace key={user.id} />, title: "Execution Trace" }] },
      { label: "运行监控", icon: Activity, adminOnly: true, page: { path: "/run-monitor", render: () => <RunMonitor /> } },
    ],
  },
  {
    label: "管理", adminOnly: true,
    destinations: [
      { label: "模型与供应商", icon: Database, page: { path: "/models", render: () => <ModelCatalog /> } },
      { label: "用户", icon: UsersRound, page: { path: "/users", render: user => <Users currentUserId={user.id} /> } },
    ],
  },
  {
    label: "账户", account: true,
    destinations: [
      { label: "个人记忆", icon: NotebookPen, page: { path: "/memories", render: user => <Memories key={user.id} /> } },
      { label: "个人设置", icon: Settings2, page: { path: "/settings", render: user => <AccountSettings key={user.id} /> } },
    ],
  },
];

function visibleGroups(user: User) {
  return groups.filter(group => !group.adminOnly || user.role === "admin");
}

export function navigationGroups(user: User) {
  return visibleGroups(user).filter(group => !group.account).map(group => ({
    ...group, destinations: group.destinations.filter(item => !item.adminOnly || user.role === "admin"),
  }));
}

export function accountDestinations(user: User) {
  return visibleGroups(user).find(group => group.account)?.destinations ?? [];
}

const routes = groups.flatMap(group => group.destinations.flatMap(destination =>
  [destination.page, ...destination.details ?? []].map(page => ({ ...page, group, destination })),
));

export function appRoutes(user: User) {
  const allowed = visibleGroups(user);
  return [
    ...routes.filter(route => allowed.includes(route.group) && (!route.destination.adminOnly || user.role === "admin"))
      .map(route => ({ path: route.path, element: route.render(user) })),
    { path: "*", element: <Navigate to={defaultPath} replace /> },
  ];
}

export function currentRoute(pathname: string, user: User) {
  const match = matchRoutes(routes, pathname)?.[0];
  return match && visibleGroups(user).includes(match.route.group) && (!match.route.destination.adminOnly || user.role === "admin") ? match : undefined;
}

type Breadcrumb = { title: string; to?: string; state?: unknown };

export function routeBreadcrumbs(
  route: (typeof routes)[number],
  params: Params,
  state: unknown,
  search: string,
  page?: PageLocation,
): Breadcrumb[] {
  const { group, destination } = route;
  const breadcrumbs: Breadcrumb[] = [{ title: group.label }];
  if (!route.title) return [...breadcrumbs, { title: destination.label }];

  const root = destination.page.path;
  const playground = route.conversation && root === defaultPath ? playgroundEntryHref(state) : undefined;
  let destinationHref = root;
  if (root === defaultPath) destinationHref = agentDirectoryHref(state);
  if (root === "/history") destinationHref = historyReturnHref(state);
  if (root === "/skills" || root === "/knowledge-bases") destinationHref = resourceDirectoryHref(root, state);
  breadcrumbs.push(playground ? { title: "Playground", to: playground } : { title: destination.label, to: destinationHref });
  if (route.parent) {
    const directory = sessionDirectoryParams(search).toString();
    const parent = generatePath(route.parent, params);
    breadcrumbs.push({ title: page?.parentTitle || "会话", to: directory ? `${parent}?${directory}` : parent, state });
  }
  return [...breadcrumbs, { title: page?.title || route.title }];
}
