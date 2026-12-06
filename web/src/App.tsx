import { Component, lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { App as AntApp, Button, Spin } from "antd";
import { clearSession, getMe, logout, type User } from "./api";

const Login = lazy(() => import("./Login"));
const AppShell = lazy(() => import("./layout/AppShell"));

function AppLoading({ label }: { label: string }) {
  return <div className="app-restoring" role="status" aria-label={label}><Spin /></div>;
}

class AppViewBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return <main className="app-restoring">
      <div className="app-load-error">
        <h1 role="alert">页面加载失败</h1>
        <Button type="primary" onClick={() => window.location.reload()}>重新加载</Button>
      </div>
    </main>;
  }
}

function App() {
  const { message } = AntApp.useApp();
  const [user, setUser] = useState<User | null>(null);
  const [restoring, setRestoring] = useState(true);

  useEffect(() => {
    let attempt = 0;
    const restore = () => {
      const currentAttempt = ++attempt;
      getMe()
        .then((current) => { if (currentAttempt === attempt) setUser(current); })
        .catch(() => {
          if (currentAttempt === attempt) {
            clearSession();
            setUser(null);
          }
        })
        .finally(() => { if (currentAttempt === attempt) setRestoring(false); });
    };
    const onExpired = () => {
      attempt += 1;
      setUser(null);
      setRestoring(false);
    };
    window.addEventListener("yp:session-changed", restore);
    window.addEventListener("yp:session-expired", onExpired);
    restore();
    return () => {
      attempt += 1;
      window.removeEventListener("yp:session-changed", restore);
      window.removeEventListener("yp:session-expired", onExpired);
    };
  }, []);

  async function signOut() {
    try {
      await logout();
      setUser(null);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "退出失败，请重试");
    }
  }

  if (restoring) return <AppLoading label="正在恢复登录" />;
  return <AppViewBoundary key={user?.id ?? "login"}>
    <Suspense fallback={<AppLoading label={user ? "正在加载工作区" : "正在加载登录页"} />}>
      {user ? <AppShell user={user} onSignOut={signOut} /> : <Login onSuccess={setUser} />}
    </Suspense>
  </AppViewBoundary>;
}

export default App;
