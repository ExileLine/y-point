import { App as AntdApp, Button, Input, Select, Space, Table, Tag, Tooltip } from "antd";
import { Copy, Flame, PackageCheck, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  ensureAuthenticatedSession,
  fetchSandboxAudits,
  fetchSandboxStatus,
  getCachedUser,
  warmupSandboxImage,
  type SandboxAuditItem,
  type SandboxGovernanceStatus,
} from "../api";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

export default function SandboxPage() {
  const { message } = AntdApp.useApp();
  const [isAdmin, setIsAdmin] = useState<boolean>(() => Boolean(getCachedUser()?.is_admin));
  const [status, setStatus] = useState<SandboxGovernanceStatus | null>(null);
  const [loadingStatus, setLoadingStatus] = useState(true);
  const [warmupImage, setWarmupImage] = useState<string>("");
  const [warmingUp, setWarmingUp] = useState(false);

  const [audits, setAudits] = useState<SandboxAuditItem[]>([]);
  const [auditsTotal, setAuditsTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [stateFilter, setStateFilter] = useState<string | undefined>(undefined);
  const [sourceFilter, setSourceFilter] = useState<string | undefined>(undefined);
  const [searchText, setSearchText] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const debouncedSearch = useDebouncedValue(searchText, 300);
  const prevDebouncedRef = useRef(debouncedSearch.trim());
  const [loadingAudits, setLoadingAudits] = useState(true);

  useEffect(() => {
    const trimmed = debouncedSearch.trim();
    if (trimmed === prevDebouncedRef.current) {
      return;
    }
    prevDebouncedRef.current = trimmed;
    setAppliedQuery((cur) => {
      if (cur === trimmed) return cur;
      setPage(1);
      return trimmed;
    });
  }, [debouncedSearch]);

  const loadStatus = useCallback(async () => {
    setLoadingStatus(true);
    try {
      const data = await fetchSandboxStatus();
      setStatus(data);
      setWarmupImage((prev) => prev || data.default_image || data.allowed_images[0] || "");
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载沙箱治理状态失败");
    } finally {
      setLoadingStatus(false);
    }
  }, [message]);

  const loadAudits = useCallback(async () => {
    setLoadingAudits(true);
    try {
      const res = await fetchSandboxAudits({
        state: stateFilter,
        source_type: sourceFilter,
        q: appliedQuery || undefined,
        page,
        page_size: pageSize,
      });
      if (res.items.length === 0 && res.total > 0 && page > 1) {
        setPage(Math.max(1, Math.ceil(res.total / pageSize)));
        return;
      }
      setAudits(res.items);
      setAuditsTotal(res.total);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载沙箱审计日志失败");
    } finally {
      setLoadingAudits(false);
    }
  }, [appliedQuery, message, page, pageSize, sourceFilter, stateFilter]);

  useEffect(() => {
    let active = true;
    void ensureAuthenticatedSession()
      .then((user) => {
        if (active && user) {
          setIsAdmin(Boolean(user.is_admin));
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  useEffect(() => {
    void loadAudits();
  }, [loadAudits]);

  const handleWarmup = async (targetImage?: string) => {
    const imgToWarm = targetImage || warmupImage || undefined;
    if (targetImage) {
      setWarmupImage(targetImage);
    }
    setWarmingUp(true);
    try {
      const res = await warmupSandboxImage(imgToWarm);
      if (res.ok) {
        message.success(`镜像 ${res.image} 预热成功（${res.duration_ms} ms · ${res.stdout || "ready"}）`);
      } else {
        message.warning(res.error_message || `镜像 ${res.image} 预热未通过`);
      }
      void loadStatus();
      void loadAudits();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "预热镜像失败");
    } finally {
      setWarmingUp(false);
    }
  };

  const handleCopyCommand = async (cmd: string) => {
    try {
      await navigator.clipboard.writeText(cmd);
      message.success("构建命令已复制到剪贴板");
    } catch {
      message.info(cmd);
    }
  };

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">沙箱治理（Sandbox Governance）</h1>
            <p className="yp-page-subtitle">管理脚本并发槽位、容器镜像白名单、OpenSandbox 预热探测与执行拦截审计。</p>
          </div>
          <Button
            icon={<RefreshCw size={14} />}
            loading={loadingStatus || loadingAudits}
            onClick={() => {
              void loadStatus();
              void loadAudits();
            }}
          >
            刷新
          </Button>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
          <div className="yp-kpi-grid">
            <div className="yp-kpi-card">
              <div className="yp-kpi-label">
                <span>沙箱引擎 / 实时并发</span>
                <Tag color={status?.sandbox_mode === "opensandbox" ? "purple" : "blue"} style={{ marginInlineEnd: 0 }}>
                  {status?.sandbox_mode || "subprocess"}
                </Tag>
              </div>
              <div className="yp-kpi-value">
                {status ? `${status.active_concurrency} / ${status.max_concurrency}` : "-"}
              </div>
              <div className="yp-kpi-bar">
                <div
                  className="yp-kpi-bar-fill is-cyan"
                  style={{
                    width: `${
                      status && status.max_concurrency > 0
                        ? Math.min(100, Math.round((status.active_concurrency / status.max_concurrency) * 100))
                        : 0
                    }%`,
                  }}
                />
              </div>
              <div className="yp-kpi-sub">并发槽位实时占用</div>
            </div>

            <div className="yp-kpi-card">
              <div className="yp-kpi-label">
                <span>OpenSandbox 控制面</span>
                <span className={`yp-status-pill ${status?.opensandbox_health.reachable ? "is-success" : "is-default"}`}>
                  <span className="yp-status-dot" aria-hidden="true" />
                  <span>{status?.opensandbox_health.reachable ? "在线" : "未连接"}</span>
                </span>
              </div>
              <div className="yp-kpi-value">
                {status?.opensandbox_health.latency_ms != null ? `${status.opensandbox_health.latency_ms} ms` : "-"}
              </div>
              <div className="yp-kpi-sub yp-mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {status?.opensandbox_domain || "local"}
              </div>
            </div>

            <div className="yp-kpi-card">
              <div className="yp-kpi-label">
                <span>近 24h 执行 / 成功率</span>
                <span className="yp-status-pill is-success">
                  <span className="yp-status-dot" aria-hidden="true" />
                  <span>{status ? `${status.metrics_24h.success_rate}%` : "-"}</span>
                </span>
              </div>
              <div className="yp-kpi-value">{status ? `${status.metrics_24h.total} 次` : "-"}</div>
              <div className="yp-kpi-bar">
                <div
                  className="yp-kpi-bar-fill is-success"
                  style={{ width: `${status ? Math.min(100, Math.max(0, status.metrics_24h.success_rate)) : 0}%` }}
                />
              </div>
              <div className="yp-kpi-sub">容器/进程执行稳定性</div>
            </div>

            <div className="yp-kpi-card">
              <div className="yp-kpi-label">
                <span>近 24h 平均耗时 / 拦截</span>
                {status && status.metrics_24h.rejected > 0 ? (
                  <span className="yp-status-pill is-warning">
                    <span className="yp-status-dot" aria-hidden="true" />
                    <span>拦截 {status.metrics_24h.rejected}</span>
                  </span>
                ) : null}
              </div>
              <div className="yp-kpi-value">
                {status ? `${status.metrics_24h.avg_duration_ms} ms` : "-"}
              </div>
              <div className="yp-kpi-sub">
                <span>拦截 {status?.metrics_24h.rejected ?? 0} 次</span>
                <span>超时上限 {status?.max_timeout_seconds ?? 120}s</span>
              </div>
            </div>
          </div>

          <div
            className="yp-section-card"
            style={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 12,
            }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{ fontSize: 13, fontWeight: 500 }}>
                白名单容器镜像与配额策略（每分钟 {status?.rate_limit_per_minute ?? 30} 次 · 每日{" "}
                {status?.daily_quota_per_user ?? 500} 次 · 超时上限 {status?.max_timeout_seconds ?? 120}s）
              </div>
              <Space size={6} wrap>
                {(status?.allowed_images || []).map((img) => (
                  <Tag key={img} className="yp-mono" style={{ marginInlineEnd: 0 }}>
                    {img}
                  </Tag>
                ))}
              </Space>
            </div>
            <Space size={8} wrap>
              <Select
                style={{ width: 220 }}
                value={warmupImage || undefined}
                onChange={(v) => setWarmupImage(v)}
                placeholder="选择白名单镜像"
                options={(status?.allowed_images || []).map((img) => ({ value: img, label: img }))}
              />
              <Tooltip title={!isAdmin ? "仅平台管理员可执行全局容器镜像预热" : undefined}>
                <Button
                  type="primary"
                  icon={<Flame size={14} />}
                  loading={warmingUp}
                  disabled={!isAdmin}
                  onClick={() => void handleWarmup()}
                >
                  预热镜像
                </Button>
              </Tooltip>
            </Space>
          </div>

          {(status?.image_presets || []).length > 0 ? (
            <div className="yp-section-card">
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                  marginBottom: 12,
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <PackageCheck size={16} style={{ color: "var(--yp-color-brand)" }} />
                  <span style={{ fontWeight: 500, fontSize: 14 }}>预制业务沙箱镜像模板（方案 1）</span>
                </div>
                <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  预装数据分析 / Office / HTTP 常用库，脚本工具与定时任务可直接选用，无需运行时联网装包
                </span>
              </div>
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))",
                  gap: 12,
                }}
              >
                {(status?.image_presets || []).map((preset) => (
                  <div
                    key={preset.image}
                    style={{
                      padding: 14,
                      borderRadius: "var(--yp-radius-lg)",
                      border: `1px solid ${preset.recommended ? "var(--yp-color-brand)" : "var(--yp-color-border)"}`,
                      background: preset.recommended ? "var(--yp-color-brand-soft)" : "var(--yp-color-surface-subtle)",
                      display: "flex",
                      flexDirection: "column",
                      gap: 10,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <span style={{ fontWeight: 600, fontSize: 13.5, color: "var(--yp-color-text)" }}>
                          {preset.name}
                        </span>
                        {preset.recommended ? (
                          <Tag color="blue" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                            推荐
                          </Tag>
                        ) : null}
                      </div>
                      <Tag className="yp-mono" style={{ marginInlineEnd: 0 }}>
                        {preset.image}
                      </Tag>
                    </div>
                    <div style={{ fontSize: 12.5, color: "var(--yp-color-text-secondary)", lineHeight: 1.55 }}>
                      {preset.description}
                    </div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                      {preset.packages.map((pkg) => (
                        <Tag key={pkg} className="yp-mono" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                          {pkg}
                        </Tag>
                      ))}
                    </div>
                    <div
                      style={{
                        display: "flex",
                        flexWrap: "wrap",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 8,
                        marginTop: "auto",
                        paddingTop: 4,
                      }}
                    >
                      {preset.build_command ? (
                        <span
                          className="yp-mono"
                          style={{
                            fontSize: 11.5,
                            color: "var(--yp-color-text-muted)",
                            background: "var(--yp-color-surface)",
                            border: "1px solid var(--yp-color-border)",
                            borderRadius: "var(--yp-radius-md)",
                            padding: "3px 8px",
                          }}
                        >
                          {preset.build_command}
                        </span>
                      ) : (
                        <span style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>官方镜像，无需本地构建</span>
                      )}
                      <Space size={6}>
                        {preset.build_command ? (
                          <Button
                            size="small"
                            icon={<Copy size={13} />}
                            onClick={() => void handleCopyCommand(preset.build_command!)}
                          >
                            复制构建命令
                          </Button>
                        ) : null}
                        <Tooltip title={!isAdmin ? "仅平台管理员可执行全局容器镜像预热" : undefined}>
                          <Button
                            size="small"
                            type={preset.recommended ? "primary" : "default"}
                            icon={<Flame size={13} />}
                            loading={warmingUp && warmupImage === preset.image}
                            disabled={!isAdmin}
                            onClick={() => void handleWarmup(preset.image)}
                          >
                            预热此镜像
                          </Button>
                        </Tooltip>
                      </Space>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          ) : null}

          <div className="yp-section-card">
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                marginBottom: 12,
              }}
            >
              <div style={{ fontWeight: 500, fontSize: 14 }}>执行与拦截审计日志</div>
              <Space size={8} wrap>
                <Select
                  allowClear
                  style={{ width: 140 }}
                  placeholder="按状态筛选"
                  value={stateFilter}
                  onChange={(v) => {
                    setStateFilter(v);
                    setPage(1);
                  }}
                  options={[
                    { value: "ok", label: "成功 (ok)" },
                    { value: "failed", label: "失败 (failed)" },
                    { value: "timed_out", label: "超时 (timed_out)" },
                    { value: "rejected", label: "已拦截 (rejected)" },
                  ]}
                />
                <Select
                  allowClear
                  style={{ width: 150 }}
                  placeholder="按来源筛选"
                  value={sourceFilter}
                  onChange={(v) => {
                    setSourceFilter(v);
                    setPage(1);
                  }}
                  options={[
                    { value: "code_interpreter", label: "代码解释器" },
                    { value: "custom_tool", label: "自定义工具" },
                    { value: "skill_script", label: "技能包脚本" },
                    { value: "skill_script_test", label: "技能试运行" },
                    { value: "tool_test", label: "在线试运行" },
                    { value: "warmup", label: "镜像预热" },
                  ]}
                />
                <Input.Search
                  allowClear
                  placeholder="搜索工具 / 镜像 / 拦截原因"
                  style={{ width: 230 }}
                  value={searchText}
                  onChange={(e) => {
                    const v = e.target.value;
                    setSearchText(v);
                    if (!v.trim() && appliedQuery) {
                      setAppliedQuery("");
                      setPage(1);
                    }
                  }}
                  onSearch={(v) => {
                    setAppliedQuery(v.trim());
                    setPage(1);
                  }}
                />
              </Space>
            </div>

            <Table<SandboxAuditItem>
              rowKey="audit_uid"
              loading={loadingAudits}
              dataSource={audits}
              pagination={{
                current: page,
                pageSize,
                total: auditsTotal,
                showSizeChanger: true,
                pageSizeOptions: [10, 20, 50, 100],
                showTotal: (t) => `共 ${t} 条`,
                onChange: (nextPage, nextSize) => {
                  setPage(nextSize !== pageSize ? 1 : nextPage);
                  setPageSize(nextSize);
                },
              }}
              columns={[
                {
                  title: "时间",
                  dataIndex: "create_time",
                  width: 170,
                  render: (v: string | null) => <span className="yp-mono" style={{ fontSize: 12 }}>{v || "-"}</span>,
                },
                {
                  title: "来源 / 目标",
                  key: "target",
                  render: (_v, r) => {
                    const sourceMeta: Record<string, { label: string; color?: string }> = {
                      code_interpreter: { label: "代码解释器", color: "geekblue" },
                      custom_tool: { label: "自定义工具", color: "blue" },
                      skill_script: { label: "技能包脚本", color: "purple" },
                      skill_script_test: { label: "技能试运行", color: "purple" },
                      tool_test: { label: "在线试运行", color: "cyan" },
                      warmup: { label: "镜像预热", color: "default" },
                    };
                    const meta = sourceMeta[r.source_type] || { label: r.source_type };
                    return (
                      <div>
                        <Space size={6}>
                          <Tag color={meta.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                            {meta.label}
                          </Tag>
                          <span className="yp-mono" style={{ fontSize: 12, fontWeight: 500 }}>
                            {r.target_name || "-"}
                          </span>
                        </Space>
                        {r.script_path ? (
                          <div className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                            {r.script_path}
                          </div>
                        ) : null}
                      </div>
                    );
                  },
                },
                {
                  title: "沙箱 / 镜像",
                  key: "sandbox",
                  width: 210,
                  render: (_v, r) => (
                    <Space size={6} wrap>
                      <Tag style={{ marginInlineEnd: 0 }}>{r.sandbox_mode}</Tag>
                      {r.sandbox_image ? (
                        <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                          {r.sandbox_image}
                        </span>
                      ) : null}
                    </Space>
                  ),
                },
                {
                  title: "状态",
                  dataIndex: "state",
                  width: 112,
                  render: (v: string) => {
                    const tone =
                      v === "ok" ? "success" : v === "rejected" ? "warning" : v === "timed_out" || v === "failed" ? "error" : "default";
                    return (
                      <span className={`yp-status-pill is-${tone}`}>
                        <span className="yp-status-dot" aria-hidden="true" />
                        <span>{v}</span>
                      </span>
                    );
                  },
                },
                {
                  title: "耗时",
                  dataIndex: "duration_ms",
                  width: 112,
                  render: (v: number) => (
                    <span className="yp-mono" style={{ whiteSpace: "nowrap" }}>
                      {v} ms
                    </span>
                  ),
                },
                {
                  title: "摘要 / 拦截原因",
                  key: "detail",
                  render: (_v, r) => (
                    <span
                      style={{
                        fontSize: 12,
                        color: r.error_message ? "var(--yp-color-error-text)" : "var(--yp-color-text-muted)",
                      }}
                    >
                      {r.reject_reason ? `[${r.reject_reason}] ` : ""}
                      {r.error_message || (r.exit_code != null ? `exit_code=${r.exit_code}` : "-")}
                    </span>
                  ),
                },
              ]}
            />
          </div>
        </div>
      </div>
    </div>
  );
}
