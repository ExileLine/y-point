import { useEffect, useState } from "react";
import { Alert, Button, Checkbox, Modal, Select, Space } from "antd";
import { SlidersHorizontal } from "lucide-react";
import { getAgUiCapabilities, listMcpConnectionCatalog, request, type RunCapabilitySelection, type Skill } from "../api";

type Props = {
  agentId: number;
  value: RunCapabilitySelection;
  disabled?: boolean;
  onChange: (value: RunCapabilitySelection) => void;
};
type Option = { value: number; label: string };

export default function RunCapabilityPicker({ agentId, value, disabled, onChange }: Props) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<RunCapabilitySelection>({});
  const [query, setQuery] = useState("");
  const [skills, setSkills] = useState<Option[]>([]);
  const [skillLabels, setSkillLabels] = useState<Record<number, string>>({});
  const [connections, setConnections] = useState<Option[]>([]);
  const [loading, setLoading] = useState(false);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState("");
  const [searchError, setSearchError] = useState("");

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setLoading(true);
    setError("");
    void Promise.all([
      getAgUiCapabilities(agentId, controller.signal),
      listMcpConnectionCatalog(),
    ]).then(([capabilities, catalog]) => {
      if (controller.signal.aborted) return;
      const scope = capabilities.custom?.yPoint;
      if (!scope?.capabilitySelection) {
        setError("当前智能体暂未开放按轮选择");
        return;
      }
      setConnections(catalog
        .filter(item => item.enabled && (scope.boundMcpConnectionIds == null || scope.boundMcpConnectionIds.includes(item.id))
          && item.tools.some(tool => tool.callability.status !== "blocked"))
        .map(item => ({ value: item.id, label: item.name })));
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "读取本轮能力失败");
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [agentId, open]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setSearching(true);
    setSearchError("");
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({ agent_id: String(agentId), limit: "20", q: query });
      void request<Skill[]>(`/skills?${params}`, { signal: controller.signal }).then(items => {
        const options = items.map(item => ({ value: item.id, label: item.name }));
        setSkills(options);
        setSkillLabels(current => ({ ...current, ...Object.fromEntries(options.map(item => [item.value, item.label])) }));
      }).catch((failure: unknown) => {
        if (!controller.signal.aborted) setSearchError(failure instanceof Error ? failure.message : "搜索 Skill 失败");
      }).finally(() => {
        if (!controller.signal.aborted) setSearching(false);
      });
    }, 200);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [agentId, open, query]);

  const chosenSkills = draft.skill_ids ?? [];
  const chosenConnections = draft.mcp_connection_ids ?? [];
  const skillOptions = [...skills, ...chosenSkills.filter(id => !skills.some(item => item.value === id))
    .map(id => ({ value: id, label: skillLabels[id] ?? `Skill #${id}` }))];
  const selectedCount = (value.skill_ids?.length ?? 0) + (value.mcp_connection_ids?.length ?? 0);
  const customized = value.skill_ids !== undefined || value.mcp_connection_ids !== undefined;

  return <>
    <Button size="small" icon={<SlidersHorizontal size={15} />} disabled={disabled} onClick={() => {
      setDraft(value);
      setQuery("");
      setOpen(true);
    }}>{customized ? `本轮能力 · ${selectedCount} 项` : "本轮能力"}</Button>
    <Modal title="本轮能力" open={open} onCancel={() => setOpen(false)} okText="应用到本轮" cancelText="取消"
      okButtonProps={{ disabled: loading || Boolean(error) || disabled }}
      onOk={() => { onChange(draft); setOpen(false); }}>
      <Space direction="vertical" className="run-capability-fields">
        {error && <Alert type="error" showIcon message={error} />}
        <Checkbox checked={draft.skill_ids !== undefined} onChange={event => {
          setDraft(current => ({ ...current, skill_ids: event.target.checked ? [] : undefined }));
        }}>指定本轮 Skill</Checkbox>
        {draft.skill_ids !== undefined && <>
          {searchError && <Alert type="error" showIcon message={searchError} />}
          <Select mode="multiple" aria-label="本轮 Skill" showSearch filterOption={false} onSearch={setQuery}
            loading={searching} value={chosenSkills} options={skillOptions} placeholder="搜索 Skill 名称或用途，留空则清空"
            onChange={ids => setDraft(current => ({ ...current, skill_ids: ids }))} />
        </>}
        <Checkbox checked={draft.mcp_connection_ids !== undefined} onChange={event => {
          setDraft(current => ({ ...current, mcp_connection_ids: event.target.checked ? [] : undefined }));
        }}>指定本轮 MCP 连接</Checkbox>
        {draft.mcp_connection_ids !== undefined && <Select mode="multiple" aria-label="本轮 MCP 连接" showSearch
          optionFilterProp="label" loading={loading} value={chosenConnections} options={connections} placeholder="选择连接，留空则清空"
          onChange={ids => setDraft(current => ({ ...current, mcp_connection_ids: ids }))} />}
      </Space>
    </Modal>
  </>;
}
