import { useState } from "react";
import { App as AntApp, Alert, Button, Input, Modal, Popconfirm, Select, Space, Tag, Tooltip, Upload } from "antd";
import { Download, FileArchive, Plus, RefreshCw, Search, Trash2, Upload as UploadIcon } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import { createSkillPackage, deleteSkill, downloadSkill, importSkillPackage, listSkills, type Skill, type SkillSaveResult } from "./api";
import { EnabledStatus, PageHeader, ResourceCard, ResourceCollection, ResourceEmpty } from "./components/ResourcePage";
import { useResourceQuery } from "./hooks/useResourceQuery";
import { useDirectoryParams } from "./hooks/useDirectoryParams";

export default function Skills({ userId }: { userId: number }) {
  const { message } = AntApp.useApp();
  const navigate = useNavigate();
  const { search } = useLocation();
  const { data: items, error, loading, loadedAt, refresh: reload } = useResourceQuery<Skill[]>(listSkills, []);
  const { params, page, update, changePage } = useDirectoryParams();
  const query = params.get("q") ?? "";
  const owner = params.get("scope");
  const scope = owner === "mine" || owner === "public" ? owner : "all";
  const group = params.get("group") ?? "all";
  const [formError, setFormError] = useState("");
  const [newOpen, setNewOpen] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [instructions, setInstructions] = useState("");
  const [busy, setBusy] = useState(false);
  function openCreate() {
    setNewOpen(true);
    setFormError("");
  }
  function resetFilters() {
    update({ q: undefined, scope: undefined, group: undefined, page: undefined });
  }
  function updateFilter(key: string, value: string) {
    update({ [key]: key === "q" || value !== "all" ? value : undefined, page: undefined });
  }
  function openWorkspace(id: number) {
    navigate(`/skills/${id}`, { state: { directorySearch: search } });
  }
  function openSaved(item: SkillSaveResult) {
    navigate(`/skills/${item.id}`, { state: { directorySearch: search, readiness: item.readiness } });
  }
  async function download(id?: number) {
    try { await downloadSkill(id); } catch (failure) { message.error(failure instanceof Error ? failure.message : "下载失败"); }
  }
  async function create() {
    if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(name) || !description.trim() || !instructions.trim()) {
      setFormError("请填写名称、适用场景和执行步骤。名称可使用小写字母、数字和连字符。");
      return;
    }
    setBusy(true); setFormError("");
    try { openSaved(await createSkillPackage(name, description.trim(), instructions.trim())); }
    catch (failure) { setFormError(failure instanceof Error ? failure.message : "创建失败"); }
    finally { setBusy(false); }
  }
  const filtered = items.filter((item) => `${item.name} ${item.description} ${item.category || ""}`.toLowerCase().includes(query.toLowerCase())
    && (scope === "all" || (scope === "mine" ? item.owner_id === userId : item.owner_id !== userId)) && (group === "all" || item.category === group));
  const groups = [...new Set(items.map((item) => item.category).filter((value): value is string => Boolean(value)))];
  const tags = (item: Skill) => <><Tag>{item.visibility === "public" ? "公开" : "私有"}</Tag><Tag color={item.current_version ? "blue" : "warning"}>{item.current_version ? `v${item.current_version}` : "待就绪"}</Tag>{item.current_version > 0 && <EnabledStatus enabled={item.enabled} />}</>;
  const actions = (item: Skill) => <Space size="small" wrap>
    <Button size="small" type="link" onClick={() => openWorkspace(item.id)}>{item.owner_id === userId ? "工作区" : "查看"}</Button>
    <Tooltip title={item.current_version ? "导出完整版本" : "保存可用版本后可导出"}><Button size="small" disabled={!item.current_version} type="text" icon={<Download size={16} />} aria-label="导出" onClick={() => void download(item.id)} /></Tooltip>
    {item.owner_id === userId && <Popconfirm title="删除 Skill？" description="删除后将无法继续使用此 Skill。" onConfirm={async () => { try { await deleteSkill(item.id); await reload(); } catch (failure) { message.error(failure instanceof Error ? failure.message : "删除失败"); } }}>
      <Button size="small" type="text" danger icon={<Trash2 size={16} />} aria-label="删除" />
    </Popconfirm>}
  </Space>;
  return <div className="skills-page resource-page">
    <PageHeader title="Skill" actions={<>
      <Button icon={<Download size={16} />} onClick={() => void download()}>下载模板</Button>
      <Button icon={<UploadIcon size={16} />} onClick={() => { setUploadOpen(true); setFormError(""); }}>导入 ZIP</Button>
      <Button type="primary" icon={<Plus size={16} />} onClick={openCreate}>新建 Skill</Button>
    </>} />
    <section className="resource-surface" aria-label="Skill 列表">
      <div className="resource-toolbar"><div className="resource-filters">
        <Input aria-label="搜索 Skill" placeholder="搜索名称、描述或分组" prefix={<Search size={16} />} allowClear value={query} onChange={(event) => updateFilter("q", event.target.value)} />
        <Select aria-label="Skill 归属" value={scope} onChange={value => updateFilter("scope", value)} options={[{ value: "all", label: "全部可见" }, { value: "mine", label: "我的 Skill" }, { value: "public", label: "他人公开" }]} />
        <Select aria-label="Skill 分组" value={group} onChange={value => updateFilter("group", value)} options={[{ value: "all", label: "全部分组" }, ...groups.map((value) => ({ value, label: value }))]} />
      </div><Space>{loadedAt && <span className="resource-count">{filtered.length} / {items.length} 个 Skill</span>}<Button icon={<RefreshCw size={16} />} loading={loading} aria-label="刷新" onClick={() => void reload()} /></Space></div>
      <ResourceCollection items={filtered} rowKey="id" loading={loading} loadedAt={loadedAt} error={error} onRetry={reload}
        clientPage={page} onClientPageChange={changePage} scrollX={900}
        empty={items.length
          ? <ResourceEmpty description="没有匹配的 Skill，请调整筛选条件"><Button onClick={resetFilters}>清除筛选</Button></ResourceEmpty>
          : <ResourceEmpty description="还没有 Skill"><Button onClick={openCreate}>创建第一个 Skill</Button></ResourceEmpty>}
        columns={[
          { title: "名称", dataIndex: "name", width: 220, ellipsis: true, render: (value: string, item: Skill) => <Button size="small" type="link" onClick={() => openWorkspace(item.id)}><FileArchive size={17} />{value}</Button> },
          { title: "描述", dataIndex: "description", ellipsis: { showTitle: false }, render: (value: string) => <Tooltip title={value} trigger={["hover", "focus"]} styles={{ root: { maxWidth: "min(480px, calc(100vw - 32px))" }, body: { maxHeight: "60vh", overflowY: "auto", whiteSpace: "pre-wrap", overflowWrap: "anywhere" } }}><span tabIndex={0} style={{ display: "block", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{value}</span></Tooltip> },
          { title: "分组", dataIndex: "category", width: 110, render: (value: string) => value || "—" },
          { title: "归属", width: 95, render: (_, item) => item.owner_id === userId ? "我的" : "他人公开" },
          { title: "状态", width: 210, render: (_: unknown, item: Skill) => tags(item) },
          { title: "操作", width: 180, fixed: "right", render: (_: unknown, item: Skill) => actions(item) },
        ]}
        renderCard={(item) => <ResourceCard icon={<FileArchive size={20} />} title={item.name} meta={`${item.owner_id === userId ? "我的" : "他人公开"} · ${item.category || "未分组"}`} description={item.description} tags={tags(item)} actions={actions(item)} />}
      />
    </section>
    <Modal title="新建 Skill" open={newOpen} onCancel={() => !busy && setNewOpen(false)} confirmLoading={busy} cancelText="取消" cancelButtonProps={{ disabled: busy }} okText="保存并使用" onOk={() => void create()}>
      {formError && <Alert type="error" showIcon message={formError} />}
      <label className="resource-field"><span>名称</span><Input aria-label="Skill 名称" maxLength={64} placeholder="例如：contract-review（合同审查）" value={name} onChange={(event) => setName(event.target.value)} /></label>
      <label className="resource-field"><span>适用场景</span><Input.TextArea aria-label="Skill 适用场景" placeholder="例如：审查合同条款，识别风险并生成审查报告" maxLength={1024} value={description} onChange={(event) => setDescription(event.target.value)} /></label>
      <label className="resource-field"><span>执行步骤</span><Input.TextArea aria-label="Skill 执行步骤" rows={6} maxLength={64 * 1024} placeholder="告诉 Agent 需要哪些输入、按什么步骤处理、最后交付什么。" value={instructions} onChange={(event) => setInstructions(event.target.value)} /></label>
    </Modal>
    <Modal title="导入 Skill 文件包" open={uploadOpen} onCancel={() => !busy && setUploadOpen(false)} footer={null}>
      <p>选择包含 SKILL.md 的 ZIP，最大 32 MiB。参考资料、脚本和资源会一并导入。就绪后可直接添加到 Agent。</p>
      {formError && <Alert type="error" showIcon message={formError} />}
      <Upload accept=".zip" showUploadList={false} disabled={busy} beforeUpload={(file) => {
        if (file.size > 32 * 1024 * 1024) { setFormError("ZIP 不可超过 32 MiB"); return false; }
        setBusy(true); void importSkillPackage(file).then(openSaved).catch((failure) => setFormError(failure instanceof Error ? failure.message : "导入失败")).finally(() => setBusy(false)); return false;
      }}><Button loading={busy} icon={<UploadIcon size={16} />}>选择 ZIP</Button></Upload>
    </Modal>
  </div>;
}
