import { Suspense, useEffect, useLayoutEffect, useRef, useState, type MouseEvent } from "react";
import { Breadcrumb, Button, Drawer, Dropdown, Layout, Menu, Spin, Tooltip, type MenuProps } from "antd";
import { ChevronDown, ChevronRight, Menu as MenuIcon, PanelLeftClose, PanelLeftOpen, UserRound, X } from "lucide-react";
import { BrowserRouter, Link, useLocation, useNavigate, useNavigationType, useRoutes, type NavigateOptions } from "react-router-dom";
import type { User } from "../api";
import { useThemePreference } from "../ThemeProvider";
import { useMediaMatch } from "../hooks/useMediaMatch";
import { accountDestinations, appRoutes, currentRoute, navigationGroups, routeBreadcrumbs } from "./app-routes";
import { PageLocationContext, playgroundEntryHref, type LocatedPage } from "./page-location";
import { SessionViewProvider } from "./session-view-state";

const { Header, Sider, Content } = Layout;

function followLink(event: MouseEvent<HTMLAnchorElement>, follow: () => void) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  follow();
}

function Brand({ collapsed = false, go }: { collapsed?: boolean; go: () => void }) {
  return <Link to="/agents" aria-label="Y-Point 首页" className={`brand${collapsed ? " brand-collapsed" : ""}`}
    onClick={event => followLink(event, go)}>
    <img className="brand-icon" src="/brand-icon.png" alt="" />
    {!collapsed && <img className="brand-wordmark" src="/brand-wordmark.png" alt="" />}
  </Link>;
}

function Navigation({ collapsed = false, user, selected, go }: {
  collapsed?: boolean;
  user: User;
  selected?: string;
  go: (to: string) => void;
}) {
  const items: MenuProps["items"] = navigationGroups(user).map(({ label, destinations }) => ({
    type: "group",
    key: label,
    label,
    children: destinations.map(({ label: title, icon: Icon, page: { path } }) => ({
      key: path,
      title,
      icon: <Icon size={18} aria-hidden />,
      label: <Link tabIndex={-1} to={path} aria-current={selected === path ? "location" : undefined}
        onClick={event => followLink(event, () => go(path))}>{title}</Link>,
    })),
  }));

  return <nav className="navigation" aria-label="主导航">
    <Menu className="navigation-menu" mode="inline" inlineCollapsed={collapsed}
      selectedKeys={selected ? [selected] : []} items={items} onClick={({ key, domEvent }) => {
        // Links handle mouse activation. The menu item itself handles keyboard activation.
        if (domEvent.type === "keydown" || !(domEvent.target instanceof Element && domEvent.target.closest("a"))) go(key);
      }} />
  </nav>;
}

function AccountMenu({ user, selected, go, onSignOut }: {
  user: User;
  selected?: string;
  go: (to: string) => void;
  onSignOut: () => void;
}) {
  const { preference, setPreference } = useThemePreference();
  const displayName = user.nickname || user.username || `用户 #${user.id}`;
  const items: MenuProps["items"] = [
    ...accountDestinations(user).map(({ label, icon: Icon, page }) => ({
      key: page.path,
      label,
      icon: <Icon size={16} aria-hidden />,
      onClick: () => go(page.path),
    })),
    { type: "divider" },
    { type: "group", label: "外观", children: [
      { key: "system", label: "跟随系统", onClick: () => setPreference("system") },
      { key: "light", label: "浅色", onClick: () => setPreference("light") },
      { key: "dark", label: "深色", onClick: () => setPreference("dark") },
    ] },
    { type: "divider" },
    { key: "logout", label: "退出登录", onClick: onSignOut },
  ];
  return <Dropdown trigger={["click"]} placement="bottomRight"
    menu={{ items, selectable: true, selectedKeys: selected ? [selected, preference] : [preference] }}>
    <Button className="account-button" type="text"
      icon={<span className="account-avatar"><UserRound size={16} aria-hidden /></span>} aria-label={`账户：${displayName}`}>
      <span className="account-name">{displayName}</span><ChevronDown className="account-chevron" size={14} aria-hidden />
    </Button>
  </Dropdown>;
}

type AppShellProps = { user: User; onSignOut: () => void };

export default function AppShell(props: AppShellProps) {
  return <BrowserRouter><SessionViewProvider key={props.user.id}><WorkspaceLayout {...props} /></SessionViewProvider></BrowserRouter>;
}

