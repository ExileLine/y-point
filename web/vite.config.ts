import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

function resolveVendorChunk(id: string): string | undefined {
  if (!id.includes("node_modules")) {
    return undefined;
  }
  const normalized = id.replace(/\\/g, "/");
  if (
    /\/node_modules\/(react|react-dom|react-router|react-router-dom|scheduler|@babel\/runtime|classnames|clsx|dayjs|throttle-debounce)\//.test(
      normalized,
    )
  ) {
    return "vendor-react";
  }
  if (/\/node_modules\/(docx-preview|jszip|pako)\//.test(normalized)) {
    return "vendor-docx";
  }
  if (
    /\/node_modules\/(react-markdown|remark-|rehype-|unified|micromark|mdast-|hast-|vfile|unist-|devlop|property-information|space-separated-tokens|comma-separated-tokens|decode-named-character-reference|character-entities|bail|trough|is-plain-obj|html-url-attributes|trim-lines|ccount|escape-string-regexp|markdown-table|longest-streak|zwitch)/.test(
      normalized,
    )
  ) {
    return "vendor-markdown";
  }
  if (
    /\/node_modules\/(lucide-react|@ant-design\/icons|@ant-design\/icons-svg|@ant-design\/colors|@ant-design\/fast-color)\//.test(
      normalized,
    )
  ) {
    return "vendor-icons";
  }
  if (
    /\/node_modules\/(@ant-design\/cssinjs|@ant-design\/cssinjs-utils|stylis|@emotion\/hash|@emotion\/unitless|rc-util|rc-motion|rc-resize-observer|@rc-component\/portal|@rc-component\/trigger|@rc-component\/mutate-observer|@rc-component\/async-validator|@rc-component\/mini-decimal|@rc-component\/context)\//.test(
      normalized,
    )
  ) {
    return "vendor-rc-core";
  }
  if (/\/node_modules\/(rc-|@rc-component\/)/.test(normalized)) {
    return "vendor-rc-widgets";
  }
  if (
    /\/node_modules\/antd\/es\/(table|pagination|descriptions|list|transfer|upload)\//.test(
      normalized,
    )
  ) {
    return "vendor-antd-data";
  }
  if (/\/node_modules\/antd\//.test(normalized)) {
    return "vendor-antd";
  }
  return undefined;
}

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks: resolveVendorChunk,
      },
    },
  },
  server: {
    host: "0.0.0.0",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:7777",
        changeOrigin: true,
      },
      "/v1": {
        target: "http://127.0.0.1:7777",
        changeOrigin: true,
      },
    },
  },
});
