import {
  App as AntdApp,
  Button,
  Divider,
  Empty,
  Input,
  Modal,
  Popconfirm,
  Segmented,
  Space,
  Spin,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import { Ban, Copy, ExternalLink, Eye, Link2, Lock, Share2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  createSessionShare,
  fetchSessionShares,
  revokeSessionShare,
  type SessionShareItem,
} from "../api";

const { Text } = Typography;

interface SessionShareModalProps {
  open: boolean;
  sessionUid: string | null;
  sessionTitle?: string | null;
  onClose: () => void;
}

type ExpiryPreset = "1" | "7" | "30" | "never";

const EXPIRY_OPTIONS: Array<{ label: string; value: ExpiryPreset }> = [
  { label: "1 天", value: "1" },
  { label: "7 天", value: "7" },
  { label: "30 天", value: "30" },
  { label: "永久有效", value: "never" },
];

function renderShareStatusTag(status: string) {
  if (status === "active") {
    return (
      <Tag color="success" style={{ marginInlineEnd: 0 }}>
        有效
      </Tag>
    );
  }
  if (status === "revoked") {
    return (
      <Tag color="default" style={{ marginInlineEnd: 0 }}>
        已撤销
      </Tag>
    );
  }
  return (
    <Tag color="warning" style={{ marginInlineEnd: 0 }}>
      已过期
    </Tag>
  );
}

export function SessionShareModal({ open, sessionUid, sessionTitle, onClose }: SessionShareModalProps) {
  const { message } = AntdApp.useApp();
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [revokingUid, setRevokingUid] = useState<string | null>(null);
  const [shares, setShares] = useState<SessionShareItem[]>([]);

  const [customTitle, setCustomTitle] = useState("");
  const [expiry, setExpiry] = useState<ExpiryPreset>("7");
  const [lockSnapshot, setLockSnapshot] = useState(true);
  const [includeReasoning, setIncludeReasoning] = useState(false);
  const [includeTools, setIncludeTools] = useState(false);
  const [includeAttachments, setIncludeAttachments] = useState(false);

  const loadShares = useCallback(async () => {
    if (!sessionUid) return;
    setLoading(true);
    try {
      const items = await fetchSessionShares(sessionUid);
      setShares(items);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载分享链接列表失败");
    } finally {
      setLoading(false);
    }
  }, [message, sessionUid]);

  useEffect(() => {
    if (open && sessionUid) {
      setCustomTitle((sessionTitle || "").trim());
      setExpiry("7");
      setLockSnapshot(true);
      setIncludeReasoning(false);
      setIncludeTools(false);
      setIncludeAttachments(false);
      void loadShares();
    }
  }, [loadShares, open, sessionTitle, sessionUid]);

  const buildFullUrl = (sharePath: string | null) => {
    if (!sharePath) return "";
    return `${window.location.origin}${sharePath}`;
  };

  const copyShareUrl = async (sharePath: string | null) => {
    const url = buildFullUrl(sharePath);
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
      message.success("只读分享链接已复制到剪贴板");
    } catch {
      message.warning("复制失败，请手动选中链接复制");
    }
  };

  const handleCreate = async () => {
    if (!sessionUid) return;
    setCreating(true);
    try {
      const created = await createSessionShare(sessionUid, {
        title: customTitle.trim() || null,
        expires_in_days: expiry === "never" ? null : Number(expiry),
        lock_to_current_messages: lockSnapshot,
        include_reasoning: includeReasoning,
        include_tools: includeTools,
        include_attachments: includeAttachments,
      });
      await copyShareUrl(created.share_path);
      await loadShares();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "生成分享链接失败");
    } finally {
      setCreating(false);
    }
  };

  const handleRevoke = async (share: SessionShareItem) => {
    if (!sessionUid) return;
    setRevokingUid(share.share_uid);
    try {
      await revokeSessionShare(sessionUid, share.share_uid);
      message.success("已撤销该分享链接，外部访问将立即失效");
      await loadShares();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "撤销分享链接失败");
    } finally {
      setRevokingUid(null);
    }
  };

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      width={660}
      title={
        <Space size={8}>
          <Share2 size={16} style={{ color: "var(--yp-color-brand)" }} />
          <span>分享只读会话链接</span>
        </Space>
      }
      destroyOnHidden
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 14, marginTop: 10 }}>
        <div
          style={{
            padding: 14,
            borderRadius: "var(--yp-radius-lg)",
            border: "1px solid var(--yp-color-border)",
            background: "var(--yp-color-surface-subtle)",
            display: "flex",
            flexDirection: "column",
            gap: 12,
          }}
        >
          <div>
            <div style={{ fontSize: 12.5, fontWeight: 500, marginBottom: 6 }}>对外展示标题</div>
            <Input
              value={customTitle}
              onChange={(e) => setCustomTitle(e.target.value)}
              placeholder="留空沿用当前会话标题"
              maxLength={200}
            />
          </div>

          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
            <span style={{ fontSize: 12.5, fontWeight: 500 }}>链接有效期</span>
            <Segmented
              size="small"
              value={expiry}
              onChange={(val) => setExpiry(val as ExpiryPreset)}
              options={EXPIRY_OPTIONS}
            />
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
              <div>
                <div style={{ fontSize: 13, fontWeight: 500 }}>锁定截至当前的消息（推荐）</div>
                <div style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>
                  开启后，你后续在此会话中继续补充的新对话与产物不会暴露给旧链接
                </div>
              </div>
              <Switch size="small" checked={lockSnapshot} onChange={setLockSnapshot} />
            </div>

            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
              <div>
                <div style={{ fontSize: 13 }}>展示助手思考过程</div>
                <div style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>默认关闭，只向访客呈现干净的最终结论</div>
              </div>
              <Switch size="small" checked={includeReasoning} onChange={setIncludeReasoning} />
            </div>

            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
              <div>
                <div style={{ fontSize: 13 }}>展示脱敏后的工具调用摘要</div>
                <div style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>
                  仅展示工具名称、状态与耗时，严禁暴露原始敏感入参
                </div>
              </div>
              <Switch size="small" checked={includeTools} onChange={setIncludeTools} />
            </div>

            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
              <div>
                <div style={{ fontSize: 13 }}>公开用户上传的图片/文档附件</div>
                <div style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>
                  默认关闭以保护原始资料隐私；开启后访客可查看或下载快照内用户上传附件
                </div>
              </div>
              <Switch size="small" checked={includeAttachments} onChange={setIncludeAttachments} />
            </div>
          </div>

          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <Button
              type="primary"
              icon={<Link2 size={14} />}
              loading={creating}
              disabled={!sessionUid}
              onClick={() => void handleCreate()}
            >
              生成并复制只读链接
            </Button>
          </div>
        </div>

        <Divider style={{ margin: "2px 0" }} />

        <div>
          <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 10 }}>
            当前会话已生成的分享链接（{shares.length}）
          </div>
          {loading ? (
            <div style={{ display: "flex", justifyContent: "center", padding: "24px 0" }}>
              <Spin />
            </div>
          ) : shares.length === 0 ? (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description="暂未生成分享链接，点击上方按钮即可一键创建免登录只读页面"
              style={{ margin: "12px 0" }}
            />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 280, overflowY: "auto" }}>
              {shares.map((item) => {
                const fullUrl = buildFullUrl(item.share_path);
                const isActive = item.status === "active";
                return (
                  <div
                    key={item.share_uid}
                    style={{
                      border: "1px solid var(--yp-color-border)",
                      borderRadius: "var(--yp-radius-md)",
                      padding: "10px 12px",
                      background: "var(--yp-color-surface)",
                      opacity: isActive ? 1 : 0.72,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                      <Space size={6} wrap>
                        {renderShareStatusTag(item.status)}
                        <Text strong style={{ fontSize: 13 }}>
                          {item.title}
                        </Text>
                        <Tag color={item.is_locked_snapshot ? "blue" : "purple"} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                          <span style={{ display: "inline-flex", alignItems: "center", gap: 3 }}>
                            {item.is_locked_snapshot ? <Lock size={10} /> : null}
                            {item.is_locked_snapshot ? "锁定快照" : "实时同步"}
                          </span>
                        </Tag>
                        <span style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)", display: "inline-flex", alignItems: "center", gap: 3 }}>
                          <Eye size={12} />
                          {item.view_count} 次浏览
                        </span>
                      </Space>

                      <Space size={4}>
                        {isActive && fullUrl ? (
                          <>
                            <Tooltip title="复制链接">
                              <Button
                                size="small"
                                icon={<Copy size={12} />}
                                onClick={() => void copyShareUrl(item.share_path)}
                              >
                                复制
                              </Button>
                            </Tooltip>
                            <Tooltip title="新标签页打开只读预览">
                              <Button
                                size="small"
                                icon={<ExternalLink size={12} />}
                                onClick={() => window.open(fullUrl, "_blank", "noopener,noreferrer")}
                              />
                            </Tooltip>
                            <Popconfirm
                              title="确认立即撤销该分享链接？"
                              description="撤销后外部人员将无法再通过此链接访问对话或产物。"
                              okText="撤销"
                              cancelText="取消"
                              okButtonProps={{ danger: true }}
                              onConfirm={() => void handleRevoke(item)}
                            >
                              <Button
                                size="small"
                                danger
                                loading={revokingUid === item.share_uid}
                                icon={<Ban size={12} />}
                              >
                                撤销
                              </Button>
                            </Popconfirm>
                          </>
                        ) : null}
                      </Space>
                    </div>

                    {fullUrl ? (
                      <div
                        className="yp-mono"
                        style={{
                          marginTop: 6,
                          fontSize: 11.5,
                          color: "var(--yp-color-text-muted)",
                          wordBreak: "break-all",
                        }}
                      >
                        {fullUrl}
                      </div>
                    ) : null}

                    <div style={{ marginTop: 4, fontSize: 11.5, color: "var(--yp-color-text-muted)", display: "flex", gap: 12, flexWrap: "wrap" }}>
                      <span>创建于 {item.create_time || "-"}</span>
                      <span>{item.expires_at ? `有效期至 ${item.expires_at}` : "永久有效"}</span>
                      {item.include_reasoning ? <span>含思考过程</span> : null}
                      {item.include_tools ? <span>含工具摘要</span> : null}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </Modal>
  );
}
