import {
  Alert,
  App as AntdApp,
  Button,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Pagination,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Tooltip,
} from "antd";
import { BookOpen, Eye, FileUp, LayoutGrid, List, Pencil, Plus, RefreshCw, Search, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  getCachedUser,
  isEmbeddingModel,
  request,
  uploadKbDocument,
  type KbChunkItem,
  type KbDocumentItem,
  type KbRetrieveResult,
  type ModelConfigItem,
  type PaginatedResult,
} from "../api";
import { StatusBadge } from "../components/StatusBadge";
import { useDebouncedValue } from "../hooks/useDebouncedValue";

interface KbRow {
  kb_uid: string;
  code: string;
  name: string;
  description: string;
  state: string;
  allow_auto_match: boolean;
  embedding_model_uid: string | null;
  default_retrieval_mode: string;
  document_count: number;
  needs_reindex?: boolean;
  is_enabled: boolean;
  is_shared?: boolean;
  can_manage?: boolean;
}

const RETRIEVAL_MODE_LABELS: Record<string, string> = {
  hybrid: "混合召回",
  semantic: "向量语义",
  keyword: "关键词 BM25",
};

function formatRetrievalMode(mode: string): string {
  return RETRIEVAL_MODE_LABELS[mode] || mode;
}

export default function KnowledgeBasesPage() {
  const { message } = AntdApp.useApp();
  const isAdmin = Boolean(getCachedUser()?.is_admin);
  const [kbs, setKbs] = useState<KbRow[]>([]);
  const [kbTotal, setKbTotal] = useState(0);
  const [kbPage, setKbPage] = useState(1);
  const [kbPageSize, setKbPageSize] = useState(12);
  const [models, setModels] = useState<ModelConfigItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const debouncedSearch = useDebouncedValue(search, 300);
  const prevDebouncedRef = useRef(debouncedSearch.trim());

  useEffect(() => {
    const trimmed = debouncedSearch.trim();
    if (trimmed === prevDebouncedRef.current) {
      return;
    }
    prevDebouncedRef.current = trimmed;
    setAppliedQuery((cur) => {
      if (cur === trimmed) return cur;
      setKbPage(1);
      return trimmed;
    });
  }, [debouncedSearch]);
  const [viewMode, setViewMode] = useState<"card" | "table">("card");

  const [kbOpen, setKbOpen] = useState(false);
  const [editingKb, setEditingKb] = useState<KbRow | null>(null);
  const [savingKb, setSavingKb] = useState(false);
  const [kbForm] = Form.useForm();

  const [activeKb, setActiveKb] = useState<KbRow | null>(null);
  const [kbDocs, setKbDocs] = useState<KbDocumentItem[]>([]);
  const [kbDocsTotal, setKbDocsTotal] = useState(0);
  const [kbDocsPage, setKbDocsPage] = useState(1);
  const [kbDocsPageSize, setKbDocsPageSize] = useState(20);
  const [loadingKbDocs, setLoadingKbDocs] = useState(false);
  const [uploadingDoc, setUploadingDoc] = useState(false);
  const [enableOcrOnUpload, setEnableOcrOnUpload] = useState(false);
  const [reindexingKb, setReindexingKb] = useState(false);
  const [inspectDoc, setInspectDoc] = useState<KbDocumentItem | null>(null);
  const [docChunks, setDocChunks] = useState<KbChunkItem[]>([]);
  const [docChunksTotal, setDocChunksTotal] = useState(0);
  const [docChunksPage, setDocChunksPage] = useState(1);
  const [docChunksPageSize, setDocChunksPageSize] = useState(50);
  const [loadingChunks, setLoadingChunks] = useState(false);
  const [retrieveQuery, setRetrieveQuery] = useState("");
  const [retrieving, setRetrieving] = useState(false);
  const [retrieveResult, setRetrieveResult] = useState<KbRetrieveResult | null>(null);
  const kbFileInputRef = useRef<HTMLInputElement | null>(null);

  const embeddingModels = useMemo(() => models.filter((m) => m.is_enabled && isEmbeddingModel(m)), [models]);
  const modelMap = useMemo(() => {
    const map = new Map<string, ModelConfigItem>();
    for (const m of models) {
      map.set(m.model_uid, m);
    }
    return map;
  }, [models]);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      params.set("page", String(kbPage));
      params.set("page_size", String(kbPageSize));
      if (appliedQuery) {
        params.set("q", appliedQuery);
      }
      const [kPage, mPage] = await Promise.all([
        request<PaginatedResult<KbRow>>(`/api/v1/knowledge-bases?${params.toString()}`),
        request<PaginatedResult<ModelConfigItem>>("/api/v1/llm/models?page=1&page_size=100"),
      ]);
      if (kPage.items.length === 0 && kPage.total > 0 && kbPage > 1) {
        setKbPage(Math.max(1, Math.ceil(kPage.total / kbPageSize)));
        return;
      }
      setKbs(kPage.items);
      setKbTotal(kPage.total);
      setModels(mPage.items);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "加载知识库列表失败");
    } finally {
      setLoading(false);
    }
  }, [appliedQuery, kbPage, kbPageSize, message]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const filteredKbs = kbs;

  const openCreateKbModal = () => {
    setEditingKb(null);
    kbForm.resetFields();
    kbForm.setFieldsValue({
      embedding_model_uid: embeddingModels[0]?.model_uid || undefined,
      default_retrieval_mode: "hybrid",
      allow_auto_match: true,
      is_enabled: true,
      is_shared: false,
    });
    setKbOpen(true);
  };

  const openEditKbModal = (row: KbRow) => {
    setEditingKb(row);
    kbForm.resetFields();
    kbForm.setFieldsValue({
      name: row.name,
      code: row.code,
      description: row.description || "",
      embedding_model_uid: row.embedding_model_uid || undefined,
      default_retrieval_mode: row.default_retrieval_mode || "hybrid",
      allow_auto_match: row.allow_auto_match ?? true,
      is_enabled: row.is_enabled ?? true,
      is_shared: Boolean(row.is_shared),
    });
    setKbOpen(true);
  };

  const handleSaveKb = async () => {
    const values = await kbForm.validateFields();
    setSavingKb(true);
    try {
      const common: Record<string, unknown> = {
        name: String(values.name || "").trim(),
        description: String(values.description || "").trim(),
        embedding_model_uid: values.embedding_model_uid || null,
        default_retrieval_mode: values.default_retrieval_mode || "hybrid",
        allow_auto_match: Boolean(values.allow_auto_match),
        is_enabled: Boolean(values.is_enabled),
      };
      if (isAdmin) {
        common.is_shared = Boolean(values.is_shared);
      }
      if (editingKb) {
        await request(`/api/v1/knowledge-bases/${editingKb.kb_uid}`, {
          method: "PUT",
          body: JSON.stringify(common),
        });
        message.success("已更新知识库");
      } else {
        await request("/api/v1/knowledge-bases", {
          method: "POST",
          body: JSON.stringify({
            ...common,
            code: String(values.code || "").trim(),
          }),
        });
        message.success("已创建知识库");
      }
      setKbOpen(false);
      setEditingKb(null);
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存知识库失败");
    } finally {
      setSavingKb(false);
    }
  };

  const handleDeleteKb = async (kbUid: string) => {
    try {
      await request(`/api/v1/knowledge-bases/${kbUid}`, { method: "DELETE" });
      message.success("已删除知识库");
      if (activeKb?.kb_uid === kbUid) {
        setActiveKb(null);
      }
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除知识库失败");
    }
  };

  const loadKbDocuments = useCallback(
    async (kbUid: string, nextPage = 1, nextPageSize = 20) => {
      setLoadingKbDocs(true);
      try {
        const res = await request<PaginatedResult<KbDocumentItem>>(
          `/api/v1/knowledge-bases/${kbUid}/documents?page=${nextPage}&page_size=${nextPageSize}`,
        );
        if (res.items.length === 0 && res.total > 0 && nextPage > 1) {
          const clampedPage = Math.max(1, Math.ceil(res.total / nextPageSize));
          const retryRes = await request<PaginatedResult<KbDocumentItem>>(
            `/api/v1/knowledge-bases/${kbUid}/documents?page=${clampedPage}&page_size=${nextPageSize}`,
          );
          setKbDocs(retryRes.items);
          setKbDocsTotal(retryRes.total);
          setKbDocsPage(retryRes.page);
          setKbDocsPageSize(retryRes.page_size);
          return;
        }
        setKbDocs(res.items);
        setKbDocsTotal(res.total);
        setKbDocsPage(res.page);
        setKbDocsPageSize(res.page_size);
      } catch (err) {
        message.error(err instanceof ApiError ? err.message : "加载知识库文档失败");
      } finally {
        setLoadingKbDocs(false);
      }
    },
    [message],
  );

  const openKbDrawer = (row: KbRow) => {
    setActiveKb(row);
    setKbDocs([]);
    setKbDocsTotal(0);
    setKbDocsPage(1);
    setRetrieveQuery("");
    setRetrieveResult(null);
    void loadKbDocuments(row.kb_uid, 1, kbDocsPageSize);
  };

  const handleUploadKbFiles = async (files: FileList | null) => {
    if (!activeKb || !files || files.length === 0) return;
    setUploadingDoc(true);
    let okCount = 0;
    try {
      for (const file of Array.from(files)) {
        const doc = await uploadKbDocument(activeKb.kb_uid, file, { enableOcr: enableOcrOnUpload });
        okCount += 1;
        if (doc.ocr_pages_count && doc.ocr_pages_count > 0) {
          message.info(`${file.name} 已完成 ${doc.ocr_pages_count} 页视觉 OCR 并切分 ${doc.chunk_count} 块`);
        }
        if (doc.error_message) {
          message.warning(`${file.name} 已入库（${doc.chunk_count} 分块）：${doc.error_message}`);
        }
      }
      if (okCount > 0) {
        message.success(`成功上传并切分 ${okCount} 个文档`);
      }
      await Promise.all([loadKbDocuments(activeKb.kb_uid), loadAll()]);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "上传文档失败");
    } finally {
      setUploadingDoc(false);
      if (kbFileInputRef.current) {
        kbFileInputRef.current.value = "";
      }
    }
  };

  const handleDeleteKbDoc = async (docUid: string) => {
    if (!activeKb) return;
    try {
      await request(`/api/v1/knowledge-bases/${activeKb.kb_uid}/documents/${docUid}`, { method: "DELETE" });
      message.success("已删除文档");
      await Promise.all([loadKbDocuments(activeKb.kb_uid), loadAll()]);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除文档失败");
    }
  };

  const handleViewDocChunks = async (doc: KbDocumentItem, nextPage = 1, nextPageSize = 50) => {
    if (!activeKb) return;
    setInspectDoc(doc);
    setDocChunks([]);
    setLoadingChunks(true);
    try {
      const res = await request<PaginatedResult<KbChunkItem>>(
        `/api/v1/knowledge-bases/${activeKb.kb_uid}/documents/${doc.doc_uid}/chunks?page=${nextPage}&page_size=${nextPageSize}`,
      );
      setDocChunks(res.items);
      setDocChunksTotal(res.total);
      setDocChunksPage(res.page);
      setDocChunksPageSize(res.page_size);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "读取分块失败");
    } finally {
      setLoadingChunks(false);
    }
  };

  const handleReindexKb = async () => {
    if (!activeKb) return;
    setReindexingKb(true);
    try {
      const res = await request<{ kb_uid: string; reindexed_chunks: number; embedding_dim: number }>(
        `/api/v1/knowledge-bases/${activeKb.kb_uid}/reindex`,
        { method: "POST" },
      );
      message.success(`已完成向量重建：${res.reindexed_chunks} 个分块（维度 ${res.embedding_dim}）`);
      setActiveKb((prev) => (prev ? { ...prev, needs_reindex: false } : prev));
      await Promise.all([loadKbDocuments(activeKb.kb_uid), loadAll()]);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "重建向量索引失败");
    } finally {
      setReindexingKb(false);
    }
  };

  const handleTestRetrieve = async () => {
    if (!activeKb || !retrieveQuery.trim()) return;
    setRetrieving(true);
    try {
      const res = await request<KbRetrieveResult>(`/api/v1/knowledge-bases/${activeKb.kb_uid}/retrieve`, {
        method: "POST",
        body: JSON.stringify({ query: retrieveQuery.trim(), top_k: 5 }),
      });
      setRetrieveResult(res);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "召回测试失败");
    } finally {
      setRetrieving(false);
    }
  };

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">知识库</h1>
            <p className="yp-page-subtitle">上传文档并生成向量索引，支持语义 + BM25 混合召回、对话自动匹配与原文引用溯源。</p>
          </div>
          <Button type="primary" icon={<Plus size={14} />} onClick={openCreateKbModal}>
            新增知识库
          </Button>
        </div>

        <div className="yp-panel">
          <div style={{ marginBottom: 16, display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <Input.Search
              allowClear
              placeholder="搜索知识库名称、编码或说明"
              style={{ maxWidth: 340 }}
              value={search}
              onChange={(e) => {
                const v = e.target.value;
                setSearch(v);
                if (!v.trim() && appliedQuery) {
                  setAppliedQuery("");
                  setKbPage(1);
                }
              }}
              onSearch={(v) => {
                setAppliedQuery(v.trim());
                setKbPage(1);
              }}
            />
            <Segmented
              value={viewMode}
              onChange={(val) => setViewMode(val as "card" | "table")}
              options={[
                {
                  value: "card",
                  label: (
                    <Space size={4}>
                      <LayoutGrid size={13} />
                      <span>卡片</span>
                    </Space>
                  ),
                },
                {
                  value: "table",
                  label: (
                    <Space size={4}>
                      <List size={13} />
                      <span>表格</span>
                    </Space>
                  ),
                },
              ]}
            />
          </div>

          {viewMode === "card" ? (
            loading ? (
              <div style={{ padding: "48px 0", textAlign: "center" }}>
                <Spin />
              </div>
            ) : filteredKbs.length === 0 ? (
              <Empty description="暂无匹配的知识库" style={{ padding: "40px 0" }} />
            ) : (
              <>
              <div className="yp-agent-grid">
                {filteredKbs.map((row) => {
                  const embModel = row.embedding_model_uid ? modelMap.get(row.embedding_model_uid) : null;
                  const retrievalLabel = formatRetrievalMode(row.default_retrieval_mode);
                  const modelLabel = row.embedding_model_uid
                    ? embModel
                      ? embModel.display_name
                      : row.embedding_model_uid
                    : "仅关键词 BM25";
                  return (
                    <div key={row.kb_uid} className="yp-agent-card yp-kb-card">
                      <div className="yp-kb-card-head">
                        <div className="yp-kb-card-identity">
                          <span className="yp-agent-card-icon">
                            <BookOpen size={16} />
                          </span>
                          <div className="yp-kb-card-titles">
                            <Tooltip title={row.name}>
                              <div className="yp-kb-card-name">{row.name}</div>
                            </Tooltip>
                            <Tooltip title={row.code}>
                              <div className="yp-kb-card-code yp-mono">
                                {row.code}
                                {row.is_shared ? " · 团队共享" : ""}
                              </div>
                            </Tooltip>
                          </div>
                        </div>
                        <StatusBadge value={row.is_enabled ? row.state : "disabled"} />
                      </div>

                      <div
                        className={`yp-agent-card-desc${row.description ? "" : " yp-kb-card-desc-empty"}`}
                        title={row.description || "暂未填写说明"}
                      >
                        {row.description || "暂未填写说明"}
                      </div>

                      <div className="yp-kb-card-specs">
                        <div className="yp-kb-spec-grid">
                          <div className="yp-kb-spec-item">
                            <span className="yp-kb-spec-label">文档数</span>
                            <span className="yp-kb-spec-value yp-mono">{row.document_count} 篇</span>
                          </div>
                          <div className="yp-kb-spec-item">
                            <span className="yp-kb-spec-label">检索模式</span>
                            <span className="yp-kb-spec-value" title={retrievalLabel}>
                              {retrievalLabel}
                            </span>
                          </div>
                          <div className="yp-kb-spec-item">
                            <span className="yp-kb-spec-label">对话匹配</span>
                            <span className={`yp-kb-spec-value ${row.allow_auto_match ? "is-brand" : "is-muted"}`}>
                              {row.allow_auto_match ? "自动匹配" : "仅手动"}
                            </span>
                          </div>
                        </div>

                        <div className="yp-kb-spec-model">
                          <span className="yp-kb-spec-label" style={{ flexShrink: 0 }}>
                            向量模型
                          </span>
                          <Space size={4} style={{ minWidth: 0 }}>
                            <Tooltip title={modelLabel}>
                              <span className={`yp-kb-spec-model-value${row.embedding_model_uid ? " is-vector" : ""}`}>
                                {modelLabel}
                              </span>
                            </Tooltip>
                            {row.needs_reindex ? (
                              <Tooltip title="已切换或新绑定向量模型，部分历史文档尚未重建向量，建议进入文档抽屉执行「重建向量索引」">
                                <Tag color="orange" style={{ marginInlineEnd: 0, fontSize: 11, lineHeight: "16px", paddingInline: 5 }}>
                                  需重建索引
                                </Tag>
                              </Tooltip>
                            ) : null}
                          </Space>
                        </div>
                      </div>

                      <div className="yp-agent-card-footer">
                        <Button
                          size="small"
                          className="yp-card-primary-btn"
                          icon={<BookOpen size={13} />}
                          onClick={() => openKbDrawer(row)}
                        >
                          文档与召回
                        </Button>
                        <div className="yp-card-icon-actions">
                          {row.can_manage !== false ? (
                            <>
                              <Tooltip title="编辑知识库">
                                <Button
                                  type="text"
                                  size="small"
                                  className="yp-card-icon-btn"
                                  aria-label="编辑知识库"
                                  icon={<Pencil size={14} />}
                                  onClick={() => openEditKbModal(row)}
                                />
                              </Tooltip>
                              <Tooltip title="删除知识库">
                                <Popconfirm title={`确定删除知识库「${row.name}」吗？`} onConfirm={() => handleDeleteKb(row.kb_uid)}>
                                  <Button
                                    type="text"
                                    danger
                                    size="small"
                                    className="yp-card-icon-btn"
                                    aria-label="删除知识库"
                                    icon={<Trash2 size={14} />}
                                  />
                                </Popconfirm>
                              </Tooltip>
                            </>
                          ) : (
                            <Tag style={{ marginInlineEnd: 0 }}>只读</Tag>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
              {kbTotal > kbPageSize ? (
                <div style={{ marginTop: 16, display: "flex", justifyContent: "flex-end" }}>
                  <Pagination
                    current={kbPage}
                    pageSize={kbPageSize}
                    total={kbTotal}
                    showSizeChanger
                    pageSizeOptions={[12, 24, 48]}
                    showTotal={(t) => `共 ${t} 个`}
                    onChange={(p, ps) => {
                      setKbPage(ps !== kbPageSize ? 1 : p);
                      setKbPageSize(ps);
                    }}
                  />
                </div>
              ) : null}
              </>
            )
          ) : (
            <Table<KbRow>
            rowKey="kb_uid"
            loading={loading}
            dataSource={filteredKbs}
            pagination={{
              current: kbPage,
              pageSize: kbPageSize,
              total: kbTotal,
              showSizeChanger: true,
              pageSizeOptions: [12, 24, 48],
              showTotal: (t) => `共 ${t} 个`,
              onChange: (p, ps) => {
                setKbPage(ps !== kbPageSize ? 1 : p);
                setKbPageSize(ps);
              },
            }}
            columns={[
              {
                title: "名称",
                dataIndex: "name",
                render: (_v, r) => (
                  <div>
                    <Space size={6} wrap>
                      <span style={{ fontWeight: 500 }}>{r.name}</span>
                      {r.is_shared ? (
                        <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
                          团队共享
                        </Tag>
                      ) : null}
                      {r.allow_auto_match ? (
                        <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                          自动匹配
                        </Tag>
                      ) : (
                        <Tag style={{ marginInlineEnd: 0 }}>仅手动</Tag>
                      )}
                    </Space>
                    <div className="yp-mono" style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                      {r.code}
                    </div>
                  </div>
                ),
              },
              {
                title: "Embedding 模型",
                dataIndex: "embedding_model_uid",
                render: (uid: string | null, r) => {
                  if (!uid) {
                    return <Tag>仅关键词 BM25</Tag>;
                  }
                  const mdl = modelMap.get(uid);
                  return (
                    <Space size={4} wrap>
                      <Tag color="purple" style={{ marginInlineEnd: 0 }}>
                        {mdl ? mdl.display_name : uid}
                      </Tag>
                      {r.needs_reindex ? (
                        <Tooltip title="部分历史文档的向量与当前模型不一致，建议执行「重建向量索引」">
                          <Tag color="orange" style={{ marginInlineEnd: 0 }}>
                            需重建索引
                          </Tag>
                        </Tooltip>
                      ) : null}
                    </Space>
                  );
                },
              },
              { title: "检索模式", dataIndex: "default_retrieval_mode", width: 110, render: (v: string) => <Tag>{formatRetrievalMode(v)}</Tag> },
              { title: "文档数", dataIndex: "document_count", width: 90, render: (v: number) => <span className="yp-mono">{v}</span> },
              { title: "状态", dataIndex: "state", width: 100, render: (v: string) => <StatusBadge value={v} /> },
              {
                title: "操作",
                key: "actions",
                width: 234,
                render: (_v, r) => (
                  <div className="yp-table-actions">
                    <Button
                      type="text"
                      size="small"
                      className="yp-action-primary"
                      icon={<BookOpen size={13} />}
                      onClick={() => openKbDrawer(r)}
                    >
                      文档与召回
                    </Button>
                    {r.can_manage !== false ? (
                      <>
                        <Button
                          type="text"
                          size="small"
                          className="yp-action-secondary"
                          icon={<Pencil size={13} />}
                          onClick={() => openEditKbModal(r)}
                        >
                          编辑
                        </Button>
                        <span className="yp-table-action-divider" aria-hidden="true" />
                        <Popconfirm title={`确定删除知识库「${r.name}」吗？`} onConfirm={() => handleDeleteKb(r.kb_uid)}>
                          <Button type="text" size="small" danger icon={<Trash2 size={13} />}>
                            删除
                          </Button>
                        </Popconfirm>
                      </>
                    ) : (
                      <Tag style={{ marginInlineEnd: 0 }}>只读</Tag>
                    )}
                  </div>
                ),
              },
            ]}
          />
          )}
        </div>

        <Modal
          title={editingKb ? "编辑知识库" : "新增知识库"}
          open={kbOpen}
          confirmLoading={savingKb}
          onOk={handleSaveKb}
          onCancel={() => {
            setKbOpen(false);
            setEditingKb(null);
          }}
        >
          <Form form={kbForm} layout="vertical" initialValues={{ default_retrieval_mode: "hybrid", allow_auto_match: true, is_enabled: true }}>
            <Form.Item label="知识库名称" name="name" rules={[{ required: true, message: "请输入知识库名称" }]}>
              <Input placeholder="例如：产品架构与运维手册" />
            </Form.Item>
            <Form.Item label="唯一编码" name="code" rules={[{ required: !editingKb, message: "请输入唯一编码" }]}>
              <Input placeholder="例如：product_docs_kb" disabled={Boolean(editingKb)} />
            </Form.Item>
            <Form.Item label="说明" name="description">
              <Input.TextArea rows={2} placeholder="描述知识库覆盖范围，便于 Agent 判断何时检索" />
            </Form.Item>
            <Form.Item
              label="Embedding 向量模型（可选）"
              name="embedding_model_uid"
              extra={
                embeddingModels.length === 0
                  ? "当前尚未在「模型管理」中添加用途为 Embedding 的模型；留空时将自动使用中英双语关键词（BM25）召回。"
                  : "绑定后上传文档将自动生成向量并启用混合召回；留空时仅使用关键词（BM25）召回。"
              }
            >
              <Select
                allowClear
                placeholder="不选则回退纯关键词 BM25 召回"
                options={embeddingModels.map((m) => ({
                  value: m.model_uid,
                  label: `${m.display_name} (${m.model_code})`,
                }))}
              />
            </Form.Item>
            <Space size={16} wrap>
              <Form.Item label="默认检索模式" name="default_retrieval_mode">
                <Select
                  style={{ width: 180 }}
                  options={[
                    { value: "hybrid", label: "混合召回（推荐）" },
                    { value: "semantic", label: "纯向量语义" },
                    { value: "keyword", label: "纯关键词 BM25" },
                  ]}
                />
              </Form.Item>
              <Form.Item
                label="允许对话自动匹配"
                name="allow_auto_match"
                valuePropName="checked"
                tooltip="开启后对话将按用户消息自动召回该知识库进入候选集；私密或专项知识库建议关闭，仅手动勾选或 Agent 绑定时使用"
              >
                <Switch />
              </Form.Item>
              <Form.Item label="启用" name="is_enabled" valuePropName="checked">
                <Switch />
              </Form.Item>
              {isAdmin ? (
                <Form.Item
                  label="团队共享"
                  name="is_shared"
                  valuePropName="checked"
                  tooltip="开启后全体团队成员可在对话自动匹配、Agent 绑定及在线召回测试中只读使用该知识库"
                >
                  <Switch />
                </Form.Item>
              ) : null}
            </Space>
          </Form>
        </Modal>

        <Drawer
          title={
            activeKb ? (
              <Space size={8}>
                <span>知识库文档与召回 · {activeKb.name}</span>
                {activeKb.can_manage === false ? <Tag color="cyan">团队共享 · 只读</Tag> : null}
              </Space>
            ) : (
              "知识库文档与召回"
            )
          }
          open={Boolean(activeKb)}
          onClose={() => setActiveKb(null)}
          width={780}
        >
          {activeKb ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
              {activeKb.needs_reindex ? (
                <Alert
                  type="warning"
                  showIcon
                  message="当前知识库已更换或新绑定向量模型，部分历史文档仍为旧向量或未向量化，建议点击下方「重建向量索引」以恢复最佳语义召回效果。"
                />
              ) : null}
              <input
                ref={kbFileInputRef}
                type="file"
                multiple
                accept=".txt,.md,.markdown,.pdf,.docx,.pptx,.xlsx,.csv,.tsv,.html,.htm,.json,.yaml,.yml,.py,.ts,.tsx,.js,.sql,.log"
                style={{ display: "none" }}
                onChange={(e) => void handleUploadKbFiles(e.target.files)}
              />
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                {activeKb.can_manage !== false ? (
                  <Space size={10} wrap>
                    <Tooltip title="支持 PDF / DOCX / PPTX / XLSX / CSV / HTML / MD / TXT，最高 50 MB / 50 万字">
                      <Button
                        type="primary"
                        icon={<FileUp size={14} />}
                        loading={uploadingDoc}
                        onClick={() => kbFileInputRef.current?.click()}
                      >
                        上传文档
                      </Button>
                    </Tooltip>
                    <Tooltip title="开启后上传扫描件 PDF 将自动调用平台视觉模型识别前 10 页并入库">
                      <Space size={6} style={{ fontSize: 12, color: "var(--yp-color-text-secondary)" }}>
                        <Switch size="small" checked={enableOcrOnUpload} onChange={setEnableOcrOnUpload} />
                        <span>扫描件 OCR</span>
                      </Space>
                    </Tooltip>
                    <Button
                      icon={<RefreshCw size={14} />}
                      loading={reindexingKb}
                      disabled={!activeKb.embedding_model_uid}
                      onClick={handleReindexKb}
                    >
                      重建向量索引
                    </Button>
                  </Space>
                ) : (
                  <span style={{ fontSize: 12.5, color: "var(--yp-color-text-muted)" }}>
                    该知识库由平台管理员团队共享，仅支持查看文档切片与在线召回测试
                  </span>
                )}
                <Space size={6}>
                  <Tag color={activeKb.embedding_model_uid ? "purple" : "default"}>
                    {activeKb.embedding_model_uid
                      ? `Embedding: ${modelMap.get(activeKb.embedding_model_uid)?.display_name || activeKb.embedding_model_uid}`
                      : "纯关键词 BM25"}
                  </Tag>
                  <Tag>{formatRetrievalMode(activeKb.default_retrieval_mode)}</Tag>
                </Space>
              </div>

              <Table<KbDocumentItem>
                rowKey="doc_uid"
                size="small"
                loading={loadingKbDocs}
                dataSource={kbDocs}
                pagination={
                  kbDocsTotal > kbDocsPageSize
                    ? {
                        current: kbDocsPage,
                        pageSize: kbDocsPageSize,
                        total: kbDocsTotal,
                        size: "small",
                        showSizeChanger: true,
                        showTotal: (t) => `共 ${t} 篇`,
                        onChange: (p, ps) => {
                          if (activeKb) {
                            void loadKbDocuments(activeKb.kb_uid, ps !== kbDocsPageSize ? 1 : p, ps);
                          }
                        },
                      }
                    : false
                }
                locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无文档，点击上方「上传文档」入库" /> }}
                columns={[
                  {
                    title: "文件名",
                    dataIndex: "filename",
                    render: (v: string, r) => (
                      <div>
                        <div style={{ fontWeight: 500 }}>{v}</div>
                        {r.error_message ? (
                          <div style={{ fontSize: 11, color: "var(--yp-color-warning, #d97706)" }}>{r.error_message}</div>
                        ) : null}
                      </div>
                    ),
                  },
                  { title: "分块", dataIndex: "chunk_count", width: 70, render: (v: number) => <span className="yp-mono">{v}</span> },
                  { title: "字符数", dataIndex: "char_count", width: 85, render: (v: number) => <span className="yp-mono">{v}</span> },
                  {
                    title: "向量维",
                    dataIndex: "embedding_dim",
                    width: 80,
                    render: (v: number) => <span className="yp-mono">{v > 0 ? v : "-"}</span>,
                  },
                  { title: "状态", dataIndex: "state", width: 95, render: (v: string) => <StatusBadge value={v} /> },
                  {
                    title: "操作",
                    key: "actions",
                    width: 118,
                    render: (_v, r) => (
                      <div className="yp-table-actions">
                        <Button
                          type="text"
                          size="small"
                          className="yp-action-primary"
                          icon={<Eye size={13} />}
                          onClick={() => void handleViewDocChunks(r)}
                        >
                          分块
                        </Button>
                        {activeKb.can_manage !== false ? (
                          <>
                            <span className="yp-table-action-divider" aria-hidden="true" />
                            <Tooltip title="删除文档">
                              <Popconfirm title={`确定删除文档「${r.filename}」吗？`} onConfirm={() => void handleDeleteKbDoc(r.doc_uid)}>
                                <Button
                                  type="text"
                                  size="small"
                                  danger
                                  className="yp-card-icon-btn"
                                  aria-label="删除文档"
                                  icon={<Trash2 size={13} />}
                                />
                              </Popconfirm>
                            </Tooltip>
                          </>
                        ) : null}
                      </div>
                    ),
                  },
                ]}
              />

              <div
                style={{
                  borderTop: "1px solid var(--yp-color-border)",
                  paddingTop: 16,
                  display: "flex",
                  flexDirection: "column",
                  gap: 12,
                }}
              >
                <div style={{ fontWeight: 600, fontSize: 14 }}>在线召回测试</div>
                <div style={{ display: "flex", gap: 8 }}>
                  <Input
                    value={retrieveQuery}
                    onChange={(e) => setRetrieveQuery(e.target.value)}
                    onPressEnter={() => void handleTestRetrieve()}
                    placeholder="输入测试问题，验证向量 + BM25 混合召回效果..."
                  />
                  <Button
                    type="primary"
                    icon={<Search size={14} />}
                    loading={retrieving}
                    onClick={() => void handleTestRetrieve()}
                  >
                    召回测试
                  </Button>
                </div>

                {retrieveResult ? (
                  <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    <Space size={6} wrap>
                      <Tag color={retrieveResult.used_vector ? "purple" : "default"}>
                        {retrieveResult.used_vector ? "已启用向量语义 + BM25" : "纯关键词 BM25 召回"}
                      </Tag>
                      <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>
                        共命中 {retrieveResult.hits.length} 条分块
                      </span>
                    </Space>
                    {retrieveResult.warning ? <Alert type="warning" showIcon message={retrieveResult.warning} /> : null}
                    {retrieveResult.hits.length === 0 ? (
                      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未命中相关片段" />
                    ) : (
                      retrieveResult.hits.map((h) => (
                        <div key={h.chunk_uid} className="yp-inspector-tool-row">
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <Space size={6}>
                              <span style={{ fontWeight: 500, fontSize: 13 }}>{h.filename}</span>
                              <Tag className="yp-mono" style={{ marginInlineEnd: 0 }}>
                                #{h.chunk_index}
                              </Tag>
                            </Space>
                            <Space size={6} className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                              <span>综合 {h.score.toFixed(3)}</span>
                              <span>· 语义 {h.semantic_score.toFixed(3)}</span>
                              <span>· 关键词 {h.keyword_score.toFixed(3)}</span>
                            </Space>
                          </div>
                          <div style={{ fontSize: 12.5, whiteSpace: "pre-wrap", color: "var(--yp-color-text-secondary)", marginTop: 4 }}>
                            {h.content_text}
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                ) : null}
              </div>
            </div>
          ) : null}
        </Drawer>

        <Modal
          title={inspectDoc ? `${inspectDoc.filename} · 分块预览 (${docChunksTotal})` : "分块预览"}
          open={Boolean(inspectDoc)}
          footer={
            inspectDoc && docChunksTotal > docChunksPageSize ? (
              <div style={{ display: "flex", justifyContent: "flex-end" }}>
                <Pagination
                  size="small"
                  current={docChunksPage}
                  pageSize={docChunksPageSize}
                  total={docChunksTotal}
                  showSizeChanger={false}
                  showTotal={(t) => `共 ${t} 块`}
                  onChange={(p) => void handleViewDocChunks(inspectDoc, p, docChunksPageSize)}
                />
              </div>
            ) : null
          }
          onCancel={() => setInspectDoc(null)}
          width={680}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 460, overflowY: "auto" }}>
            {loadingChunks ? (
              <div style={{ padding: 24, textAlign: "center", color: "var(--yp-color-text-muted)" }}>正在加载分块...</div>
            ) : (
              docChunks.map((ch) => (
                <div key={ch.chunk_uid} className="yp-inspector-tool-row">
                  <Space size={8} style={{ marginBottom: 4 }}>
                    <Tag className="yp-mono" style={{ marginInlineEnd: 0 }}>
                      #{ch.chunk_index}
                    </Tag>
                    <span className="yp-mono" style={{ fontSize: 11, color: "var(--yp-color-text-muted)" }}>
                      约 {ch.token_estimate} tokens · {ch.has_embedding ? `${ch.embedding_dim}维向量` : "无向量"}
                    </span>
                  </Space>
                  <div style={{ fontSize: 12.5, whiteSpace: "pre-wrap" }}>{ch.content_text}</div>
                </div>
              ))
            )}
          </div>
        </Modal>
      </div>
    </div>
  );
}
