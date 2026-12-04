import { useState } from "react";
import { Alert, Button, Modal, Radio } from "antd";
import type { AgentDraft } from "../api";
import { changedFields, conflictingFields, labelForField } from "./studio-draft";

function fieldValue(value: AgentDraft[keyof AgentDraft]) {
  if (value == null || value === "") return "未设置";
  if (typeof value === "boolean") return value ? "启用" : "停用";
  if (Array.isArray(value)) return value.length ? JSON.stringify(value, null, 2) : "未关联";
  return String(value);
}

export default function StudioConflict({ version, baseline, latest, draft, open, onClose, onApply }: {
  version: number;
  baseline: AgentDraft;
  latest: AgentDraft;
  draft: AgentDraft;
  open: boolean;
  onClose: () => void;
  onApply: (keep: (keyof AgentDraft)[]) => void;
}) {
  const [choices, setChoices] = useState<Partial<Record<keyof AgentDraft, "latest" | "draft">>>({});
  const serverChanges = changedFields(latest, baseline);
  const localChanges = changedFields(draft, baseline);
  const overlaps = conflictingFields(draft, baseline, latest);

  function apply() {
    onApply(localChanges.filter(field => !overlaps.includes(field) || choices[field] === "draft"));
  }

  return <Modal open={open} title={`核对已保存版本 v${version}`} width={680} onCancel={onClose}
    footer={<><Button onClick={onClose}>返回草稿</Button>
      <Button type="primary" disabled={overlaps.some(field => !choices[field])} onClick={apply}>合并到草稿</Button></>}>
    <p>合并会接收最新配置并保留草稿中互不冲突的改动。合并后可检查草稿，再单独保存。</p>
    {serverChanges.length === 0 && <Alert showIcon type="info" message="版本号已更新，表单字段无可见差异。固定绑定版本以服务端为准。" />}
    <div className="studio-conflicts">
      {serverChanges.map(field => <fieldset key={field} className="studio-conflict-field">
        <legend>{labelForField(field)}</legend>
        <div className="studio-conflict-values">
          <div><span>已保存</span><pre>{fieldValue(latest[field])}</pre></div>
          <div><span>{localChanges.includes(field) ? "我的草稿" : "原版本"}</span><pre>{fieldValue(draft[field])}</pre></div>
        </div>
        {overlaps.includes(field) && <Radio.Group aria-label={labelForField(field)} value={choices[field]}
          options={[{ value: "latest", label: "采用已保存值" }, { value: "draft", label: "保留草稿值" }]}
          onChange={event => setChoices(current => ({ ...current, [field]: event.target.value }))} />}
      </fieldset>)}
    </div>
  </Modal>;
}
