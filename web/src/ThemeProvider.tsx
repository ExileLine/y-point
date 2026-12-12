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
        colorPrimary: isDark ? "#5c85ff" : "#2b59ff",
        borderRadius: 8,
        borderRadiusLG: 12,
        controlHeight: 34,
        fontFamily:
          '"Inter", -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
        colorBgContainer: isDark ? "#11141b" : "#ffffff",
        colorBgElevated: isDark ? "#161a24" : "#ffffff",
        colorBgLayout: isDark ? "#090b0f" : "#f6f7f9",
        colorBorder: isDark ? "rgba(255, 255, 255, 0.09)" : "#e4e7ec",
        colorBorderSecondary: isDark ? "rgba(255, 255, 255, 0.055)" : "#eef0f4",
        colorText: isDark ? "#f3f5f8" : "#101318",
        colorTextSecondary: isDark ? "#c4cbd7" : "#475467",
        colorTextTertiary: isDark ? "#8993a4" : "#667085",
      },
      components: {
        Button: {
          primaryShadow: "none",
          defaultShadow: "none",
          dangerShadow: "none",
          fontWeight: 500,
        },
        Table: {
          headerBg: isDark ? "#141821" : "#f8f9fb",
          headerColor: isDark ? "#9aa3b4" : "#475467",
          headerSplitColor: "transparent",
          rowHoverBg: isDark ? "rgba(255, 255, 255, 0.03)" : "#f9fafc",
          borderColor: isDark ? "rgba(255, 255, 255, 0.06)" : "#eef0f4",
          cellPaddingBlock: 12,
        },
        Modal: {
          borderRadiusLG: 14,
          contentBg: isDark ? "#131722" : "#ffffff",
          headerBg: isDark ? "#131722" : "#ffffff",
        },
        Drawer: {
          colorBgElevated: isDark ? "#11141b" : "#ffffff",
        },
        Segmented: {
          trackBg: isDark ? "#161a24" : "#eef0f4",
          itemSelectedBg: isDark ? "#232938" : "#ffffff",
        },
        Input: {
          activeShadow: isDark ? "0 0 0 3px rgba(92, 133, 255, 0.22)" : "0 0 0 3px rgba(43, 89, 255, 0.14)",
        },
        Select: {
          optionSelectedBg: isDark ? "rgba(92, 133, 255, 0.16)" : "rgba(43, 89, 255, 0.08)",
        },
        Tag: {
          borderRadiusSM: 6,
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