function WorkspaceLayout({ user, onSignOut }: AppShellProps) {
  const location = useLocation();
  const navigate = useNavigate();
  const navigationType = useNavigationType();
  const isMobile = useMediaMatch("(width < 768px)");
  const compact = useMediaMatch("(width < 1280px)");
  const [collapsePreference, setCollapsePreference] = useState<boolean>();
  const [drawerLocation, setDrawerLocation] = useState<string>();
  const [page, setPage] = useState<LocatedPage>();
  const content = useRef<HTMLElement>(null);
  const collapsed = collapsePreference ?? compact;
  const drawerOpen = isMobile && drawerLocation === location.key;
  const closeDrawer = () => setDrawerLocation(undefined);
  const match = currentRoute(location.pathname, user);
  const currentPage = page?.pathname === location.pathname ? page : undefined;
  const selected = match?.route.path.startsWith("/agents/:agentId/sessions") && playgroundEntryHref(location.state)
    ? "/playground" : match?.route.destination.page.path;
  const breadcrumbs = match ? routeBreadcrumbs(match.route, match.params, location.state, location.search, currentPage) : [];
  const routes = useRoutes(appRoutes(user));

  useEffect(() => {
    if (!isMobile) setDrawerLocation(undefined);
  }, [isMobile]);

  useLayoutEffect(() => {
    if (navigationType !== "POP") window.scrollTo(0, 0);
  }, [location.pathname]); // Preserve the document position on filter-only updates.

  function go(to: string, options?: NavigateOptions) {
    function proceed() {
      closeDrawer();
      navigate(to, options);
    }
    if (to !== location.pathname && currentPage?.confirmLeave) currentPage.confirmLeave(proceed);
    else proceed();
  }

  const toggleLabel = isMobile ? "打开导航" : collapsed ? "展开导航" : "收起导航";

  return (
    <Layout className="app-layout">
      <a className="skip-link" href="#main-content" onClick={event => followLink(event, () => content.current?.focus({ preventScroll: true }))}>跳转到主内容</a>
      {!isMobile && <Sider className="app-sider" width="var(--yp-nav-width)" collapsedWidth="var(--yp-nav-collapsed-width)" collapsed={collapsed} trigger={null}>
        <Brand collapsed={collapsed} go={() => go("/agents")} />
        <Navigation collapsed={collapsed} user={user} selected={selected} go={go} />
      </Sider>}
      <Layout className="app-main">
        <Header className="app-header">
          <Tooltip title={toggleLabel}>
            <Button className="nav-toggle" type="text" aria-label={toggleLabel} aria-expanded={isMobile ? drawerOpen : !collapsed}
              aria-haspopup={isMobile ? "dialog" : undefined}
              icon={isMobile ? <MenuIcon size={19} /> : collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
              onClick={() => isMobile ? setDrawerLocation(location.key) : setCollapsePreference(!collapsed)} />
          </Tooltip>
          {breadcrumbs.length > 0 && <Breadcrumb className="header-title" aria-label="当前位置" separator={<ChevronRight size={13} aria-hidden />}
            items={breadcrumbs.map(({ title, to, state }, index) => ({
              className: index === 0 ? "header-section" : undefined,
              title: to
                ? <Link to={to} state={state} title={title} onClick={event => followLink(event, () => go(to, { state }))}>{title}</Link>
                : <span aria-current={index === breadcrumbs.length - 1 ? "page" : undefined} title={title}>{title}</span>,
            }))} />}
          <AccountMenu user={user} selected={match?.route.group.account ? selected : undefined} go={go}
            onSignOut={() => currentPage?.confirmLeave ? currentPage.confirmLeave(onSignOut) : onSignOut()} />
        </Header>
        <Content ref={content} className={`app-content${match?.route.conversation ? " app-content-sessions" : ""}`} id="main-content" tabIndex={-1}>
          <PageLocationContext.Provider value={setPage}>
            <Suspense fallback={<div className="page-loading" role="status" aria-label="正在加载页面"><Spin /></div>}>
              {routes}
            </Suspense>
          </PageLocationContext.Provider>
        </Content>
      </Layout>
      {isMobile && <Drawer className="mobile-navigation" placement="left" width="min(var(--yp-mobile-nav-width), 100vw)"
        open={drawerOpen} onClose={closeDrawer} closable={false} aria-label="导航"
        title={<Brand go={() => go("/agents")} />}
        extra={<Button className="nav-toggle" type="text" aria-label="关闭导航" icon={<X size={19} />} onClick={closeDrawer} />}>
        <Navigation user={user} selected={selected} go={go} />
      </Drawer>}
    </Layout>
  );
}
