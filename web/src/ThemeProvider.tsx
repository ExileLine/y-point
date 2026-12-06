import { App as AntApp, ConfigProvider, theme } from "antd";
import type { ThemeConfig } from "antd";
import zhCN from "antd/locale/zh_CN";
import { createContext, useContext, useEffect, useLayoutEffect, useState, type ReactNode } from "react";

import { useMediaMatch } from "./hooks/useMediaMatch";

const storageKey = "yp.theme";
export type ThemePreference = "system" | "light" | "dark";

function readPreference(): ThemePreference {
  try {
    const value = window.localStorage.getItem(storageKey);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

const darkAlgorithm: typeof theme.darkAlgorithm = (seed) => ({
  ...theme.darkAlgorithm(seed),
  // Keep the semantic colors explicit while Ant Design derives the rest of the dark palette.
  colorPrimary: seed.colorPrimary,
  colorLink: seed.colorLink,
  colorSuccess: seed.colorSuccess,
  colorWarning: seed.colorWarning,
  colorError: seed.colorError,
  colorInfo: seed.colorInfo,
});

function readTheme(styles: CSSStyleDeclaration, dark: boolean, mobile: boolean, reducedMotion: boolean): ThemeConfig {
  const value = (name: string) => styles.getPropertyValue(`--yp-${name}`).trim();
  const size = (name: string) => Number.parseInt(value(name), 10);
  const color = (name: string) => value(`color-${name}`);
  const surface = color("surface");
  const muted = color("surface-muted");
  const text = color("text");
  const primary = color("brand");
  const selected = color("brand-soft");
  const controlBorder = color("control-border");
  const panelRadius = size("radius-lg");

  return {
    algorithm: dark ? darkAlgorithm : theme.defaultAlgorithm,
    token: {
      motion: !reducedMotion,
      motionDurationFast: reducedMotion ? "0s" : value("motion-fast"),
      motionDurationMid: reducedMotion ? "0s" : value("motion-normal"),
      colorPrimary: primary,
      colorPrimaryBg: selected,
      colorPrimaryHover: color("brand-hover"),
      colorPrimaryActive: color("brand-hover"),
      colorPrimaryText: primary,
      colorLink: primary,
      colorLinkHover: color("brand-hover"),
      colorLinkActive: color("brand-hover"),
      colorSuccess: color("success"),
      colorSuccessBg: color("success-bg"),
      colorSuccessBorder: color("success-border"),
      colorSuccessText: color("success-text"),
      colorWarning: color("warning"),
      colorWarningBg: color("warning-bg"),
      colorWarningBorder: color("warning-border"),
      colorWarningText: color("warning-text"),
      colorError: color("error"),
      colorErrorBg: color("error-bg"),
      colorErrorBorder: color("error-border"),
      colorErrorText: color("error-text"),
      colorInfo: color("info"),
      colorInfoBg: color("info-bg"),
      colorInfoBorder: color("info-border"),
      colorInfoText: color("info-text"),
      colorBgLayout: color("page"),
      colorBgContainer: surface,
      colorBgElevated: surface,
      colorBgSpotlight: color("overlay"),
      colorTextLightSolid: color("on-overlay"),
      colorText: text,
      colorTextSecondary: color("text-secondary"),
      colorTextTertiary: color("text-muted"),
      colorTextPlaceholder: color("text-muted"),
      colorBorder: color("border"),
      colorBorderSecondary: color("border-subtle"),
      colorSplit: color("border-subtle"),
      fontFamily: value("font-family"),
      fontFamilyCode: value("font-mono"),
      fontSize: size(mobile ? "font-size-lg" : "font-size-md"),
      lineWidth: size("border-width"),
      borderRadius: size("radius-md"),
      borderRadiusLG: panelRadius,
      controlHeight: size(mobile ? "touch-target" : "control-height"),
      boxShadowSecondary: value("shadow-popover"),
      zIndexPopupBase: size("z-popup"),
    },
    components: {
      Button: {
        primaryColor: color("on-brand"),
        dangerColor: color("on-danger"),
        defaultBorderColor: controlBorder,
        primaryShadow: "none",
        defaultShadow: "none",
        dangerShadow: "none",
      },
      Input: { colorBorder: controlBorder, activeBorderColor: primary, hoverBorderColor: primary },
      InputNumber: { colorBorder: controlBorder, activeBorderColor: primary, hoverBorderColor: primary },
      Select: { colorBorder: controlBorder, optionSelectedBg: selected, optionActiveBg: muted },
      Table: { headerBg: muted, headerColor: text, rowHoverBg: muted, rowSelectedBg: selected, cellPaddingBlock: size("row-padding-block") },
      Modal: { contentBg: surface, headerBg: surface, titleColor: text },
      Drawer: { footerPaddingBlock: size("space-3"), footerPaddingInline: size("space-4") },
      Dropdown: { paddingBlock: size("space-1") },
      Tooltip: { colorBgSpotlight: color("overlay") },
      Tabs: { inkBarColor: primary, itemSelectedColor: primary, itemHoverColor: primary },
      Menu: { itemBg: surface, itemSelectedBg: selected, itemHoverBg: muted, itemSelectedColor: primary, itemBorderRadius: size("radius-md") },
      Tag: { defaultBg: color("tag-bg"), defaultColor: color("tag-text") },
      Form: { labelColor: text, itemMarginBottom: size("space-5") },
    },
  };
}

const ThemePreferenceContext = createContext<{
  preference: ThemePreference;
  setPreference: (preference: ThemePreference) => void;
}>({ preference: "system", setPreference: () => undefined });

export function useThemePreference() {
  return useContext(ThemePreferenceContext);
}

export default function ThemeProvider({ children }: { children: ReactNode }) {
  const [preference, setPreference] = useState(readPreference);
  const [config, setConfig] = useState<ThemeConfig>();
  const systemDark = useMediaMatch("(prefers-color-scheme: dark)");
  const mobile = useMediaMatch("(max-width: 767px)");
  const reducedMotion = useMediaMatch("(prefers-reduced-motion: reduce)");
  const dark = preference === "dark" || (preference === "system" && systemDark);

  useLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = dark ? "dark" : "light";
    const styles = getComputedStyle(root);
    setConfig(readTheme(styles, dark, mobile, reducedMotion));
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", styles.getPropertyValue("--yp-color-page").trim());
  }, [dark, mobile, reducedMotion]);

  useEffect(() => {
    try {
      window.localStorage.setItem(storageKey, preference);
    } catch {
      // Theme selection still applies when storage is unavailable.
    }
  }, [preference]);

  return (
    <ThemePreferenceContext.Provider value={{ preference, setPreference }}>
      <ConfigProvider theme={config} locale={zhCN}>
        <AntApp component={false}>{children}</AntApp>
      </ConfigProvider>
    </ThemePreferenceContext.Provider>
  );
}
