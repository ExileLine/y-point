import { App as AntdApp, Button, Collapse, Empty, Space, Spin, Tag, Tooltip, Typography } from "antd";
import {
  Bot,
  Brain,
  Check,
  Clock,
  Copy,
  Eye,
  FileText,
  Lock,
  Moon,
  Paperclip,
  Sun,
  UsersRound,
  Wrench,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import ReactMarkdown from "react-markdown";
import { Link, useParams } from "react-router-dom";
import remarkGfm from "remark-gfm";

import {
  ApiError,
  downloadPublicShareArtifactFile,
  fetchPublicShareArtifactBlob,
  fetchPublicShareArtifactPreview,
  fetchPublicShareDetail,
  type ArtifactMeta,
  type PublicShareDetail,
} from "../api";
import { ArtifactPreviewDrawer } from "../components/ArtifactPreviewDrawer";
import { BrandLogo } from "../components/BrandLogo";
import { StatusBadge } from "../components/StatusBadge";
import { useTheme } from "../ThemeProvider";

const { Title } = Typography;

const TEAM_MODE_LABELS: Record<string, { label: string; color: string }> = {
  coordinator: { label: "自由协调", color: "blue" },
  pipeline: { label: "顺序接力 SOP", color: "purple" },
  parallel_review: { label: "并行 + 质检审核", color: "gold" },
};

function formatBytes(size: number): string {
  if (!size) return "0 B";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(2)} MB`;
}

export default function PublicSharePage() {
  const { shareToken } = useParams<{ shareToken: string }>();
  const { message } = AntdApp.useApp();
  const { resolvedTheme, setPreference } = useTheme();

  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [detail, setDetail] = useState<PublicShareDetail | null>(null);
  const [copiedMd, setCopiedMd] = useState(false);
  const [activeArtifact, setActiveArtifact] = useState<ArtifactMeta | null>(null);

  useEffect(() => {
    if (!shareToken) {
      setErrorMsg("分享链接缺少访问令牌");
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setErrorMsg(null);
    void fetchPublicShareDetail(shareToken)
      .then((res) => {
        if (!cancelled) {
          setDetail(res);
          document.title = `${res.title} · Y-Point 共享报告`;
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setErrorMsg(err instanceof ApiError ? err.message : "分享链接不存在、已过期或已被撤销");
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [shareToken]);

  const previewFetcher = useCallback(
    (artifactUid: string) => fetchPublicShareArtifactPreview(shareToken || "", artifactUid),
    [shareToken],
  );

  const blobFetcher = useCallback(
    (artifactUid: string) => fetchPublicShareArtifactBlob(shareToken || "", artifactUid),
    [shareToken],
  );

  const downloader = useCallback(
    (artifactUid: string, fallbackName: string) =>
      downloadPublicShareArtifactFile(shareToken || "", artifactUid, fallbackName),
    [shareToken],
  );

  const artifactsByRun = useMemo(() => {
    const map = new Map<string, ArtifactMeta[]>();
    for (const art of detail?.artifacts || []) {
      const key = art.root_run_uid || art.run_uid || "__root__";
      const list = map.get(key) || [];
      list.push(art);
      map.set(key, list);
    }
    return map;
  }, [detail?.artifacts]);

  const handleCopyMarkdown = async () => {
    if (!detail) return;
    const lines: string[] = [`# ${detail.title}`, ""];
    for (const m of detail.messages) {
      lines.push(m.role === "user" ? "## 提问" : `## ${detail.team_name || detail.agent_name}`);
      lines.push("");
      lines.push(m.content_text || "");
      lines.push("");
    }
    try {
      await navigator.clipboard.writeText(lines.join("\n"));
      setCopiedMd(true);
      message.success("已复制全文 Markdown");
      window.setTimeout(() => setCopiedMd(false), 1800);
    } catch {
      message.warning("复制失败，请手动选中复制");
    }
  };

  return (
    <div
      style={{
        minHeight: "100vh",
        background: "var(--yp-color-bg)",
        color: "var(--yp-color-text)",
        display: "flex",
        flexDirection: "column",
      }}
    >
      <header
        style={{
          position: "sticky",
          top: 0,
          zIndex: 20,
          background: "var(--yp-color-surface)",
          borderBottom: "1px solid var(--yp-color-border)",
          padding: "12px 24px",
        }}
      >
        <div
          style={{
            maxWidth: 980,
            margin: "0 auto",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <Space size={10} wrap>
            <BrandLogo size={24} />
            <Tag color="blue" style={{ marginInlineEnd: 0 }}>
              只读分享
            </Tag>
            {detail?.team_name ? (
              <Tag color="geekblue" style={{ marginInlineEnd: 0, display: "inline-flex", alignItems: "center", gap: 4 }}>
                <UsersRound size={11} />
                <span>{detail.team_name}</span>
              </Tag>
            ) : detail?.agent_name ? (
              <Tag style={{ marginInlineEnd: 0, display: "inline-flex", alignItems: "center", gap: 4 }}>
                <Bot size={11} />
                <span>{detail.agent_name}</span>
              </Tag>
            ) : null}
            {detail?.team_collaboration_mode && TEAM_MODE_LABELS[detail.team_collaboration_mode] ? (
              <Tag color={TEAM_MODE_LABELS[detail.team_collaboration_mode].color} style={{ marginInlineEnd: 0 }}>
                {TEAM_MODE_LABELS[detail.team_collaboration_mode].label}
              </Tag>
            ) : null}
          </Space>

          <Space size={8}>
            {detail ? (
              <Button
                size="small"
                icon={copiedMd ? <Check size={13} /> : <Copy size={13} />}
                onClick={() => void handleCopyMarkdown()}
              >
                {copiedMd ? "已复制" : "复制 Markdown"}
              </Button>
            ) : null}
            <Tooltip title={resolvedTheme === "dark" ? "切换浅色主题" : "切换深色主题"}>
              <Button
                size="small"
                type="text"
                icon={resolvedTheme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
                onClick={() => setPreference(resolvedTheme === "dark" ? "light" : "dark")}
              />
            </Tooltip>
            <Link to="/login">
              <Button size="small" type="primary">
                进入 Y-Point
              </Button>
            </Link>
          </Space>
        </div>
      </header>

      <main style={{ flex: 1, padding: "28px 20px 64px" }}>
        <div style={{ maxWidth: 880, margin: "0 auto" }}>
          {loading ? (
            <div style={{ display: "flex", justifyContent: "center", padding: "96px 0" }}>
              <Spin size="large" />
            </div>
          ) : errorMsg || !detail ? (
            <div
              style={{
                border: "1px solid var(--yp-color-border)",
                borderRadius: "var(--yp-radius-xl)",
                background: "var(--yp-color-surface)",
                padding: "56px 24px",
                textAlign: "center",
              }}
            >
              <Empty description={errorMsg || "分享链接不存在、已过期或已被撤销"}>
                <Link to="/login">
                  <Button type="primary">返回 Y-Point 登录页</Button>
                </Link>
              </Empty>
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 22 }}>
              <div
                style={{
                  borderBottom: "1px solid var(--yp-color-border)",
                  paddingBottom: 16,
                }}
              >
                <Title level={3} style={{ margin: "0 0 10px" }}>
                  {detail.title}
                </Title>
                <Space size={14} wrap style={{ fontSize: 12.5, color: "var(--yp-color-text-muted)" }}>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                    <Lock size={12} />
                    {detail.is_locked_snapshot ? "已锁定历史快照" : "实时只读视图"}
                  </span>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                    <Eye size={12} />
                    {detail.view_count} 次访问
                  </span>
                  {detail.created_at ? (
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <Clock size={12} />
                      分享于 {detail.created_at}
                    </span>
                  ) : null}
                  <span>{detail.expires_at ? `有效期至 ${detail.expires_at}` : "永久有效"}</span>
                </Space>
              </div>

              {detail.artifacts.length > 0 ? (
                <div
                  style={{
                    border: "1px solid var(--yp-color-border)",
                    borderRadius: "var(--yp-radius-lg)",
                    background: "var(--yp-color-surface)",
                    padding: "12px 14px",
                  }}
                >
                  <div style={{ fontSize: 12.5, fontWeight: 600, marginBottom: 8 }}>
                    关联交付产物（{detail.artifacts.length}，点击在线预览或下载）
                  </div>
                  <Space size={[8, 8]} wrap>
                    {detail.artifacts.map((art) => (
                      <Button
                        key={art.artifact_uid}
                        size="small"
                        icon={<FileText size={13} />}
                        onClick={() => setActiveArtifact(art)}
                      >
                        <span>{art.name}</span>
                        <span className="yp-mono" style={{ fontSize: 11, opacity: 0.65, marginLeft: 4 }}>
                          {formatBytes(art.size_bytes)}
                        </span>
                      </Button>
                    ))}
                  </Space>
                </div>
              ) : null}

              <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
                {detail.messages.map((msg) => {
                  const isUser = msg.role === "user";
                  const msgArtifacts = !isUser && msg.run_uid ? artifactsByRun.get(msg.run_uid) || [] : [];
                  return (
                    <div
                      key={msg.message_uid}
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        alignItems: isUser ? "flex-end" : "stretch",
                        gap: 8,
                      }}
                    >
                      {isUser ? (
                        <div className="yp-msg-user" style={{ maxWidth: "82%" }}>
                          {msg.attachments && msg.attachments.length > 0 ? (
                            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: msg.content_text ? 8 : 0 }}>
                              {msg.attachments.map((att) => {
                                const isImg = att.kind === "image" || (att.mime_type || "").startsWith("image/");
                                return isImg ? (
                                  <a
                                    key={att.attachment_uid}
                                    href={att.content_url}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    style={{ display: "inline-block" }}
                                  >
                                    <img
                                      src={att.content_url}
                                      alt={att.filename}
                                      style={{
                                        maxWidth: 220,
                                        maxHeight: 160,
                                        borderRadius: "var(--yp-radius-md)",
                                        border: "1px solid var(--yp-color-border)",
                                        objectFit: "cover",
                                      }}
                                    />
                                  </a>
                                ) : (
                                  <a
                                    key={att.attachment_uid}
                                    href={att.content_url}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    style={{
                                      display: "inline-flex",
                                      alignItems: "center",
                                      gap: 6,
                                      padding: "4px 10px",
                                      borderRadius: "var(--yp-radius-md)",
                                      border: "1px solid var(--yp-color-border)",
                                      background: "var(--yp-color-surface)",
                                      color: "var(--yp-color-text)",
                                      fontSize: 12,
                                      textDecoration: "none",
                                    }}
                                  >
                                    <Paperclip size={12} />
                                    <span>{att.filename}</span>
                                    <span className="yp-mono" style={{ fontSize: 11, opacity: 0.65 }}>
                                      {formatBytes(att.size_bytes)}
                                    </span>
                                  </a>
                                );
                              })}
                            </div>
                          ) : null}
                          <div style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{msg.content_text}</div>
                        </div>
                      ) : (
                        <div
                          className="yp-msg-assistant"
                          style={{
                            border: "1px solid var(--yp-color-border)",
                            borderRadius: "var(--yp-radius-lg)",
                            background: "var(--yp-color-surface)",
                            padding: "16px 20px",
                          }}
                        >
                          {detail.include_reasoning && msg.reasoning_text ? (
                            <Collapse
                              size="small"
                              style={{ marginBottom: 12 }}
                              items={[
                                {
                                  key: "reasoning",
                                  label: (
                                    <Space size={6}>
                                      <Brain size={14} />
                                      <span>思考过程</span>
                                    </Space>
                                  ),
                                  children: (
                                    <div
                                      style={{
                                        whiteSpace: "pre-wrap",
                                        fontSize: 12.5,
                                        color: "var(--yp-color-text-secondary)",
                                        lineHeight: 1.65,
                                      }}
                                    >
                                      {msg.reasoning_text}
                                    </div>
                                  ),
                                },
                              ]}
                            />
                          ) : null}

                          {detail.include_tools && msg.tool_invocations.length > 0 ? (
                            <div
                              style={{
                                marginBottom: 12,
                                padding: "8px 10px",
                                borderRadius: "var(--yp-radius-md)",
                                background: "var(--yp-color-surface-subtle)",
                                border: "1px solid var(--yp-color-border)",
                                display: "flex",
                                flexDirection: "column",
                                gap: 6,
                              }}
                            >
                              <div style={{ fontSize: 12, fontWeight: 500, display: "inline-flex", alignItems: "center", gap: 5 }}>
                                <Wrench size={12} />
                                <span>工具调用摘要（{msg.tool_invocations.length}）</span>
                              </div>
                              <Space size={[6, 6]} wrap>
                                {msg.tool_invocations.map((t, idx) => (
                                  <Tag key={`${t.tool_name}-${idx}`} style={{ marginInlineEnd: 0, fontSize: 11.5 }}>
                                    <Space size={4}>
                                      {t.is_subagent && t.agent_name ? (
                                        <span style={{ opacity: 0.72 }}>[{t.agent_name}]</span>
                                      ) : null}
                                      <span className="yp-mono">{t.tool_name}</span>
                                      <StatusBadge value={t.state} />
                                      {typeof t.duration_ms === "number" ? (
                                        <span className="yp-mono" style={{ opacity: 0.7 }}>
                                          {t.duration_ms}ms
                                        </span>
                                      ) : null}
                                    </Space>
                                  </Tag>
                                ))}
                              </Space>
                            </div>
                          ) : null}

                          <div className="yp-markdown">
                            <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content_text || ""}</ReactMarkdown>
                          </div>

                          {msgArtifacts.length > 0 ? (
                            <div style={{ marginTop: 12, display: "flex", flexWrap: "wrap", gap: 8 }}>
                              {msgArtifacts.map((art) => (
                                <Button
                                  key={art.artifact_uid}
                                  size="small"
                                  icon={<FileText size={13} />}
                                  onClick={() => setActiveArtifact(art)}
                                >
                                  {art.name}
                                </Button>
                              ))}
                            </div>
                          ) : null}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>

              <div
                style={{
                  marginTop: 16,
                  paddingTop: 16,
                  borderTop: "1px solid var(--yp-color-border)",
                  textAlign: "center",
                  fontSize: 12,
                  color: "var(--yp-color-text-muted)",
                }}
              >
                由 Y-Point 自托管多 Agent 团队协作平台生成并脱敏只读分享
              </div>
            </div>
          )}
        </div>
      </main>

      <ArtifactPreviewDrawer
        artifact={activeArtifact}
        artifacts={detail?.artifacts}
        onSelectArtifact={setActiveArtifact}
        onClose={() => setActiveArtifact(null)}
        previewFetcher={previewFetcher}
        blobFetcher={blobFetcher}
        downloader={downloader}
      />
    </div>
  );
}
