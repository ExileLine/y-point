import { App as AntdApp, Button, Drawer, Empty, Input, Segmented, Select, Space, Spin, Table, Tabs, Tag, Tooltip } from "antd";
import { BarChart3, ExternalLink, Eye, FileText, ListTree, RefreshCw, Wrench } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import {
  ApiError,
  fetchRunsAnalytics,
  request,
  type ArtifactMeta,
  type PaginatedResult,
  type RunsAnalyticsResult,
  type RunSummaryItem,
  type RunTreeDetail,
} from "../api";
const ArtifactPreviewDrawer = lazy(() => import("../components/ArtifactPreviewDrawer"));
import { StatusBadge } from "../components/StatusBadge";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

const ROUTING_SOURCE_META: Record<string, { label: string; color?: string }> = {
  pinned_user: { label: "手动勾选 / @点名", color: "blue" },
  agent_bound: { label: "Agent 绑定", color: "purple" },
  auto_matched: { label: "自动匹配", color: "green" },
  candidate: { label: "语义候选", color: "default" },
};

function formatCompactTokens(tokens: number): string {
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(2)}M`;
  if (tokens >= 10_000) return `${(tokens / 1_000).toFixed(1)}k`;
  return tokens.toLocaleString();
}

export default function RunsPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { message } = AntdApp.useApp();
  const [activeTab, setActiveTab] = useState<string>("trace");

  const [runs, setRuns] = useState<RunSummaryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [stateFilter, setStateFilter] = useState<string | undefined>(undefined);
  const [searchText, setSearchText] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const debouncedSearch = useDebouncedValue(searchText, 300);
  const prevDebouncedRef = useRef(debouncedSearch.trim());

  const [analyticsDays, setAnalyticsDays] = useState<number>(7);
  const [analytics, setAnalytics] = useState<RunsAnalyticsResult | null>(null);
  const [loadingAnalytics, setLoadingAnalytics] = useState(false);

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

  const [loading, setLoading] = useState(true);
  const [tree, setTree] = useState<RunTreeDetail | null>(null);
  const [previewArt, setPreviewArt] = useState<ArtifactMeta | null>(null);

  const loadRuns = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      params.set("page", String(page));
      params.set("page_size", String(pageSize));
      if (stateFilter) {
        params.set("state", stateFilter);
      }
      if (appliedQuery) {
        params.set("q", appliedQuery);
      }
      const res = await request<PaginatedResult<RunSummaryItem>>(`/api/v1/runs?${params.toString()}`);
      if (res.items.length === 0 && res.total > 0 && page > 1) {
        setPage(Math.max(1, Math.ceil(res.total / pageSize)));
        return;
      }
      setRuns(res.items);
      setTotal(res.total);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载运行记录失败");
    } finally {
      setLoading(false);
    }
  }, [appliedQuery, message, page, pageSize, stateFilter]);

  const loadAnalytics = useCallback(async () => {
    setLoadingAnalytics(true);
    try {
      const data = await fetchRunsAnalytics(analyticsDays);
      setAnalytics(data);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载运行分析数据失败");
    } finally {
      setLoadingAnalytics(false);
    }
  }, [analyticsDays, message]);

  useEffect(() => {
    void loadRuns();
  }, [loadRuns]);

  useEffect(() => {
    if (activeTab === "analytics") {
      void loadAnalytics();
    }
  }, [activeTab, loadAnalytics]);

  const openTree = useCallback(
    async (runUid: string) => {
      try {
        const data = await request<RunTreeDetail>(`/api/v1/runs/${runUid}/tree`);
        setTree(data);
      } catch (err) {
        message.error(err instanceof ApiError ? err.message : "加载运行树失败");
      }
    },
    [message],
  );

  const deepLinkRunUid = searchParams.get("run");
  useEffect(() => {
    if (!deepLinkRunUid) {
      return;
    }
    setActiveTab("trace");
    void openTree(deepLinkRunUid);
    const nextParams = new URLSearchParams(searchParams);
    nextParams.delete("run");
    setSearchParams(nextParams, { replace: true });
  }, [deepLinkRunUid, openTree, searchParams, setSearchParams]);

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">运行记录（Execution Trace）</h1>
            <p className="yp-page-subtitle">查看主/子 Agent 运行树、产物归档，以及 Token 成本、延迟与用户反馈评测。</p>
          </div>
          {activeTab === "trace" ? (
            <Space size={8} wrap>
              <Input.Search
                allowClear
                placeholder="搜索 Run ID / Agent / 摘要"
                style={{ width: 240 }}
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
              <Select
                allowClear
                style={{ width: 150 }}
                placeholder="按状态筛选"
                value={stateFilter}
                onChange={(val) => {
                  setStateFilter(val);
                  setPage(1);
                }}
                options={[
                  { value: "running", label: "运行中" },
                  { value: "waiting_resume", label: "等待确认" },
                  { value: "completed", label: "已完成" },
                  { value: "failed", label: "失败" },
                  { value: "cancelled", label: "已取消" },
                ]}
              />
            </Space>
          ) : (
            <Space size={8} wrap>
              <Segmented
                value={analyticsDays}
                onChange={(val) => setAnalyticsDays(Number(val))}
                options={[
                  { label: "近 1 天", value: 1 },
                  { label: "近 7 天", value: 7 },
                  { label: "近 30 天", value: 30 },
                ]}
              />
              <Button icon={<RefreshCw size={14} />} loading={loadingAnalytics} onClick={() => void loadAnalytics()}>
                刷新
              </Button>
            </Space>
          )}
        </div>

        <div>
          <Tabs
            activeKey={activeTab}
            onChange={(key) => setActiveTab(key)}
            items={[
              {
                key: "trace",
                label: (
                  <Space size={6}>
                    <ListTree size={14} />
                    <span>运行轨迹</span>
                  </Space>
                ),
                children: (
                  <div className="yp-section-card">
                  <Table<RunSummaryItem>
                    rowKey="run_uid"
                    loading={loading}
                    dataSource={runs}
                    pagination={{
                      current: page,
                      pageSize,
                      total,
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
                        title: "Run ID",
                        dataIndex: "run_uid",
                        render: (v: string) => <span className="yp-mono">{v}</span>,
                      },
                      { title: "主 Agent", dataIndex: "agent_name" },
                      { title: "触发方式", dataIndex: "trigger_type", render: (v: string) => <Tag>{v}</Tag> },
                      { title: "状态", dataIndex: "state", render: (v: string) => <StatusBadge value={v} /> },
                      {
                        title: "创建时间",
                        dataIndex: "create_time",
                        render: (v: string | null) => <span className="yp-mono">{v || "-"}</span>,
                      },
                      {
                        title: "操作",
                        key: "actions",
                        width: 176,
                        render: (_v, row) => (
                          <div className="yp-table-actions">
                            <Button
                              type="text"
                              size="small"
                              className="yp-action-primary"
                              icon={<Eye size={13} />}
                              onClick={() => openTree(row.run_uid)}
                            >
                              查看树
                            </Button>
                            <Button
                              type="text"
                              size="small"
                              className="yp-action-secondary"
                              icon={<ExternalLink size={13} />}
                              onClick={() => navigate(`/chat?session=${row.session_uid}`)}
                            >
                              回到会话
                            </Button>
                          </div>
                        ),
                      },
                    ]}
                  />
                  </div>
                ),
              },
              {
                key: "analytics",
                label: (
                  <Space size={6}>
                    <BarChart3 size={14} />
                    <span>分析与评测</span>
                  </Space>
                ),
                children: (
                  <Spin spinning={loadingAnalytics}>
                    {analytics ? (
                      <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
                        <div className="yp-kpi-grid">
                          <div className="yp-kpi-card">
                            <div className="yp-kpi-label">
                              <span>运行次数 / 成功率</span>
                              <span className="yp-status-pill is-success">
                                <span className="yp-status-dot" aria-hidden="true" />
                                <span>{analytics.overview.success_rate}%</span>
                              </span>
                            </div>
                            <div className="yp-kpi-value">{analytics.overview.total_runs} 次</div>
                            <div className="yp-kpi-bar">
                              <div
                                className="yp-kpi-bar-fill is-success"
                                style={{ width: `${Math.min(100, Math.max(0, analytics.overview.success_rate))}%` }}
                              />
                            </div>
                            <div className="yp-kpi-sub">
                              <span>完成 {analytics.overview.completed_runs}</span>
                              <span>失败 {analytics.overview.failed_runs}</span>
                            </div>
                          </div>

                          <div className="yp-kpi-card">
                            <div className="yp-kpi-label">
                              <span>Token 总消耗</span>
                              <span className="yp-mono" style={{ fontSize: 11 }}>
                                {analytics.overview.total_tokens > 0
                                  ? `入 ${Math.round((analytics.overview.input_tokens / analytics.overview.total_tokens) * 100)}%`
                                  : "0%"}
                              </span>
                            </div>
                            <div className="yp-kpi-value">{formatCompactTokens(analytics.overview.total_tokens)}</div>
                            <div className="yp-kpi-bar">
                              <div
                                className="yp-kpi-bar-fill"
                                style={{
                                  width: `${
                                    analytics.overview.total_tokens > 0
                                      ? Math.min(100, Math.round((analytics.overview.input_tokens / analytics.overview.total_tokens) * 100))
                                      : 0
                                  }%`,
                                }}
                              />
                            </div>
                            <div className="yp-kpi-sub yp-mono">
                              <span>入 {formatCompactTokens(analytics.overview.input_tokens)}</span>
                              <span>出 {formatCompactTokens(analytics.overview.output_tokens)}</span>
                            </div>
                          </div>

                          <div className="yp-kpi-card">
                            <div className="yp-kpi-label">
                              <span>平均 / P95 耗时</span>
                              <span className="yp-mono" style={{ fontSize: 11 }}>
                                TTFT {analytics.overview.avg_ttft_ms} ms
                              </span>
                            </div>
                            <div className="yp-kpi-value" style={{ fontSize: 20 }}>
                              <span>{analytics.overview.avg_duration_ms}</span>
                              <span style={{ fontSize: 13, fontWeight: 400, color: "var(--yp-color-text-muted)" }}>
                                / {analytics.overview.p95_duration_ms} ms
                              </span>
                            </div>
                            <div className="yp-kpi-bar">
                              <div
                                className="yp-kpi-bar-fill is-cyan"
                                style={{ width: `${Math.min(100, Math.max(0, analytics.overview.tool_success_rate))}%` }}
                              />
                            </div>
                            <div className="yp-kpi-sub yp-mono">
                              <span>工具成功率</span>
                              <span>{analytics.overview.tool_success_rate}%</span>
                            </div>
                          </div>

                          <div className="yp-kpi-card">
                            <div className="yp-kpi-label">
                              <span>用户反馈好评率</span>
                            </div>
                            <div className="yp-kpi-value">
                              {analytics.overview.likes + analytics.overview.dislikes > 0
                                ? `${analytics.overview.positive_rate}%`
                                : "暂无反馈"}
                            </div>
                            <div className="yp-kpi-bar">
                              <div
                                className="yp-kpi-bar-fill is-success"
                                style={{
                                  width: `${
                                    analytics.overview.likes + analytics.overview.dislikes > 0
                                      ? Math.min(100, Math.max(0, analytics.overview.positive_rate))
                                      : 0
                                  }%`,
                                }}
                              />
                            </div>
                            <div className="yp-kpi-sub">
                              <span>赞 {analytics.overview.likes}</span>
                              <span>踩 {analytics.overview.dislikes}</span>
                            </div>
                          </div>
                        </div>

                        <div
                          className="yp-section-card"
                          style={{ padding: "12px 18px", display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}
                        >
                          <Space size={10} wrap>
                            <span style={{ fontSize: 13, fontWeight: 500 }}>外部 OTLP / Langfuse 导出</span>
                            <span className={`yp-status-pill ${analytics.telemetry.active ? "is-success" : "is-default"}`}>
                              <span className="yp-status-dot" aria-hidden="true" />
                              <span>{analytics.telemetry.active ? `${analytics.telemetry.backend.toUpperCase()} 已启用` : "未启用（内置模式）"}</span>
                            </span>
                          </Space>
                          <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>{analytics.telemetry.note}</span>
                        </div>

                        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(360px, 1fr))", gap: 16 }}>
                          <div style={{ minWidth: 0 }}>
                            <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 8 }}>
                              按模型用量与延迟（{analytics.by_model.length}）
                            </div>
                            <Table
                              className="yp-analytics-table"
                              rowKey="model_code"
                              size="small"
                              pagination={{ pageSize: 10, size: "small", hideOnSinglePage: true, showSizeChanger: false }}
                              dataSource={analytics.by_model}
                              columns={[
                                {
                                  title: "模型",
                                  dataIndex: "display_name",
                                  ellipsis: true,
                                  render: (_v, r) => (
                                    <Tooltip title={r.model_code}>
                                      <span style={{ fontWeight: 500 }}>{r.display_name}</span>
                                    </Tooltip>
                                  ),
                                },
                                { title: "次数", dataIndex: "runs", width: 64 },
                                {
                                  title: "Token",
                                  dataIndex: "total_tokens",
                                  width: 90,
                                  render: (v: number) => <span className="yp-mono">{formatCompactTokens(v)}</span>,
                                },
                                {
                                  title: "TTFT / 耗时",
                                  key: "lat",
                                  width: 125,
                                  render: (_v, r) => (
                                    <span className="yp-mono" style={{ fontSize: 11, whiteSpace: "nowrap" }}>
                                      {r.avg_ttft_ms} / {r.avg_duration_ms} ms
                                    </span>
                                  ),
                                },
                              ]}
                            />
                          </div>

                          <div style={{ minWidth: 0 }}>
                            <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 8 }}>
                              按 Agent 运行分布（{analytics.by_agent.length}）
                            </div>
                            <Table
                              className="yp-analytics-table"
                              rowKey="agent_name"
                              size="small"
                              pagination={{ pageSize: 10, size: "small", hideOnSinglePage: true, showSizeChanger: false }}
                              dataSource={analytics.by_agent}
                              columns={[
                                { title: "Agent", dataIndex: "agent_name", ellipsis: true },
                                { title: "次数", dataIndex: "runs", width: 64 },
                                {
                                  title: "成功率",
                                  dataIndex: "success_rate",
                                  width: 80,
                                  render: (v: number) => <span className="yp-mono">{v}%</span>,
                                },
                                {
                                  title: "Token",
                                  dataIndex: "total_tokens",
                                  width: 90,
                                  render: (v: number) => <span className="yp-mono">{formatCompactTokens(v)}</span>,
                                },
                                {
                                  title: "均耗时",
                                  dataIndex: "avg_duration_ms",
                                  width: 100,
                                  render: (v: number) => <span className="yp-mono" style={{ whiteSpace: "nowrap" }}>{v} ms</span>,
                                },
                              ]}
                            />
                          </div>
                        </div>

                        <div>
                          <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 8 }}>
                            Top 工具调用健康度（共 {analytics.overview.tool_calls_total} 次）
                          </div>
                          <Table
                            className="yp-analytics-table"
                            rowKey={(r) => `${r.tool_source}_${r.tool_name}`}
                            size="small"
                            pagination={{ pageSize: 10, size: "small", hideOnSinglePage: true, showSizeChanger: false }}
                            dataSource={analytics.by_tool}
                            columns={[
                              {
                                title: "工具名称",
                                dataIndex: "tool_name",
                                ellipsis: true,
                                render: (v: string) => <span className="yp-mono">{v}</span>,
                              },
                              { title: "来源", dataIndex: "tool_source", width: 130, render: (v: string) => <Tag>{v}</Tag> },
                              { title: "调用次数", dataIndex: "calls", width: 90 },
                              {
                                title: "成功率",
                                dataIndex: "success_rate",
                                width: 90,
                                render: (v: number) => (
                                  <Tag color={v >= 95 ? "green" : v >= 80 ? "orange" : "red"}>{v}%</Tag>
                                ),
                              },
                              {
                                title: "平均耗时",
                                dataIndex: "avg_duration_ms",
                                width: 110,
                                render: (v: number) => <span className="yp-mono" style={{ whiteSpace: "nowrap" }}>{v} ms</span>,
                              },
                            ]}
                          />
                        </div>

                        <div>
                          <div style={{ fontWeight: 500, fontSize: 13, marginBottom: 8 }}>
                            差评复盘（最近 {analytics.recent_dislikes.length} 条点踩反馈）
                          </div>
                          {analytics.recent_dislikes.length === 0 ? (
                            <Empty description="当前时间窗口内暂无点踩反馈" image={Empty.PRESENTED_IMAGE_SIMPLE} />
                          ) : (
                            <Table
                              rowKey="message_uid"
                              size="small"
                              pagination={{ pageSize: 6, size: "small", hideOnSinglePage: true, showSizeChanger: false }}
                              dataSource={analytics.recent_dislikes}
                              columns={[
                                {
                                  title: "时间",
                                  dataIndex: "create_time",
                                  width: 165,
                                  render: (v: string | null) => <span className="yp-mono" style={{ fontSize: 12 }}>{v || "-"}</span>,
                                },
                                {
                                  title: "标签与原因",
                                  key: "reason",
                                  width: 240,
                                  render: (_v, r) => (
                                    <div>
                                      <Space size={4} wrap>
                                        {r.tags.map((t) => (
                                          <Tag key={t} color="orange" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                                            {t}
                                          </Tag>
                                        ))}
                                      </Space>
                                      {r.reason ? <div style={{ fontSize: 12, marginTop: 4 }}>{r.reason}</div> : null}
                                    </div>
                                  ),
                                },
                                {
                                  title: "回复摘录",
                                  dataIndex: "content_preview",
                                  render: (v: string) => (
                                    <span style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>{v || "-"}</span>
                                  ),
                                },
                                {
                                  title: "操作",
                                  key: "act",
                                  width: 112,
                                  render: (_v, r) => (
                                    <div className="yp-table-actions">
                                      <Button
                                        type="text"
                                        size="small"
                                        className="yp-action-primary"
                                        icon={<ExternalLink size={13} />}
                                        onClick={() => navigate(`/chat?session=${r.session_uid}`)}
                                      >
                                        回到会话
                                      </Button>
                                    </div>
                                  ),
                                },
                              ]}
                            />
                          )}
                        </div>
                      </div>
                    ) : null}
                  </Spin>
                ),
              },
            ]}
          />
        </div>

        <Drawer
          title={tree ? `运行树 · ${tree.root_run_uid}` : "运行树"}
          open={Boolean(tree)}
          onClose={() => setTree(null)}
          width={640}
        >
          {tree ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
              <div>
                <div style={{ fontWeight: 600, marginBottom: 8 }}>主 / 子 Agent 节点（{tree.runs.length}）</div>
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {tree.runs.map((r) => (
                    <div key={r.run_uid} className="yp-process-box" style={{ marginLeft: Math.min(r.depth, 3) * 18 }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <Space size={6} wrap>
                          <span style={{ fontWeight: 500 }}>
                            {r.run_kind === "subagent" ? "↳ " : ""}
                            {r.agent_name}
                          </span>
                          <Tag color={r.depth === 0 ? "blue" : "cyan"} style={{ marginInlineEnd: 0 }}>
                            {r.depth === 0 ? "主 Agent · 深度 0" : `子 Agent · 深度 ${r.depth}`}
                          </Tag>
                          {r.fallback_used ? (
                            <Tooltip
                              title={`主模型「${r.fallback_from_display_name || "原模型"}」异常（${r.fallback_reason || "服务不可用"}），已自动切换至「${r.model_display_name || r.model_code || "备用模型"}」`}
                            >
                              <Tag color="warning" style={{ marginInlineEnd: 0 }}>
                                已降级 → {r.model_display_name || r.model_code || "备用模型"}
                              </Tag>
                            </Tooltip>
                          ) : null}
                        </Space>
                        <StatusBadge value={r.state} />
                      </div>
                      <div className="yp-mono" style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)", marginTop: 4 }}>
                        {r.run_uid} · 步数 {r.step_count} · 思考 {r.thinking_mode}
                      </div>
                      {r.error_message ? (
                        <div style={{ marginTop: 6, color: "var(--yp-color-error-text)", fontSize: 12 }}>
                          错误：{r.error_message}
                        </div>
                      ) : null}
                    </div>
                  ))}
                </div>
              </div>

              {(() => {
                const routingRows: Array<{
                  key: string;
                  category: string;
                  categoryColor: string;
                  name: string;
                  code: string;
                  matchSource: string;
                  reasons?: string[];
                  extraTag?: string;
                }> = [];
                for (const item of tree.subagent_routing?.items || []) {
                  if (!item.pinned && !item.recommended) continue;
                  routingRows.push({
                    key: `subagent-${item.agent_uid}`,
                    category: "子 Agent",
                    categoryColor: "blue",
                    name: item.name,
                    code: `@${item.code}`,
                    matchSource: item.pinned ? "pinned_user" : item.match_source,
                    reasons: item.match_reasons,
                  });
                }
                for (const item of tree.mcp_routing?.items || []) {
                  routingRows.push({
                    key: `mcp-${item.mcp_uid}`,
                    category: "MCP",
                    categoryColor: "geekblue",
                    name: item.name,
                    code: item.code,
                    matchSource: item.match_source,
                    reasons: item.match_reasons,
                  });
                }
                for (const item of tree.kb_routing?.items || []) {
                  routingRows.push({
                    key: `kb-${item.kb_uid}`,
                    category: "知识库",
                    categoryColor: "purple",
                    name: item.name,
                    code: item.code,
                    matchSource: item.match_source,
                    reasons: item.match_reasons,
                  });
                }
                for (const item of tree.skill_routing?.items || []) {
                  routingRows.push({
                    key: `skill-${item.skill_uid}`,
                    category: "技能",
                    categoryColor: "cyan",
                    name: item.name,
                    code: item.code,
                    matchSource: item.match_source,
                    reasons: item.match_reasons,
                    extraTag: item.load_mode === "always_inject" ? "常驻" : "按需",
                  });
                }
                for (const item of tree.tool_routing?.selected || []) {
                  routingRows.push({
                    key: `tool-${item.tool_uid}`,
                    category: "工具",
                    categoryColor: "orange",
                    name: item.name,
                    code: item.code,
                    matchSource: item.match_source,
                    reasons: item.match_reasons,
                    extraTag: item.requires_approval ? "需审批" : undefined,
                  });
                }
                if (routingRows.length === 0) return null;
                const skippedTotal =
                  (tree.mcp_routing?.skipped_count || 0) +
                  (tree.kb_routing?.skipped_count || 0) +
                  (tree.skill_routing?.skipped_count || 0) +
                  (tree.tool_routing?.skipped?.length || 0);
                return (
                  <div>
                    <div style={{ fontWeight: 600, marginBottom: 8 }}>
                      路由策略决策（Layer 1 · 命中 {routingRows.length} · 跳过 {skippedTotal}）
                    </div>
                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                      {routingRows.map((row) => {
                        const srcMeta = ROUTING_SOURCE_META[row.matchSource] || { label: row.matchSource };
                        return (
                          <div key={row.key} className="yp-inspector-run-row">
                            <div style={{ minWidth: 0 }}>
                              <Space size={6} wrap>
                                <Tag color={row.categoryColor} style={{ marginInlineEnd: 0 }}>
                                  {row.category}
                                </Tag>
                                <span style={{ fontWeight: 500 }}>{row.name}</span>
                                <Tag color={srcMeta.color} style={{ marginInlineEnd: 0 }}>
                                  {srcMeta.label}
                                </Tag>
                                {row.extraTag ? (
                                  <Tag style={{ marginInlineEnd: 0 }}>{row.extraTag}</Tag>
                                ) : null}
                              </Space>
                              {row.reasons?.length ? (
                                <div style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)", marginTop: 2 }}>
                                  {row.reasons.join(" · ")}
                                </div>
                              ) : null}
                            </div>
                            <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)", flexShrink: 0 }}>
                              {row.code}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );
              })()}

              <div>
                <div style={{ fontWeight: 600, marginBottom: 8 }}>任务拆解清单（{tree.plan_tasks.length}）</div>
                {tree.plan_tasks.map((t) => {
                  const ownerAgent = tree.runs.find((r) => r.run_uid === t.run_uid)?.agent_name;
                  return (
                    <div key={t.task_uid} className="yp-plan-row" style={{ padding: "5px 0" }}>
                      <span>
                        <span className="yp-mono" style={{ fontSize: 11, marginRight: 6, color: "var(--yp-color-text-muted)" }}>
                          [{ownerAgent || t.run_uid.slice(-6)}]
                        </span>
                        {t.title}
                      </span>
                      <StatusBadge value={t.state} />
                    </div>
                  );
                })}
              </div>

              <div>
                <div style={{ fontWeight: 600, marginBottom: 8 }}>工具调用审计（{tree.tool_invocations.length}）</div>
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {tree.tool_invocations.map((inv) => (
                    <div key={inv.invocation_uid} className="yp-inspector-tool-row">
                      <div className="yp-inspector-tool-head">
                        <Space size={6}>
                          <Wrench size={12} />
                          <span className="yp-mono" style={{ fontWeight: 500 }}>
                            {inv.tool_name}
                          </span>
                          {inv.tool_source ? <Tag style={{ marginInlineEnd: 0 }}>{inv.tool_source}</Tag> : null}
                        </Space>
                        <Space size={6}>
                          <span className="yp-mono" style={{ fontSize: 11.5, color: "var(--yp-color-text-muted)" }}>
                            {inv.duration_ms ?? 0} ms
                          </span>
                          <StatusBadge value={inv.state} />
                        </Space>
                      </div>
                      {inv.result_preview ? (
                        <div className="yp-inspector-tool-preview">{inv.result_preview}</div>
                      ) : null}
                    </div>
                  ))}
                </div>
              </div>

              {tree.artifacts.length > 0 ? (
                <div>
                  <div style={{ fontWeight: 600, marginBottom: 8 }}>关联产物（{tree.artifacts.length}）</div>
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    {tree.artifacts.map((art) => (
                      <div
                        key={art.artifact_uid}
                        className="yp-plan-row"
                        style={{
                          padding: "8px 10px",
                          border: "1px solid var(--yp-color-border)",
                          borderRadius: "var(--yp-radius-md)",
                          background: "var(--yp-color-surface-muted)",
                        }}
                      >
                        <Space size={8} style={{ minWidth: 0 }}>
                          <FileText size={14} style={{ flexShrink: 0, color: "var(--yp-color-text-muted)" }} />
                          <span className="yp-mono" style={{ fontSize: 12, overflow: "hidden", textOverflow: "ellipsis" }}>
                            {art.name}
                          </span>
                          <Tag style={{ marginInlineEnd: 0, fontSize: 10 }}>{art.kind}</Tag>
                        </Space>
                        <Button type="link" size="small" icon={<Eye size={13} />} onClick={() => setPreviewArt(art)}>
                          预览
                        </Button>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>
          ) : null}
        </Drawer>

        {previewArt ? (
          <Suspense fallback={null}>
            <ArtifactPreviewDrawer artifact={previewArt} onClose={() => setPreviewArt(null)} />
          </Suspense>
        ) : null}
      </div>
    </div>
  );
}
