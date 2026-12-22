import { Alert, App as AntdApp, Button, Drawer, Empty, Segmented, Space, Spin, Table, Tabs, Tag } from "antd";
import { ChevronLeft, ChevronRight, Copy, Download, Maximize2, Minimize2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import {
  ApiError,
  downloadArtifactFile,
  fetchArtifactBlob,
  fetchArtifactPreview,
  type ArtifactMeta,
  type ArtifactPreviewResult,
  type ArtifactPreviewSheet,
} from "../api";
import { sanitizeDocxContainer } from "../utils/sanitize";

interface ArtifactPreviewDrawerProps {
  artifact: ArtifactMeta | null;
  artifacts?: ArtifactMeta[];
  onSelectArtifact?: (artifact: ArtifactMeta) => void;
  onClose: () => void;
  mode?: "drawer" | "split";
  previewFetcher?: (artifactUid: string) => Promise<ArtifactPreviewResult>;
  blobFetcher?: (artifactUid: string) => Promise<{ blob: Blob; contentType: string }>;
  downloader?: (artifactUid: string, fallbackFilename: string) => Promise<void>;
}

function formatBytes(size: number): string {
  if (!size) return "0 B";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(2)} MB`;
}

function renderSheetTable(sheet: ArtifactPreviewSheet) {
  const maxCols = Math.max(
    sheet.headers.length,
    ...sheet.rows.slice(0, 50).map((r) => r.length),
    0,
  );
  const columns = Array.from({ length: maxCols }, (_, idx) => ({
    title: sheet.headers[idx] || `列 ${idx + 1}`,
    dataIndex: `c_${idx}`,
    key: `c_${idx}`,
    ellipsis: true,
    width: 150,
  }));
  const dataSource = sheet.rows.map((r, rIdx) => {
    const rec: Record<string, string | number> = { key: rIdx };
    for (let i = 0; i < maxCols; i += 1) {
      rec[`c_${i}`] = r[i] ?? "";
    }
    return rec;
  });
  return (
    <div>
      {sheet.truncated ? (
        <Alert type="info" showIcon message="表格行数超过 200 行，当前仅展示前 200 行，完整数据请下载原文件。" style={{ marginBottom: 10 }} />
      ) : null}
      <Table
        size="small"
        bordered
        columns={columns}
        dataSource={dataSource}
        scroll={{ x: "max-content", y: "62vh" }}
        pagination={dataSource.length > 50 ? { pageSize: 50, showSizeChanger: false } : false}
      />
    </div>
  );
}

export function ArtifactPreviewDrawer({
  artifact,
  artifacts,
  onSelectArtifact,
  onClose,
  mode = "drawer",
  previewFetcher = fetchArtifactPreview,
  blobFetcher = fetchArtifactBlob,
  downloader = downloadArtifactFile,
}: ArtifactPreviewDrawerProps) {
  const { message } = AntdApp.useApp();
  const [expanded, setExpanded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [preview, setPreview] = useState<ArtifactPreviewResult | null>(null);
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [docxFallback, setDocxFallback] = useState(false);
  const [viewMode, setViewMode] = useState<"rendered" | "source">("rendered");
  const [slideIdx, setSlideIdx] = useState(0);
  const [downloading, setDownloading] = useState(false);
  const docxContainerRef = useRef<HTMLDivElement | null>(null);
  const blobUrlRef = useRef<string | null>(null);
  const artifactUid = artifact?.artifact_uid ?? null;

  const replaceBlobUrl = useCallback((nextUrl: string | null) => {
    if (blobUrlRef.current && blobUrlRef.current !== nextUrl) {
      URL.revokeObjectURL(blobUrlRef.current);
    }
    blobUrlRef.current = nextUrl;
    setBlobUrl(nextUrl);
  }, []);

  useEffect(() => {
    return () => {
      if (blobUrlRef.current) {
        URL.revokeObjectURL(blobUrlRef.current);
        blobUrlRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!artifactUid) {
      setPreview(null);
      setErrorMsg(null);
      setDocxFallback(false);
      setViewMode("rendered");
      setSlideIdx(0);
      replaceBlobUrl(null);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setErrorMsg(null);
    setPreview(null);
    setDocxFallback(false);
    setViewMode("rendered");
    setSlideIdx(0);
    replaceBlobUrl(null);

    const run = async () => {
      try {
        const res = await previewFetcher(artifactUid);
        if (cancelled) return;
        setPreview(res);

        if (res.preview_type === "pdf" || res.preview_type === "image") {
          const { blob, contentType } = await blobFetcher(artifactUid);
          if (cancelled) return;
          const typedBlob =
            res.preview_type === "pdf" && blob.type !== "application/pdf"
              ? new Blob([blob], { type: "application/pdf" })
              : blob.type
                ? blob
                : new Blob([blob], { type: contentType });
          replaceBlobUrl(URL.createObjectURL(typedBlob));
        } else if (res.preview_type === "docx") {
          const { blob } = await blobFetcher(artifactUid);
          if (cancelled) return;
          try {
            const { renderAsync } = await import("docx-preview");
            if (cancelled) return;
            // 等待容器挂载一帧
            await new Promise((resolve) => window.requestAnimationFrame(resolve));
            if (cancelled || !docxContainerRef.current) return;
            docxContainerRef.current.innerHTML = "";
            await renderAsync(blob, docxContainerRef.current, undefined, {
              className: "yp-docx",
              inWrapper: true,
              ignoreWidth: false,
              ignoreHeight: true,
              breakPages: true,
              useBase64URL: true,
              renderAltChunks: false,
            });
            if (!cancelled && docxContainerRef.current) {
              sanitizeDocxContainer(docxContainerRef.current);
            }
          } catch {
            if (!cancelled) {
              setDocxFallback(true);
            }
          }
        }
      } catch (err) {
        if (!cancelled) {
          setErrorMsg(err instanceof ApiError ? err.message : "加载产物预览失败");
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    };

    void run();
    return () => {
      cancelled = true;
    };
  }, [artifactUid, blobFetcher, previewFetcher, replaceBlobUrl]);

  const formattedCode = useMemo(() => {
    if (!preview?.content) return "";
    if (preview.language === "json") {
      try {
        return JSON.stringify(JSON.parse(preview.content), null, 2);
      } catch {
        return preview.content;
      }
    }
    return preview.content;
  }, [preview?.content, preview?.language]);

  const copyableText = preview?.content || preview?.raw_text || "";

  const handleCopy = async () => {
    if (!copyableText) return;
    try {
      await navigator.clipboard.writeText(copyableText);
      message.success("已复制到剪贴板");
    } catch {
      message.error("复制失败");
    }
  };

  const handleDownload = async () => {
    if (!artifact) return;
    setDownloading(true);
    try {
      await downloader(artifact.artifact_uid, artifact.name);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "下载产物失败");
    } finally {
      setDownloading(false);
    }
  };

  const slides = preview?.slides || [];
  const activeSlide = slides[slideIdx] || null;
  const sheets = preview?.sheets || [];

  const headerTitle = artifact ? (
    <Space size={8} wrap>
      <span style={{ fontWeight: 600 }}>{artifact.name}</span>
      {preview?.ext ? (
        <Tag color="blue" className="yp-mono" style={{ marginInlineEnd: 0 }}>
          {preview.ext.replace(".", "").toUpperCase()}
        </Tag>
      ) : null}
      <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)", fontWeight: 400 }}>
        {formatBytes(preview?.size_bytes ?? artifact.size_bytes)}
      </span>
    </Space>
  ) : (
    "产物预览"
  );

  const navList = artifacts && artifacts.length > 1 ? artifacts : [];
  const navIndex = useMemo(() => {
    if (!artifact || !navList.length) return -1;
    return navList.findIndex((a) => a.artifact_uid === artifact.artifact_uid);
  }, [artifact, navList]);

  const headerExtra = (
    <Space size={6}>
      {navIndex >= 0 && onSelectArtifact ? (
        <Space size={4} style={{ marginRight: 4 }}>
          <Button
            size="small"
            aria-label="上一份产物"
            icon={<ChevronLeft size={13} />}
            disabled={navIndex <= 0}
            onClick={() => {
              if (navIndex > 0) onSelectArtifact(navList[navIndex - 1]);
            }}
          />
          <span className="yp-mono" style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)", minWidth: 34, textAlign: "center" }}>
            {navIndex + 1}/{navList.length}
          </span>
          <Button
            size="small"
            aria-label="下一份产物"
            icon={<ChevronRight size={13} />}
            disabled={navIndex >= navList.length - 1}
            onClick={() => {
              if (navIndex < navList.length - 1) onSelectArtifact(navList[navIndex + 1]);
            }}
          />
        </Space>
      ) : null}
      {copyableText ? (
        <Button size="small" icon={<Copy size={13} />} onClick={() => void handleCopy()}>
          复制
        </Button>
      ) : null}
      <Button
        size="small"
        icon={expanded ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
        onClick={() => setExpanded((v) => !v)}
      >
        {expanded ? "收窄" : "宽屏"}
      </Button>
      <Button type="primary" size="small" icon={<Download size={13} />} loading={downloading} onClick={() => void handleDownload()}>
        下载
      </Button>
      {mode === "split" ? (
        <Button type="text" size="small" aria-label="关闭预览" icon={<X size={15} />} onClick={onClose} />
      ) : null}
    </Space>
  );

  const previewBody = (
    <Spin spinning={loading} tip="正在渲染预览...">
        {errorMsg ? (
          <Alert type="error" showIcon message={errorMsg} />
        ) : !preview ? (
          <div style={{ minHeight: 240 }} />
        ) : preview.preview_type === "docx" ? (
          <div>
            {!docxFallback ? (
              <div
                ref={docxContainerRef}
                style={{
                  background: "#f3f4f6",
                  borderRadius: "var(--yp-radius-md)",
                  border: "1px solid var(--yp-color-border)",
                  minHeight: 420,
                  maxHeight: "78vh",
                  overflow: "auto",
                  padding: 12,
                }}
              />
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {(preview.blocks || []).map((b, idx) =>
                  b.type === "table" && b.rows ? (
                    <div key={idx} style={{ overflowX: "auto" }}>
                      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                        <tbody>
                          {b.rows.map((r, rIdx) => (
                            <tr key={rIdx}>
                              {r.map((cell, cIdx) => (
                                <td
                                  key={cIdx}
                                  style={{
                                    border: "1px solid var(--yp-color-border)",
                                    padding: "6px 8px",
                                    fontWeight: rIdx === 0 ? 600 : 400,
                                    background: rIdx === 0 ? "var(--yp-color-surface-muted)" : "transparent",
                                  }}
                                >
                                  {cell}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <div
                      key={idx}
                      style={{
                        fontWeight: b.type === "heading" ? 600 : 400,
                        fontSize: b.type === "heading" ? (b.level === 1 ? 18 : 15) : 13,
                        lineHeight: 1.7,
                      }}
                    >
                      {b.text}
                    </div>
                  ),
                )}
              </div>
            )}
          </div>
        ) : preview.preview_type === "pdf" ? (
          blobUrl ? (
            <iframe
              src={blobUrl}
              title={artifact?.name || "PDF Preview"}
              style={{
                width: "100%",
                height: "78vh",
                border: "1px solid var(--yp-color-border)",
                borderRadius: "var(--yp-radius-md)",
                background: "#fff",
              }}
            />
          ) : (
            <div style={{ minHeight: 260 }} />
          )
        ) : preview.preview_type === "pptx" ? (
          slides.length === 0 ? (
            <Empty description="未能从该 .pptx 中解析出幻灯片内容，请点击右上角下载查看。" />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                <Space size={6}>
                  <Button
                    size="small"
                    icon={<ChevronLeft size={14} />}
                    disabled={slideIdx <= 0}
                    onClick={() => setSlideIdx((i) => Math.max(0, i - 1))}
                  >
                    上一页
                  </Button>
                  <span className="yp-mono" style={{ fontSize: 12 }}>
                    {slideIdx + 1} / {slides.length}
                  </span>
                  <Button
                    size="small"
                    icon={<ChevronRight size={14} />}
                    disabled={slideIdx >= slides.length - 1}
                    onClick={() => setSlideIdx((i) => Math.min(slides.length - 1, i + 1))}
                  >
                    下一页
                  </Button>
                </Space>
                <Space size={4} wrap>
                  {slides.map((s, i) => (
                    <Button
                      key={s.index}
                      size="small"
                      type={i === slideIdx ? "primary" : "default"}
                      onClick={() => setSlideIdx(i)}
                    >
                      {s.index}
                    </Button>
                  ))}
                </Space>
              </div>

              {activeSlide ? (
                <div
                  style={{
                    border: "1px solid var(--yp-color-border)",
                    borderRadius: "var(--yp-radius-lg)",
                    background: "var(--yp-color-surface)",
                    padding: "24px 28px",
                    minHeight: 380,
                    display: "flex",
                    flexDirection: "column",
                    gap: 14,
                    boxShadow: "var(--yp-shadow-sm)",
                  }}
                >
                  <div style={{ fontSize: 20, fontWeight: 600, borderBottom: "1px solid var(--yp-color-border-subtle)", paddingBottom: 10 }}>
                    {activeSlide.title}
                  </div>
                  {activeSlide.paragraphs.length > 0 ? (
                    <ul style={{ margin: 0, paddingLeft: 20, display: "flex", flexDirection: "column", gap: 6, fontSize: 14, lineHeight: 1.65 }}>
                      {activeSlide.paragraphs.map((p, idx) => (
                        <li key={idx}>{p}</li>
                      ))}
                    </ul>
                  ) : null}
                  {activeSlide.tables.map((tbl, tIdx) => (
                    <div key={tIdx} style={{ overflowX: "auto" }}>
                      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                        <tbody>
                          {tbl.map((row, rIdx) => (
                            <tr key={rIdx}>
                              {row.map((cell, cIdx) => (
                                <td
                                  key={cIdx}
                                  style={{
                                    border: "1px solid var(--yp-color-border)",
                                    padding: "6px 8px",
                                    fontWeight: rIdx === 0 ? 600 : 400,
                                    background: rIdx === 0 ? "var(--yp-color-surface-muted)" : "transparent",
                                  }}
                                >
                                  {cell}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ))}
                  {activeSlide.notes ? (
                    <div
                      style={{
                        marginTop: "auto",
                        padding: "10px 12px",
                        borderRadius: "var(--yp-radius-sm)",
                        background: "var(--yp-color-surface-muted)",
                        fontSize: 12,
                        color: "var(--yp-color-text-secondary)",
                        whiteSpace: "pre-wrap",
                      }}
                    >
                      <strong>演讲者备注：</strong>
                      {activeSlide.notes}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          )
        ) : preview.preview_type === "html" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <Segmented
                size="small"
                value={viewMode}
                onChange={(v) => setViewMode(v as "rendered" | "source")}
                options={[
                  { value: "rendered", label: "渲染预览（沙箱隔离）" },
                  { value: "source", label: "HTML 源码" },
                ]}
              />
              {preview.truncated ? <Tag color="gold">已截断（256 KB）</Tag> : null}
            </div>
            {viewMode === "rendered" ? (
              <iframe
                className="yp-iframe-sandbox"
                sandbox="allow-scripts"
                srcDoc={preview.content || ""}
                title={artifact?.name || "HTML Preview"}
                style={{ width: "100%", height: "74vh", border: "1px solid var(--yp-color-border)", borderRadius: "var(--yp-radius-md)", background: "#fff" }}
              />
            ) : (
              <pre
                className="yp-mono"
                style={{
                  margin: 0,
                  padding: 12,
                  borderRadius: "var(--yp-radius-md)",
                  border: "1px solid var(--yp-color-border)",
                  background: "var(--yp-color-surface-muted)",
                  fontSize: 12,
                  maxHeight: "74vh",
                  overflow: "auto",
                  whiteSpace: "pre-wrap",
                }}
              >
                {preview.content || ""}
              </pre>
            )}
          </div>
        ) : preview.preview_type === "table" ? (
          sheets.length === 0 ? (
            <Empty description="表格内容为空" />
          ) : sheets.length === 1 ? (
            renderSheetTable(sheets[0])
          ) : (
            <Tabs
              size="small"
              items={sheets.map((sh, idx) => ({
                key: `${idx}_${sh.name}`,
                label: sh.name,
                children: renderSheetTable(sh),
              }))}
            />
          )
        ) : preview.preview_type === "image" ? (
          blobUrl ? (
            <div style={{ display: "flex", justifyContent: "center", padding: 12, background: "var(--yp-color-surface-muted)", borderRadius: "var(--yp-radius-md)" }}>
              <img
                src={blobUrl}
                alt={artifact?.name || "Image Preview"}
                style={{ maxWidth: "100%", maxHeight: "74vh", objectFit: "contain", borderRadius: 4 }}
              />
            </div>
          ) : (
            <div style={{ minHeight: 240 }} />
          )
        ) : preview.preview_type === "markdown" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <Segmented
              size="small"
              style={{ alignSelf: "flex-start" }}
              value={viewMode}
              onChange={(v) => setViewMode(v as "rendered" | "source")}
              options={[
                { value: "rendered", label: "渲染视图" },
                { value: "source", label: "Markdown 源码" },
              ]}
            />
            {viewMode === "rendered" ? (
              <div className="yp-markdown">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>{preview.content || ""}</ReactMarkdown>
              </div>
            ) : (
              <pre
                className="yp-mono"
                style={{
                  margin: 0,
                  padding: 12,
                  borderRadius: "var(--yp-radius-md)",
                  border: "1px solid var(--yp-color-border)",
                  background: "var(--yp-color-surface-muted)",
                  fontSize: 12,
                  maxHeight: "74vh",
                  overflow: "auto",
                  whiteSpace: "pre-wrap",
                }}
              >
                {preview.content || ""}
              </pre>
            )}
          </div>
        ) : preview.preview_type === "code" || preview.preview_type === "text" ? (
          <pre
            className="yp-mono"
            style={{
              margin: 0,
              padding: 12,
              borderRadius: "var(--yp-radius-md)",
              border: "1px solid var(--yp-color-border)",
              background: "var(--yp-color-surface-muted)",
              fontSize: 12,
              lineHeight: 1.55,
              maxHeight: "76vh",
              overflow: "auto",
              whiteSpace: "pre-wrap",
              wordBreak: "break-word",
            }}
          >
            {formattedCode}
          </pre>
        ) : (
          <div
            style={{
              padding: 36,
              textAlign: "center",
              border: "1px solid var(--yp-color-border)",
              borderRadius: "var(--yp-radius-md)",
              background: "var(--yp-color-surface-muted)",
            }}
          >
            <div style={{ fontSize: 14, fontWeight: 500, marginBottom: 8 }}>暂不支持在线渲染该格式</div>
            <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)", marginBottom: 16 }}>
              {preview.reason || "请点击下方按钮下载到本地应用查看"}
            </div>
            <Button type="primary" icon={<Download size={14} />} loading={downloading} onClick={() => void handleDownload()}>
              下载原文件
            </Button>
          </div>
        )}
      </Spin>
  );

  if (mode === "split") {
    if (!artifact) {
      return null;
    }
    return (
      <aside className={`yp-canvas-pane${expanded ? " is-expanded" : ""}`} aria-label="产物预览画布">
        <div className="yp-canvas-pane-header">
          <div className="yp-canvas-pane-title">{headerTitle}</div>
          <div className="yp-canvas-pane-actions">{headerExtra}</div>
        </div>
        <div className="yp-canvas-pane-body">{previewBody}</div>
      </aside>
    );
  }

  return (
    <Drawer
      title={headerTitle}
      open={Boolean(artifact)}
      onClose={onClose}
      width={expanded ? "94vw" : 840}
      extra={headerExtra}
    >
      {previewBody}
    </Drawer>
  );
}

export default ArtifactPreviewDrawer;
