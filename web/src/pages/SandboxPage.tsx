import { App as AntdApp, Button, Input, Select, Space, Table, Tag } from "antd";
import { Flame, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  fetchSandboxAudits,
  fetchSandboxStatus,
  warmupSandboxImage,
  type SandboxAuditItem,
  type SandboxGovernanceStatus,
} from "../api";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

export default function SandboxPage() {
  const { message } = AntdApp.useApp();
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
  const [loadingAudits, setLoadingAudits] = useState(true);

  useEffect(() => {
    const trimmed = debouncedSearch.trim();
    if (trimmed !== appliedQuery) {
      setAppliedQuery(trimmed);
      setPage(1);
    }
  }, [appliedQuery, debouncedSearch]);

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
      setAudits(res.items);
      setAuditsTotal(res.total);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载沙箱审计日志失败");
    } finally {
      setLoadingAudits(false);
    }
  }, [appliedQuery, message, page, pageSize, sourceFilter, stateFilter]);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  useEffect(() => {
    void loadAudits();
  }, [loadAudits]);

  const handleWarmup = async () => {
    setWarmingUp(true);
    try {
      const res = await warmupSandboxImage(warmupImage || undefined);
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

        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))",
              gap: 12,
            }}
          >
            <div className="yp-panel" style={{ padding: 14 }}>
              <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>沙箱引擎 / 实时并发</div>
              <div style={{ marginTop: 8, display: "flex", alignItems: "center", gap: 8 }}>
                <Tag color={status?.sandbox_mode === "opensandbox" ? "purple" : "blue"} style={{ marginInlineEnd: 0 }}>
                  {status?.sandbox_mode || "subprocess"}
                </Tag>
                <span className="yp-mono" style={{ fontSize: 15, fontWeight: 600 }}>
                  {status ? `${status.active_concurrency} / ${status.max_concurrency}` : "-"}
                </span>
              </div>
            </div>

            <div className="yp-panel" style={{ padding: 14 }}>
              <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>OpenSandbox 控制面</div>
              <div style={{ marginTop: 8, display: "flex", alignItems: "center", gap: 8 }}>
                <Tag color={status?.opensandbox_health.reachable ? "green" : "default"} style={{ marginInlineEnd: 0 }}>
                  {status?.opensandbox_health.reachable ? "在线" : "未连接"}
                </Tag>
                <span className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                  {status?.opensandbox_health.latency_ms != null
                    ? `${status.opensandbox_health.latency_ms} ms`
                    : status?.opensandbox_domain || "-"}
                </span>
              </div>
            </div>

            <div className="yp-panel" style={{ padding: 14 }}>
              <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>近 24h 执行 / 成功率</div>
              <div className="yp-mono" style={{ marginTop: 8, fontSize: 15, fontWeight: 600 }}>
                {status ? `${status.metrics_24h.total} 次 · ${status.metrics_24h.success_rate}%` : "-"}
              </div>
            </div>

            <div className="yp-panel" style={{ padding: 14 }}>
              <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>近 24h 平均耗时 / 拦截</div>
              <div className="yp-mono" style={{ marginTop: 8, fontSize: 15, fontWeight: 600 }}>
                {status ? `${status.metrics_24h.avg_duration_ms} ms · 拦截 ${status.metrics_24h.rejected}` : "-"}
              </div>
            </div>
          </div>

          <div
            className="yp-panel"
            style={{
              padding: 16,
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
              <Button type="primary" icon={<Flame size={14} />} loading={warmingUp} onClick={() => void handleWarmup()}>
                预热镜像
              </Button>
            </Space>
          </div>

          <div className="yp-panel" style={{ padding: 16 }}>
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
                    { value: "custom_tool", label: "自定义工具" },
                    { value: "skill_script", label: "技能包脚本" },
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
                  render: (_v, r) => (
                    <div>
                      <Space size={6}>
                        <Tag style={{ marginInlineEnd: 0, fontSize: 11 }}>{r.source_type}</Tag>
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
                  ),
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
                  width: 110,
                  render: (v: string) => {
                    const color =
                      v === "ok" ? "green" : v === "rejected" ? "orange" : v === "timed_out" ? "volcano" : "red";
                    return <Tag color={color}>{v}</Tag>;
                  },
                },
                {
                  title: "耗时",
                  dataIndex: "duration_ms",
                  width: 90,
                  render: (v: number) => <span className="yp-mono">{v} ms</span>,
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
