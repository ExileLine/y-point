import { useEffect, useState } from "react";
import { Alert, Button, Form, Input, Modal, Popconfirm, Select, Space, Table, Tabs, Tag, message } from "antd";
import {
  createUser, listAuditEvents, listUsers, resetUserPassword, setUserStatus,
  type AuditEvent, type ManagedUser,
} from "./api";
import "./styles/memories.css";

type UserFields = Parameters<typeof createUser>[0];

function displayTime(value: string | null) {
  return value ? new Date(value).toLocaleString() : "—";
}

export default function Users({ currentUserId }: { currentUserId: number }) {
  const [page, setPage] = useState(1);
  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [total, setTotal] = useState(0);
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [tab, setTab] = useState("users");
  const [revision, refresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [editor, setEditor] = useState<"new" | ManagedUser | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [form] = Form.useForm<UserFields>();

  useEffect(() => {
    let current = true;
    setError("");
    setLoading(true);
    const result = tab === "users"
      ? listUsers(page).then((data) => { if (current) { setUsers(data.items); setTotal(data.total); } })
      : listAuditEvents().then((data) => { if (current) setAudit(data); });
    result
      .catch((failure: unknown) => { if (current) setError(failure instanceof Error ? failure.message : "加载失败"); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [tab, page, revision]);

  function openEditor(value: "new" | ManagedUser) {
    form.resetFields();
    setSaveError("");
    setEditor(value);
  }

  async function save(values: UserFields) {
    if (!editor) return;
    setSaving(true);
    setSaveError("");
    try {
      if (editor === "new") await createUser(values);
      else await resetUserPassword(editor.id, values.password);
      setEditor(null);
      refresh((value) => value + 1);
      message.success(editor === "new" ? "用户已创建" : "密码已重置，原会话已撤销");
    } catch (failure) {
      setSaveError(failure instanceof Error ? failure.message : "保存失败");
    } finally {
      setSaving(false);
    }
  }

  async function toggle(user: ManagedUser) {
    try {
      await setUserStatus(user.id, user.status === 1 ? 0 : 1);
      refresh((value) => value + 1);
    } catch (failure) {
      message.error(failure instanceof Error ? failure.message : "更新失败");
    }
  }

  return (
    <div className="memory-page">
      {error && <Alert type="error" showIcon message={error} action={<Button onClick={() => refresh((value) => value + 1)}>重试</Button>} />}
      <Tabs activeKey={tab} onChange={setTab} tabBarExtraContent={tab === "users"
        ? <Button type="primary" onClick={() => openEditor("new")}>创建用户</Button>
        : <Button onClick={() => refresh((value) => value + 1)}>刷新</Button>}
        items={[
          {
            key: "users", label: "用户", children: <Table<ManagedUser> rowKey="id" dataSource={users} loading={loading} scroll={{ x: "max-content" }}
              pagination={{ current: page, total, pageSize: 20, showSizeChanger: false, onChange: setPage }}
              columns={[
                { title: "用户名", dataIndex: "username", render: (_, user) => user.username || user.mail || `#${user.id}` },
                { title: "昵称", dataIndex: "nickname", render: (value) => value || "—" },
                { title: "角色", dataIndex: "role", render: (value) => value === "admin" ? "管理员" : "成员" },
                { title: "状态", dataIndex: "status", render: (value) => <Tag color={value === 1 ? "success" : "default"}>{value === 1 ? "启用" : "停用"}</Tag> },
                { title: "最近登录", dataIndex: "last_login_at", render: displayTime },
                { title: "操作", render: (_, user) => <Space>
                  {user.id === currentUserId ? "当前账户" : <>
                    <Button onClick={() => openEditor(user)}>重置密码</Button>
                    <Popconfirm title={user.status === 1 ? "停用此用户并撤销会话？" : "启用此用户？"} onConfirm={() => toggle(user)}>
                      <Button danger={user.status === 1}>{user.status === 1 ? "停用" : "启用"}</Button>
                    </Popconfirm>
                  </>}
                </Space> },
              ]}
            />,
          },
          {
            key: "audit", label: "操作审计", children: <Table<AuditEvent> rowKey="id" dataSource={audit} loading={loading} scroll={{ x: "max-content" }}
              columns={[
                { title: "时间", dataIndex: "create_time", render: displayTime },
                { title: "操作", dataIndex: "action" },
                { title: "操作人 ID", dataIndex: "actor_id", render: (value) => value ?? "—" },
                { title: "对象 ID", dataIndex: "target_id", render: (value) => value ?? "—" },
              ]}
            />,
          },
        ]} />
      <Modal title={editor === "new" ? "创建用户" : `重置密码 · ${editor?.username || editor?.mail || ""}`}
        open={editor !== null} onCancel={() => setEditor(null)} onOk={() => form.submit()} confirmLoading={saving} cancelButtonProps={{ disabled: saving }}>
        <Form<UserFields> form={form} layout="vertical" onFinish={save} preserve={false} initialValues={{ role: "user" }}
          disabled={saving} className="memory-stack">
          {saveError && <Alert type="error" showIcon message={saveError} />}
          {editor === "new" && <>
            <Form.Item name="username" label="用户名" rules={[{ required: true }, { pattern: /^[a-zA-Z][a-zA-Z0-9_]{2,63}$/, message: "以字母开头，3–64 位字母、数字或下划线" }]}><Input autoComplete="off" /></Form.Item>
            <Form.Item name="nickname" label="昵称"><Input maxLength={128} /></Form.Item>
            <Form.Item name="role" label="角色"><Select options={[{ value: "user", label: "成员" }, { value: "admin", label: "管理员" }]} /></Form.Item>
          </>}
          <Form.Item name="password" label={editor === "new" ? "初始密码" : "新密码"} rules={[{ required: true }, { min: 12 }]}
            extra={editor === "new" ? "至少 12 位，包含大写字母、小写字母和数字。" : "重置后该用户的所有会话将退出。"}>
            <Input.Password autoComplete="new-password" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
