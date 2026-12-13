import { App as AntdApp, ConfigProvider, theme as antdTheme } from "antd";
import zhCN from "antd/locale/zh_CN";
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

export type ThemePreference = "system" | "light" | "dark";

interface ThemeContextValue {
  preference: ThemePreference;
  resolvedTheme: "light" | "dark";
  setPreference: (pref: ThemePreference) => void;
}

const ThemeContext = createContext<ThemeContextValue>({
  preference: "system",
  resolvedTheme: "light",
  setPreference: () => undefined,
});

const STORAGE_KEY = "yp.theme";

function readStoredPreference(): ThemePreference {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw === "light" || raw === "dark" || raw === "system") {
      return raw;
    }
  } catch {
    // 忽略受限存储环境异常
  }
  return "system";
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [preference, setPreferenceState] = useState<ThemePreference>(() => readStoredPreference());
  const [systemDark, setSystemDark] = useState<boolean>(() =>
    typeof window !== "undefined" ? window.matchMedia("(prefers-color-scheme: dark)").matches : false,
  );

  useEffect(() => {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = (ev: MediaQueryListEvent) => setSystemDark(ev.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const resolvedTheme: "light" | "dark" = preference === "system" ? (systemDark ? "dark" : "light") : preference;

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", resolvedTheme);
  }, [resolvedTheme]);

  const setPreference = (pref: ThemePreference) => {
    setPreferenceState(pref);
    try {
      localStorage.setItem(STORAGE_KEY, pref);
    } catch {
      // 忽略受限存储环境异常
    }
  };

  const antdConfig = useMemo(() => {
    const isDark = resolvedTheme === "dark";
    return {
      algorithm: isDark ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
      token: {
        colorPrimary: isDark ? "#6e94ff" : "#2f5bff",
        borderRadius: 10,
        borderRadiusLG: 14,
        controlHeight: 34,
        fontFamily:
          '"Plus Jakarta Sans", "Inter", -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
        colorBgContainer: isDark ? "#1d1f24" : "#ffffff",
        colorBgElevated: isDark ? "#22252b" : "#ffffff",
        colorBgLayout: isDark ? "#151619" : "#ffffff",
        colorBorder: isDark ? "rgba(255, 255, 255, 0.085)" : "rgba(15, 23, 42, 0.1)",
        colorBorderSecondary: isDark ? "rgba(255, 255, 255, 0.05)" : "rgba(15, 23, 42, 0.06)",
        colorText: isDark ? "#f4f5f7" : "#111318",
        colorTextSecondary: isDark ? "#b4bbc6" : "#4b5565",
        colorTextTertiary: isDark ? "#7c8492" : "#7a8496",
      },
      components: {
        Button: {
          primaryShadow: "none",
          defaultShadow: "none",
          dangerShadow: "none",
          fontWeight: 500,
          borderRadius: 10,
        },
        Table: {
          headerBg: isDark ? "rgba(255, 255, 255, 0.025)" : "#f8f9fb",
          headerColor: isDark ? "#8b93a2" : "#647082",
          headerSplitColor: "transparent",
          rowHoverBg: isDark ? "rgba(255, 255, 255, 0.03)" : "#f8fafc",
          borderColor: isDark ? "rgba(255, 255, 255, 0.055)" : "rgba(15, 23, 42, 0.06)",
          cellPaddingBlock: 13,
        },
        Modal: {
          borderRadiusLG: 18,
          contentBg: isDark ? "#1d1f24" : "#ffffff",
          headerBg: isDark ? "#1d1f24" : "#ffffff",
        },
        Drawer: {
          colorBgElevated: isDark ? "#181a1f" : "#ffffff",
        },
        Segmented: {
          trackBg: isDark ? "#1d1f24" : "#f1f3f7",
          itemSelectedBg: isDark ? "#2b2f38" : "#ffffff",
          borderRadius: 10,
          borderRadiusSM: 8,
        },
        Input: {
          activeShadow: isDark ? "0 0 0 3px rgba(110, 148, 255, 0.2)" : "0 0 0 3px rgba(47, 91, 255, 0.14)",
          borderRadius: 10,
        },
        Select: {
          optionSelectedBg: isDark ? "rgba(110, 148, 255, 0.15)" : "rgba(47, 91, 255, 0.08)",
          borderRadius: 10,
        },
        Tabs: {
          inkBarColor: isDark ? "#f4f5f7" : "#111318",
          itemSelectedColor: isDark ? "#f4f5f7" : "#111318",
          itemHoverColor: isDark ? "#f4f5f7" : "#111318",
          itemColor: isDark ? "#7c8492" : "#7a8496",
        },
        Tag: {
          borderRadiusSM: 999,
        },
      },
    };
  }, [resolvedTheme]);

  return (
    <ThemeContext.Provider value={{ preference, resolvedTheme, setPreference }}>
      <ConfigProvider locale={zhCN} theme={antdConfig}>
        <AntdApp>{children}</AntdApp>
      </ConfigProvider>
    </ThemeContext.Provider>
  );
}

export function useTheme() {
  return useContext(ThemeContext);
}
