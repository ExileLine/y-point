import { useEffect, useState } from "react";
import { App as AntApp, Alert, Button, Form, Input, Modal, Popconfirm, Select, Space, Tabs, Tag } from "antd";
import {
  createUser, listAuditEvents, listUsers, resetUserPassword, setUserStatus,
  type AuditPage, type AuditResourceType, type ManagedUser,
} from "./api";
import { UserRound, ListChecks } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { PageHeader, ResourceCard, ResourceCollection, ResourceEmpty } from "./components/ResourcePage";
import { newPasswordRules } from "./components/password-rules";

type UserFields = Parameters<typeof createUser>[0];

const auditResources: Record<AuditResourceType, string> = {
  approval: "审批",
  auth_session: "登录会话",
  workflow: "Workflow",
  workspace_turn: "工作区轮次",
};

function displayTime(value: string | null) {
  return value ? new Date(value).toLocaleString() : "—";
}

export default function Users({ currentUserId }: { currentUserId: number }) {
  const { message } = AntApp.useApp();
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "audit" ? "audit" : "users";
  const requestedPage = Number(params.get("page"));
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1;
  const requestedBefore = Number(params.get("auditBefore"));
  const auditBefore = Number.isSafeInteger(requestedBefore) && requestedBefore > 0 ? requestedBefore : null;
  const auditResource = params.get("auditResource") || "";
  const auditRequest = params.get("auditRequest") || "";
  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [total, setTotal] = useState(0);
  const [audit, setAudit] = useState<AuditPage>({ items: [], next_before_id: null });
  const [revision, refresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [editor, setEditor] = useState<"new" | ManagedUser | null>(null);
  const [saving, setSaving] = useState(false);
  const [updating, setUpdating] = useState<number>();
  const [saveError, setSaveError] = useState("");
  const [form] = Form.useForm<UserFields>();

  useEffect(() => {
    let current = true;
    setError("");
    setLoading(true);
    const result = tab === "users"
      ? listUsers(page).then((data) => { if (current) { setUsers(data.items); setTotal(data.total); } })
      : listAuditEvents(auditBefore, auditResource, auditRequest).then((data) => { if (current) setAudit(data); });
    result
      .catch((failure: unknown) => { if (current) setError(failure instanceof Error ? failure.message : "加载失败"); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [tab, page, auditBefore, auditResource, auditRequest, revision]);

  function setAuditParam(name: "auditResource" | "auditRequest" | "auditBefore", value: string) {
    const next = new URLSearchParams(params);
    next.delete("auditBefore");
    if (value) next.set(name, value);
    else next.delete(name);
    setParams(next);
  }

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
    setUpdating(user.id);
    try {
      await setUserStatus(user.id, user.status === 1 ? 0 : 1);
      refresh((value) => value + 1);
      message.success(user.status === 1 ? "用户已停用" : "用户已启用");
    } catch (failure) {
      message.error(failure instanceof Error ? failure.message : "更新失败");
    } finally {
      setUpdating(undefined);
    }
  }

  const username = (user: ManagedUser) => user.username || user.mail || `#${user.id}`;
  const role = (user: ManagedUser) => user.role === "admin" ? "管理员" : "成员";
  const status = (user: ManagedUser) => <Tag color={user.status === 1 ? "success" : "default"}>{user.status === 1 ? "启用" : "停用"}</Tag>;
  const retry = () => refresh(value => value + 1);
  function actions(user: ManagedUser) {
    if (user.id === currentUserId) return <span>当前账户</span>;
    return <Space wrap>
      <Button onClick={() => openEditor(user)}>重置密码</Button>
      <Popconfirm title={user.status === 1 ? "停用此用户并撤销会话？" : "启用此用户？"} onConfirm={() => toggle(user)}>
        <Button danger={user.status === 1} disabled={updating !== undefined} loading={updating === user.id}>
          {user.status === 1 ? "停用" : "启用"}
        </Button>
      </Popconfirm>
    </Space>;
  }

  return (
    <div className="resource-page">
      <PageHeader title="用户与审计" actions={tab === "users"
        ? <Button type="primary" onClick={() => openEditor("new")}>创建用户</Button>
        : <Button loading={loading} onClick={retry}>刷新</Button>} />
      <section className="resource-surface" aria-label="用户与审计">
        <Tabs activeKey={tab} onChange={key => {
          const next = new URLSearchParams(params);
          if (key === "audit") next.set("tab", "audit");
          else next.delete("tab");
          setParams(next);
        }} items={[{ key: "users", label: "用户" }, { key: "audit", label: "操作审计" }]} />
        {tab === "users" ? <ResourceCollection items={error ? [] : users} rowKey="id" loading={loading} error={error} onRetry={retry}
          empty={<ResourceEmpty description="暂无用户记录" />}
          serverPagination={total ? { current: page, total, pageSize: 20, onChange: value => setParams(value > 1 ? { page: String(value) } : {}) } : undefined}
          columns={[
            { title: "用户名", render: (_, user) => username(user) },
            { title: "昵称", dataIndex: "nickname", render: value => value || "—" },
            { title: "角色", render: (_, user) => role(user) },
            { title: "状态", render: (_, user) => status(user) },
            { title: "最近登录", dataIndex: "last_login_at", render: displayTime },
            { title: "操作", render: (_, user) => actions(user) },
          ]}
          renderCard={user => <ResourceCard icon={<UserRound size={18} />} title={username(user)}
            meta={<>{user.nickname && <div>昵称 {user.nickname}</div>}<div>最近登录 {displayTime(user.last_login_at)}</div></>}
            tags={<><Tag>{role(user)}</Tag>{status(user)}</>}
            actions={actions(user)} />}
        /> : <>
          <Space wrap>
            <Select aria-label="资源类型" placeholder="资源类型" allowClear value={auditResource || undefined}
              options={Object.entries(auditResources).map(([value, label]) => ({ value, label }))}
              onChange={value => setAuditParam("auditResource", value ?? "")} />
            <Input.Search key={auditRequest} aria-label="请求 ID" placeholder="按请求 ID 查询" allowClear maxLength={64}
              defaultValue={auditRequest} onSearch={value => setAuditParam("auditRequest", value.trim())} />
          </Space>
          <ResourceCollection items={error ? [] : audit.items} rowKey="id" loading={loading} error={error} onRetry={retry} paginateLocally={false}
          empty={<ResourceEmpty description="暂无操作审计记录" />}
          columns={[
            { title: "时间", dataIndex: "create_time", render: displayTime },
            { title: "操作", dataIndex: "action" },
            { title: "操作人 ID", dataIndex: "actor_id", render: value => value ?? "—" },
            { title: "对象 ID", dataIndex: "target_id", render: value => value ?? "—" },
            { title: "资源", render: (_, item) => item.resource_type ? `${auditResources[item.resource_type]} · ${item.resource_id ?? "—"}` : "—" },
            { title: "请求 ID", dataIndex: "request_id", render: value => value ?? "—" },
            { title: "来源 IP", dataIndex: "ip", render: value => value ?? "—" },
          ]}
          renderCard={item => <ResourceCard icon={<ListChecks size={18} />} title={item.action}
            tags={<><Tag>操作人 #{item.actor_id ?? "—"}</Tag><Tag>对象 #{item.target_id ?? "—"}</Tag></>}
            meta={<>
              <div>{displayTime(item.create_time)}</div>
              {item.resource_type && <div>{auditResources[item.resource_type]} · {item.resource_id}</div>}
              {item.request_id && <div>请求 ID {item.request_id}</div>}
              {item.ip && <div>来源 IP {item.ip}</div>}
            </>} />}
          />
          {(auditBefore !== null || audit.next_before_id !== null) && <Space wrap>
            <Button disabled={loading || auditBefore === null} onClick={() => setAuditParam("auditBefore", "")}>返回最新</Button>
            <Button disabled={loading || Boolean(error) || audit.next_before_id === null}
              onClick={() => setAuditParam("auditBefore", String(audit.next_before_id))}>查看更早记录</Button>
          </Space>}
        </>}
      </section>
      <Modal title={editor === "new" ? "创建用户" : `重置密码 · ${editor?.username || editor?.mail || ""}`}
        open={editor !== null} onCancel={() => { if (!saving) setEditor(null); }} onOk={() => form.submit()} confirmLoading={saving}
        closable={!saving} maskClosable={!saving} keyboard={!saving} cancelButtonProps={{ disabled: saving }}>
        <Form<UserFields> form={form} layout="vertical" onFinish={save} preserve={false} initialValues={{ role: "user" }}
          disabled={saving}>
          {saveError && <Alert type="error" showIcon message={saveError} />}
          {editor === "new" && <>
            <Form.Item name="username" label="用户名" rules={[{ required: true }, { pattern: /^[a-zA-Z][a-zA-Z0-9_]{2,63}$/, message: "以字母开头，3–64 位字母、数字或下划线" }]}><Input autoComplete="off" /></Form.Item>
            <Form.Item name="nickname" label="昵称"><Input maxLength={128} /></Form.Item>
            <Form.Item name="role" label="角色"><Select options={[{ value: "user", label: "成员" }, { value: "admin", label: "管理员" }]} /></Form.Item>
          </>}
          <Form.Item name="password" label={editor === "new" ? "初始密码" : "新密码"} rules={newPasswordRules}
            extra={editor === "new" ? "至少 12 位，包含大写字母、小写字母和数字。" : "重置后该用户的所有会话将退出。"}>
            <Input.Password autoComplete="new-password" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
