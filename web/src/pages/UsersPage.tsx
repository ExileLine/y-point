import {
  Alert,
  App as AntdApp,
  Button,
  Form,
  Input,
  Modal,
  Popconfirm,
  Result,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { Ban, CheckCircle2, KeyRound, Pencil, Search, Shield, Trash2, UserPlus } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import {
  ApiError,
  createUser,
  deleteUser,
  getCachedUser,
  listUsers,
  resetUserPassword,
  updateUser,
  type AdminUserItem,
} from "../api";
import { StatusBadge } from "../components/StatusBadge";

interface UserFormValues {
  username: string;
  password?: string;
  confirm_password?: string;
  nickname?: string;
  mail?: string;
  phone?: string;
  department?: string;
  position?: string;
  login_type: "single" | "many";
  remark?: string;
}

interface ResetPasswordFormValues {
  new_password: string;
  confirm_password: string;
}

const LOGIN_TYPE_OPTIONS = [
  { value: "many", label: "多端登录（允许同时在线）" },
  { value: "single", label: "单端登录（新登录互踢旧会话）" },
];

export default function UsersPage() {
  const navigate = useNavigate();
  const { message } = AntdApp.useApp();
  const currentUser = getCachedUser();

  const [rows, setRows] = useState<AdminUserItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [loading, setLoading] = useState(true);
  const [forbidden, setForbidden] = useState(false);

  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const prevDebouncedRef = useRef("");
  const [statusFilter, setStatusFilter] = useState<"all" | "enabled" | "disabled">("all");

  const [modalOpen, setModalOpen] = useState(false);
  const [editingUser, setEditingUser] = useState<AdminUserItem | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm<UserFormValues>();

  const [resetTarget, setResetTarget] = useState<AdminUserItem | null>(null);
  const [resetting, setResetting] = useState(false);
  const [resetForm] = Form.useForm<ResetPasswordFormValues>();

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const next = searchInput.trim();
      setDebouncedQuery(next);
      if (prevDebouncedRef.current !== next) {
        prevDebouncedRef.current = next;
        setPage(1);
      }
    }, 280);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const isEnabledParam =
        statusFilter === "enabled" ? true : statusFilter === "disabled" ? false : null;
      const res = await listUsers({
        q: debouncedQuery || undefined,
        is_enabled: isEnabledParam,
        page,
        page_size: pageSize,
      });
      setForbidden(false);
      if (res.items.length === 0 && res.total > 0 && page > 1) {
        setPage(Math.max(1, Math.ceil(res.total / pageSize)));
        return;
      }
      setRows(res.items);
      setTotal(res.total);
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) {
        setForbidden(true);
      } else {
        message.error(err instanceof ApiError ? err.message : "加载用户列表失败");
      }
    } finally {
      setLoading(false);
    }
  }, [debouncedQuery, message, page, pageSize, statusFilter]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleOpenCreate = () => {
    setEditingUser(null);
    form.resetFields();
    form.setFieldsValue({ login_type: "many" });
    setModalOpen(true);
  };

  const handleOpenEdit = (record: AdminUserItem) => {
    setEditingUser(record);
    form.resetFields();
    form.setFieldsValue({
      username: record.username,
      nickname: record.nickname || "",
      mail: record.mail || "",
      phone: record.phone || "",
      department: record.department || "",
      position: record.position || "",
      login_type: record.login_type === "single" ? "single" : "many",
      remark: record.remark || "",
    });
    setModalOpen(true);
  };

  const handleSubmitUser = async (values: UserFormValues) => {
    setSubmitting(true);
    try {
      if (editingUser) {
        await updateUser(editingUser.id, {
          nickname: values.nickname ?? "",
          mail: values.mail ?? "",
          phone: values.phone ?? "",
          department: values.department ?? "",
          position: values.position ?? "",
          login_type: values.login_type,
          remark: values.remark ?? "",
        });
        message.success(`已更新成员 ${editingUser.username} 的资料`);
      } else {
        await createUser({
          username: values.username.trim(),
          password: values.password || "",
          nickname: values.nickname?.trim() || undefined,
          mail: values.mail?.trim() || undefined,
          phone: values.phone?.trim() || undefined,
          department: values.department?.trim() || undefined,
          position: values.position?.trim() || undefined,
          login_type: values.login_type,
          remark: values.remark?.trim() || undefined,
        });
        message.success(`已创建团队成员 ${values.username.trim()}`);
      }
      setModalOpen(false);
      setEditingUser(null);
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "保存成员信息失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleToggleEnabled = async (record: AdminUserItem) => {
    try {
      const nextEnabled = !record.is_enabled;
      await updateUser(record.id, { is_enabled: nextEnabled });
      message.success(
        nextEnabled
          ? `已重新启用账号 ${record.username}`
          : `已禁用账号 ${record.username}，其活跃会话与 API Key 已立即失效`,
      );
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "切换账号状态失败");
    }
  };

  const handleOpenResetPassword = (record: AdminUserItem) => {
    setResetTarget(record);
    resetForm.resetFields();
  };

  const handleResetPassword = async (values: ResetPasswordFormValues) => {
    if (!resetTarget) return;
    setResetting(true);
    try {
      await resetUserPassword(resetTarget.id, values.new_password);
      message.success(`已重置 ${resetTarget.username} 的密码，其既有登录会话已全部失效`);
      setResetTarget(null);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "重置密码失败");
    } finally {
      setResetting(false);
    }
  };

  const handleDeleteUser = async (record: AdminUserItem) => {
    try {
      await deleteUser(record.id);
      message.success(`已删除成员 ${record.username}`);
      await loadData();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除成员失败");
    }
  };

  if (forbidden || (currentUser && currentUser.is_admin === false)) {
    return (
      <div className="yp-page-scroll">
        <div className="yp-page-container">
          <div className="yp-section-card">
            <Result
              status="403"
              title="无权访问用户管理"
              subTitle="仅平台超级管理员可查看与管理团队成员账号。"
              extra={
                <Button type="primary" onClick={() => navigate("/chat")}>
                  返回对话工作台
                </Button>
              }
            />
          </div>
        </div>
      </div>
    );
  }

  const columns: ColumnsType<AdminUserItem> = [
    {
      title: "成员",
      dataIndex: "username",
      key: "username",
      width: 215,
      render: (_: string, record: AdminUserItem) => {
        const isSelf = currentUser?.id === record.id;
        return (
          <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
            <Space size={6} wrap>
              <span style={{ fontWeight: 600 }}>{record.nickname || record.username}</span>
              {record.is_admin ? (
                <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 3 }}>
                    <Shield size={11} />
                    平台管理员
                  </span>
                </Tag>
              ) : (
                <Tag style={{ marginInlineEnd: 0 }}>团队成员</Tag>
              )}
              {isSelf ? (
                <Tag color="green" style={{ marginInlineEnd: 0 }}>
                  我
                </Tag>
              ) : null}
            </Space>
            <span style={{ fontSize: 12, color: "var(--yp-color-text-muted)" }}>@{record.username}</span>
          </div>
        );
      },
    },
    {
      title: "部门 / 职位",
      key: "org",
      width: 155,
      render: (_: unknown, record: AdminUserItem) => {
        const parts = [record.department, record.position].filter(Boolean);
        return parts.length > 0 ? (
          <span>{parts.join(" · ")}</span>
        ) : (
          <span style={{ color: "var(--yp-color-text-muted)" }}>—</span>
        );
      },
    },
    {
      title: "联系方式",
      key: "contact",
      width: 180,
      render: (_: unknown, record: AdminUserItem) =>
        record.mail || record.phone ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 12.5 }}>
            {record.mail ? <span>{record.mail}</span> : null}
            {record.phone ? <span style={{ color: "var(--yp-color-text-muted)" }}>{record.phone}</span> : null}
          </div>
        ) : (
          <span style={{ color: "var(--yp-color-text-muted)" }}>—</span>
        ),
    },
    {
      title: "登录策略",
      dataIndex: "login_type",
      key: "login_type",
      width: 96,
      render: (val: string) =>
        val === "single" ? (
          <Tag style={{ marginInlineEnd: 0 }}>单端互踢</Tag>
        ) : (
          <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
            多端登录
          </Tag>
        ),
    },
    {
      title: "状态",
      dataIndex: "is_enabled",
      key: "is_enabled",
      width: 88,
      render: (enabled: boolean) => <StatusBadge value={enabled ? "ok" : "disabled"} />,
    },
    {
      title: "创建时间",
      dataIndex: "create_time",
      key: "create_time",
      width: 152,
      render: (val: string | null) => (
        <span style={{ fontSize: 12.5, color: "var(--yp-color-text-muted)" }}>{val || "—"}</span>
      ),
    },
    {
      title: "操作",
      key: "actions",
      width: 230,
      render: (_: unknown, record: AdminUserItem) => {
        const isSelf = currentUser?.id === record.id;
        const protectedAccount = isSelf || record.is_admin;
        const protectReason = isSelf ? "不能操作当前登录账号" : "平台超级管理员不可禁用或删除";
        return (
          <div className="yp-table-actions">
            <Button size="small" icon={<Pencil size={13} />} onClick={() => handleOpenEdit(record)}>
              编辑
            </Button>
            <Button size="small" icon={<KeyRound size={13} />} onClick={() => handleOpenResetPassword(record)}>
              重置密码
            </Button>
            {protectedAccount ? (
              <Tooltip title={protectReason}>
                <Button size="small" disabled icon={<Ban size={13} />}>
                  禁用
                </Button>
              </Tooltip>
            ) : (
              <Popconfirm
                title={record.is_enabled ? `确认禁用 ${record.username}？` : `确认启用 ${record.username}？`}
                description={
                  record.is_enabled
                    ? "禁用后将立即吊销该成员全部会话令牌并停用其 API Key。"
                    : "重新启用后该成员可恢复登录使用。"
                }
                okText="确认"
                cancelText="取消"
                onConfirm={() => void handleToggleEnabled(record)}
              >
                <Button
                  size="small"
                  danger={record.is_enabled}
                  icon={record.is_enabled ? <Ban size={13} /> : <CheckCircle2 size={13} />}
                >
                  {record.is_enabled ? "禁用" : "启用"}
                </Button>
              </Popconfirm>
            )}
            {protectedAccount ? (
              <Tooltip title={protectReason}>
                <Button size="small" danger disabled icon={<Trash2 size={13} />} aria-label="删除用户" />
              </Tooltip>
            ) : (
              <Popconfirm
                title={`确认删除成员 ${record.username}？`}
                description="逻辑删除后该账号无法登录、令牌与 API Key 立即吊销，用户名可重新分配。"
                okText="确认删除"
                okButtonProps={{ danger: true }}
                cancelText="取消"
                onConfirm={() => void handleDeleteUser(record)}
              >
                <Button size="small" danger icon={<Trash2 size={13} />} aria-label="删除用户" />
              </Popconfirm>
            )}
          </div>
        );
      },
    },
  ];

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container">
        <div className="yp-page-header">
          <div>
            <h1 className="yp-page-title">用户管理</h1>
            <p className="yp-page-subtitle">
              管理团队成员账号、启停状态与登录并发策略；不同成员的会话、私有 Agent、密钥与知识库默认按账号隔离
            </p>
          </div>
          <Button type="primary" icon={<UserPlus size={15} />} onClick={handleOpenCreate}>
            新增成员
          </Button>
        </div>

        <div className="yp-section-card">
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 12,
              marginBottom: 16,
            }}
          >
            <Space wrap size={10}>
              <Input
                allowClear
                placeholder="搜索用户名、昵称、邮箱、部门或职位"
                prefix={<Search size={14} style={{ color: "var(--yp-color-text-muted)" }} />}
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                style={{ width: 290 }}
              />
              <Select
                value={statusFilter}
                onChange={(val) => {
                  setStatusFilter(val);
                  setPage(1);
                }}
                style={{ width: 132 }}
                options={[
                  { value: "all", label: "全部状态" },
                  { value: "enabled", label: "仅正常" },
                  { value: "disabled", label: "仅已停用" },
                ]}
              />
            </Space>
            <span style={{ fontSize: 12.5, color: "var(--yp-color-text-muted)" }}>共 {total} 位成员</span>
          </div>

          <Table<AdminUserItem>
            rowKey="id"
            loading={loading}
            dataSource={rows}
            columns={columns}
            scroll={{ x: 1080 }}
            pagination={{
              current: page,
              pageSize,
              total,
              showSizeChanger: true,
              showTotal: (t) => `共 ${t} 条`,
              onChange: (nextPage, nextSize) => {
                setPage(nextPage);
                setPageSize(nextSize);
              },
            }}
          />
        </div>
      </div>

      <Modal
        open={modalOpen}
        title={editingUser ? `编辑成员：${editingUser.username}` : "新增团队成员"}
        okText={editingUser ? "保存更改" : "创建账号"}
        cancelText="取消"
        confirmLoading={submitting}
        onCancel={() => {
          setModalOpen(false);
          setEditingUser(null);
        }}
        onOk={() => form.submit()}
        destroyOnHidden
        width={540}
      >
        <Form<UserFormValues>
          form={form}
          layout="vertical"
          onFinish={(values) => void handleSubmitUser(values)}
          style={{ marginTop: 12 }}
        >
          <Form.Item
            name="username"
            label="登录用户名"
            rules={[
              { required: true, message: "请输入用户名" },
              { min: 2, max: 64, message: "长度需在 2~64 个字符之间" },
              { pattern: /^[A-Za-z0-9_.-]+$/, message: "仅支持字母、数字及 _ . -" },
            ]}
          >
            <Input placeholder="例如 alice" disabled={Boolean(editingUser)} autoComplete="off" />
          </Form.Item>

          {!editingUser ? (
            <>
              <Form.Item
                name="password"
                label="初始密码"
                rules={[
                  { required: true, message: "请输入初始密码" },
                  { min: 8, message: "密码长度至少 8 位" },
                  {
                    validator: (_, val: string | undefined) => {
                      if (!val) return Promise.resolve();
                      const byteLen = new TextEncoder().encode(val).length;
                      if (byteLen > 72) return Promise.reject(new Error("密码 UTF-8 字节长度不能超过 72"));
                      return Promise.resolve();
                    },
                  },
                ]}
              >
                <Input.Password placeholder="至少 8 位字符" autoComplete="new-password" />
              </Form.Item>
              <Form.Item
                name="confirm_password"
                label="确认初始密码"
                dependencies={["password"]}
                rules={[
                  { required: true, message: "请再次输入初始密码" },
                  ({ getFieldValue }) => ({
                    validator(_, value) {
                      if (!value || getFieldValue("password") === value) {
                        return Promise.resolve();
                      }
                      return Promise.reject(new Error("两次输入的密码不一致"));
                    },
                  }),
                ]}
              >
                <Input.Password placeholder="请再次输入初始密码" autoComplete="new-password" />
              </Form.Item>
            </>
          ) : null}

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Form.Item name="nickname" label="显示昵称">
              <Input placeholder="例如 Alice" maxLength={128} />
            </Form.Item>
            <Form.Item name="login_type" label="登录并发策略" rules={[{ required: true }]}>
              <Select options={LOGIN_TYPE_OPTIONS} />
            </Form.Item>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Form.Item name="department" label="部门">
              <Input placeholder="例如 研发部" maxLength={64} />
            </Form.Item>
            <Form.Item name="position" label="职位">
              <Input placeholder="例如 算法工程师" maxLength={64} />
            </Form.Item>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <Form.Item name="mail" label="邮箱">
              <Input placeholder="alice@example.com" maxLength={256} />
            </Form.Item>
            <Form.Item name="phone" label="手机号">
              <Input placeholder="选填" maxLength={64} />
            </Form.Item>
          </div>

          <Form.Item name="remark" label="备注">
            <Input.TextArea rows={2} placeholder="选填备注信息" maxLength={255} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={Boolean(resetTarget)}
        title={resetTarget ? `重置密码：${resetTarget.username}` : "重置密码"}
        okText="确认重置"
        cancelText="取消"
        confirmLoading={resetting}
        onCancel={() => setResetTarget(null)}
        onOk={() => resetForm.submit()}
        destroyOnHidden
        width={440}
      >
        <Alert
          type="warning"
          showIcon
          style={{ marginTop: 8, marginBottom: 16 }}
          message="重置密码后，该成员所有设备的既有登录会话将立即失效，需使用新密码重新登录。"
        />
        <Form<ResetPasswordFormValues>
          form={resetForm}
          layout="vertical"
          onFinish={(values) => void handleResetPassword(values)}
        >
          <Form.Item
            name="new_password"
            label="新密码"
            rules={[
              { required: true, message: "请输入新密码" },
              { min: 8, message: "密码长度至少 8 位" },
              {
                validator: (_, val: string | undefined) => {
                  if (!val) return Promise.resolve();
                  const byteLen = new TextEncoder().encode(val).length;
                  if (byteLen > 72) return Promise.reject(new Error("密码 UTF-8 字节长度不能超过 72"));
                  return Promise.resolve();
                },
              },
            ]}
          >
            <Input.Password placeholder="至少 8 位字符" autoComplete="new-password" />
          </Form.Item>
          <Form.Item
            name="confirm_password"
            label="确认新密码"
            dependencies={["new_password"]}
            rules={[
              { required: true, message: "请再次输入新密码" },
              ({ getFieldValue }) => ({
                validator(_, value) {
                  if (!value || getFieldValue("new_password") === value) {
                    return Promise.resolve();
                  }
                  return Promise.reject(new Error("两次输入的新密码不一致"));
                },
              }),
            ]}
          >
            <Input.Password placeholder="请再次输入新密码" autoComplete="new-password" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
