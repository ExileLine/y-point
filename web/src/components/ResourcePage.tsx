import { useEffect, type ReactNode } from "react";
import { Alert, Button, Card, Empty, Grid, List, Pagination, Skeleton, Table, Tag } from "antd";
import type { ColumnsType, TableProps } from "antd/es/table";
import "../styles/resources.css";

export function PageHeader({ title, description, actions }: { title: string; description?: string; actions?: ReactNode }) {
  return <header className="resource-page-heading">
    <div className="resource-heading-copy"><h1>{title}</h1>{description && <p>{description}</p>}</div>
    {actions && <div className="resource-heading-actions">{actions}</div>}
  </header>;
}

export function ResourceCard({ icon, title, description, tags, meta, actions }: {
  icon: ReactNode; title: string; description?: string; tags?: ReactNode; meta?: ReactNode; actions?: ReactNode;
}) {
  return <Card size="small" className="resource-card"><div className="resource-card-heading"><span className="resource-icon">{icon}</span><strong>{title}</strong></div>
    {description !== undefined && <p className="resource-card-description">{description || "暂无用途说明"}</p>}{tags && <div className="resource-tags">{tags}</div>}
    {meta && <div className="resource-card-meta">{meta}</div>}{actions && <div className="resource-card-actions">{actions}</div>}
  </Card>;
}

export function EnabledStatus({ enabled }: { enabled: boolean }) {
  return <Tag color={enabled ? "success" : "default"}>{enabled ? "已启用" : "已停用"}</Tag>;
}

export function ResourceEmpty({ description, children }: { description: string; children?: ReactNode }) {
  return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={description}>{children}</Empty>;
}

type ServerPagination = {
  current: number;
  pageSize: number;
  total: number;
  onChange: (page: number) => void;
};

const clientPageSize = 20;

export function ResourceCollection<T extends object>({
  items, columns, renderCard, rowKey, loading, empty, scrollX = "max-content", serverPagination, clientPage, onClientPageChange, loadedAt, error, onRetry,
  view, className, tableLayout, paginateLocally = true,
}: {
  items: T[];
  columns: ColumnsType<T>;
  renderCard: (item: T) => ReactNode;
  rowKey: keyof T;
  loading: boolean;
  empty: ReactNode;
  scrollX?: number | string | false;
  view?: "table" | "cards";
  className?: string;
  tableLayout?: TableProps<T>["tableLayout"];
  paginateLocally?: boolean;
  serverPagination?: ServerPagination;
  clientPage?: number;
  onClientPageChange?: (page: number, replace?: boolean) => void;
  loadedAt?: string;
  error?: string;
  onRetry?: () => void;
}) {
  const screens = Grid.useBreakpoint();
  const initialLoading = loading && !loadedAt;
  const lastPage = Math.max(1, Math.ceil(items.length / clientPageSize));
  const current = clientPage === undefined ? undefined : Math.min(clientPage, lastPage);
  const localPagination = paginateLocally && !serverPagination && lastPage > 1 ? {
    pageSize: clientPageSize, showSizeChanger: false, current,
    onChange: onClientPageChange && ((page: number) => onClientPageChange(page)),
  } : false;

  useEffect(() => {
    if (current !== undefined && current !== clientPage && loadedAt && !loading && !error) {
      onClientPageChange?.(current, true);
    }
  }, [clientPage, current, error, loadedAt, loading, onClientPageChange]);
  const feedback = error && <Alert className="resource-alert" type="error" showIcon message={error}
    description={loadedAt && <>上次同步于 <time dateTime={loadedAt}>{new Date(loadedAt).toLocaleTimeString()}</time></>}
    action={onRetry && <Button size="small" onClick={onRetry}>重试</Button>} />;

  const displayTable = view ? view === "table" : screens.md;
  return <div className={["resource-collection", className].filter(Boolean).join(" ")} aria-busy={loading}>
    {feedback}
    {initialLoading && <div className="resource-loading" role="status" aria-label="正在加载资源"><Skeleton active paragraph={{ rows: 5 }} /></div>}
    {!initialLoading && (!error || loadedAt) && (displayTable
      ? <Table rowKey={String(rowKey)} columns={columns} dataSource={items} pagination={localPagination}
        locale={{ emptyText: empty }} tableLayout={tableLayout} scroll={scrollX === false ? undefined : { x: scrollX }} />
      : <List className="resource-mobile-list" dataSource={items} rowKey={(item) => String(item[rowKey])}
        locale={{ emptyText: empty }} pagination={localPagination && { ...localPagination, simple: true }}
        renderItem={(item) => <List.Item>{renderCard(item)}</List.Item>} />)}
    {serverPagination && serverPagination.total > serverPagination.pageSize && (
      <Pagination className="resource-pagination" {...serverPagination} simple={!screens.md} showSizeChanger={false} />
    )}
  </div>;
}
