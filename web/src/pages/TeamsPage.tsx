import {
  App as AntdApp,
  Button,
  Card,
  Divider,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Spin,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  BookOpen,
  Bot,
  Copy,
  Edit3,
  GitMerge,
  MessageSquarePlus,
  Plus,
  Rocket,
  Search,
  ShieldCheck,
  Sparkles,
  Trash2,
  UserPlus,
  UsersRound,
  Workflow,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";

import {
  ApiError,
  cloneAgentTeam,
  createAgentTeam,
  createTeamSession,
  deleteAgentTeam,
  fetchAgentTeams,
  request,
  updateAgentTeam,
  type AgentItem,
  type AgentTeamCreatePayload,
  type AgentTeamItem,
  type KbSummaryItem,
  type PaginatedResult,
  type RecruitMemberPayload,
  type SkillSummaryItem,
  type TeamCollaborationMode,
  type TeamMemberRoleKind,
} from "../api";

const { Paragraph, Text, Title } = Typography;

interface EditableMemberRow {
  agent_uid: string;
  role_title: string;
  role_kind: TeamMemberRoleKind;
  responsibility: string;
}

interface EditableRecruitRow {
  temp_id: string;
  name: string;
  role_title: string;
  role_kind: TeamMemberRoleKind;
  responsibility: string;
  system_prompt: string;
}

interface EditableSopRow {
  step_id: string;
  title: string;
  member_key: string; // existing agent_uid OR `recruit:<temp_id>`
  instruction: string;
  require_confirmation: boolean;
}

const MODE_META: Record<
  TeamCollaborationMode,
  { label: string; shortLabel: string; color: string; desc: string }
> = {
  coordinator: {
    label: "自由协调",
    shortLabel: "自由协调",
    color: "blue",
    desc: "由团队助理（Super Agent）按任务语义动态选择并委派成员并行或分步协作。",
  },
  pipeline: {
    label: "顺序接力 SOP",
    shortLabel: "顺序接力",
    color: "purple",
    desc: "按声明式阶段清单依次流转，上一步产物自动交接给下一步，可选插入人工确认断点。",
  },
  parallel_review: {
    label: "并行 + 质检审核",
    shortLabel: "并行质检",
    color: "gold",
    desc: "专家并行产出后，强制交由质检审核官（门下省）核验事实与口径，不通过可打回重做。",
  },
};

function getModeInfo(mode: string) {
  return MODE_META[(mode as TeamCollaborationMode) || "coordinator"] || MODE_META.coordinator;
}

export default function TeamsPage() {
  const navigate = useNavigate();
  const { message } = AntdApp.useApp();

  const [teams, setTeams] = useState<AgentTeamItem[]>([]);
  const [agents, setAgents] = useState<AgentItem[]>([]);
  const [kbs, setKbs] = useState<KbSummaryItem[]>([]);
  const [skills, setSkills] = useState<SkillSummaryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [modeFilter, setModeFilter] = useState<string>("all");
  const [searchText, setSearchText] = useState("");
  const [launchingUid, setLaunchingUid] = useState<string | null>(null);

  // Drawer state
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editingTeam, setEditingTeam] = useState<AgentTeamItem | null>(null);
  const [saving, setSaving] = useState(false);
  const [form] = Form.useForm();
  const [collabMode, setCollabMode] = useState<TeamCollaborationMode>("coordinator");
  const [memberRows, setMemberRows] = useState<EditableMemberRow[]>([]);
  const [recruitRows, setRecruitRows] = useState<EditableRecruitRow[]>([]);
  const [sopRows, setSopRows] = useState<EditableSopRow[]>([]);
  const [addExistingAgentUid, setAddExistingAgentUid] = useState<string | undefined>(undefined);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [teamsRes, agentsRes, kbsRes, skillsRes] = await Promise.allSettled([
        fetchAgentTeams({ page_size: 100 }),
        request<PaginatedResult<AgentItem>>("/api/v1/agents?page_size=100"),
        request<PaginatedResult<KbSummaryItem>>("/api/v1/knowledge-bases?page_size=100"),
        request<PaginatedResult<SkillSummaryItem>>("/api/v1/skills?page_size=100"),
      ]);
      if (teamsRes.status === "fulfilled") {
        setTeams(teamsRes.value.items || []);
      } else {
        message.error(teamsRes.reason instanceof ApiError ? teamsRes.reason.message : "加载智能体团队失败");
      }
      if (agentsRes.status === "fulfilled") {
        setAgents((agentsRes.value.items || []).filter((a) => a.is_enabled));
      }
      if (kbsRes.status === "fulfilled") {
        setKbs((kbsRes.value.items || []).filter((k) => k.is_enabled));
      }
      if (skillsRes.status === "fulfilled") {
        setSkills((skillsRes.value.items || []).filter((s) => s.is_enabled));
      }
    } finally {
      setLoading(false);
    }
  }, [message]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const filteredTeams = useMemo(() => {
    const q = searchText.trim().toLowerCase();
    return teams.filter((t) => {
      if (modeFilter !== "all" && t.collaboration_mode !== modeFilter) return false;
      if (!q) return true;
      return (
        t.name.toLowerCase().includes(q) ||
        (t.description || "").toLowerCase().includes(q) ||
        t.code.toLowerCase().includes(q) ||
        t.members.some((m) => m.name.toLowerCase().includes(q) || m.role_title.toLowerCase().includes(q))
      );
    });
  }, [teams, modeFilter, searchText]);

  const defaultCoordinatorUid = useMemo(() => {
    return agents.find((a) => a.is_default)?.agent_uid || agents[0]?.agent_uid;
  }, [agents]);

  const agentByUid = useMemo(() => {
    const map: Record<string, AgentItem> = {};
    for (const a of agents) map[a.agent_uid] = a;
    return map;
  }, [agents]);

  // Combined member options (existing + inline recruits) for SOP step & Reviewer pickers
  const selectableMemberOptions = useMemo(() => {
    const opts: Array<{ value: string; label: string }> = [];
    for (const m of memberRows) {
      const ag = agentByUid[m.agent_uid];
      const title = m.role_title.trim() || ag?.name || m.agent_uid;
      opts.push({
        value: m.agent_uid,
        label: `${title}${m.role_kind === "reviewer" ? "（质检官）" : ""}`,
      });
    }
    for (const r of recruitRows) {
      if (!r.name.trim()) continue;
      const title = r.role_title.trim() || r.name.trim();
      opts.push({
        value: `recruit:${r.temp_id}`,
        label: `${title}（新建专家${r.role_kind === "reviewer" ? " · 质检官" : ""}）`,
      });
    }
    return opts;
  }, [memberRows, recruitRows, agentByUid]);

  const openCreateDrawer = () => {
    setEditingTeam(null);
    setCollabMode("coordinator");
    setMemberRows([]);
    setRecruitRows([]);
    setSopRows([]);
    setAddExistingAgentUid(undefined);
    form.setFieldsValue({
      name: "",
      description: "",
      coordinator_agent_uid: defaultCoordinatorUid,
      visibility: "private",
      collaboration_mode: "coordinator",
      reviewer_key: undefined,
      max_review_rounds: 1,
      shared_kb_uids: [],
      shared_skill_uids: [],
      shared_instructions: "",
    });
    setDrawerOpen(true);
  };

  const openEditDrawer = (team: AgentTeamItem) => {
    setEditingTeam(team);
    const mode = (team.collaboration_mode as TeamCollaborationMode) || "coordinator";
    setCollabMode(mode);
    setMemberRows(
      (team.members || []).map((m) => ({
        agent_uid: m.agent_uid,
        role_title: m.role_title || m.name,
        role_kind: m.role_kind === "reviewer" ? "reviewer" : "specialist",
        responsibility: m.responsibility || "",
      })),
    );
    setRecruitRows([]);
    setSopRows(
      (team.sop_steps || []).map((s, idx) => ({
        step_id: s.step_id || `step_${idx + 1}`,
        title: s.title,
        member_key: s.agent_uid,
        instruction: s.instruction || "",
        require_confirmation: Boolean(s.require_confirmation),
      })),
    );
    setAddExistingAgentUid(undefined);
    form.setFieldsValue({
      name: team.name,
      description: team.description || "",
      coordinator_agent_uid: team.coordinator_agent_uid,
      visibility: team.visibility || "private",
      collaboration_mode: mode,
      reviewer_key: team.reviewer_agent_uid || undefined,
      max_review_rounds: team.max_review_rounds ?? 1,
      shared_kb_uids: team.shared_kb_uids || [],
      shared_skill_uids: team.shared_skill_uids || [],
      shared_instructions: team.shared_instructions || "",
    });
    setDrawerOpen(true);
  };

  const handleAddExistingMember = () => {
    if (!addExistingAgentUid) return;
    if (memberRows.some((m) => m.agent_uid === addExistingAgentUid)) {
      message.warning("该专家已在团队成员列表中");
      return;
    }
    const ag = agentByUid[addExistingAgentUid];
    if (!ag) return;
    setMemberRows((prev) => [
      ...prev,
      {
        agent_uid: ag.agent_uid,
        role_title: ag.name,
        role_kind: "specialist",
        responsibility: ag.description || "",
      },
    ]);
    setAddExistingAgentUid(undefined);
  };

  const handleAddRecruitMember = () => {
    setRecruitRows((prev) => [
      ...prev,
      {
        temp_id: `rec_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
        name: "",
        role_title: "",
        role_kind: "specialist",
        responsibility: "",
        system_prompt: "",
      },
    ]);
  };

  const handleAddSopStep = () => {
    const defaultMemberKey = selectableMemberOptions[sopRows.length]?.value || selectableMemberOptions[0]?.value || "";
    setSopRows((prev) => [
      ...prev,
      {
        step_id: `step_${prev.length + 1}`,
        title: `阶段 ${prev.length + 1}`,
        member_key: defaultMemberKey,
        instruction: "",
        require_confirmation: false,
      },
    ]);
  };

  const moveSopStep = (idx: number, delta: -1 | 1) => {
    setSopRows((prev) => {
      const target = idx + delta;
      if (target < 0 || target >= prev.length) return prev;
      const next = [...prev];
      const [item] = next.splice(idx, 1);
      next.splice(target, 0, item);
      return next;
    });
  };

  const handleSubmit = async () => {
    try {
      const values = await form.validateFields();
      const validRecruits: RecruitMemberPayload[] = recruitRows
        .filter((r) => r.name.trim())
        .map((r) => ({
          name: r.name.trim(),
          role_title: (r.role_title || r.name).trim(),
          role_kind: r.role_kind,
          responsibility: r.responsibility.trim(),
          description: r.responsibility.trim(),
          system_prompt: r.system_prompt.trim(),
        }));

      const recruitNameByTempId: Record<string, string> = {};
      for (const r of recruitRows) {
        if (r.name.trim()) {
          recruitNameByTempId[`recruit:${r.temp_id}`] = r.name.trim();
        }
      }

      const rawRevKey = values.reviewer_key as string | undefined;
      let reviewer_agent_uid: string | null = null;
      let reviewer_member_ref: string | null = null;
      if (rawRevKey) {
        if (rawRevKey.startsWith("recruit:")) {
          reviewer_member_ref = recruitNameByTempId[rawRevKey] || null;
        } else {
          reviewer_agent_uid = rawRevKey;
        }
      }

      const payload: AgentTeamCreatePayload = {
        name: String(values.name || "").trim(),
        description: String(values.description || "").trim(),
        coordinator_agent_uid: values.coordinator_agent_uid || defaultCoordinatorUid,
        visibility: values.visibility || "private",
        collaboration_mode: collabMode,
        members: memberRows.map((m, idx) => ({
          agent_uid: m.agent_uid,
          role_title: m.role_title.trim(),
          role_kind: m.role_kind,
          responsibility: m.responsibility.trim(),
          sort_order: idx,
        })),
        recruit_members: validRecruits,
        sop_steps:
          collabMode === "pipeline"
            ? sopRows
                .filter((s) => s.title.trim())
                .map((s, idx) => {
                  const isRec = s.member_key.startsWith("recruit:");
                  return {
                    step_id: `step_${idx + 1}`,
                    title: s.title.trim(),
                    agent_uid: isRec ? null : s.member_key || null,
                    member_ref: isRec ? recruitNameByTempId[s.member_key] || null : null,
                    instruction: s.instruction.trim(),
                    require_confirmation: Boolean(s.require_confirmation),
                  };
                })
            : [],
        reviewer_agent_uid,
        reviewer_member_ref,
        max_review_rounds: Number(values.max_review_rounds ?? 1),
        shared_kb_uids: values.shared_kb_uids || [],
        shared_skill_uids: values.shared_skill_uids || [],
        shared_instructions: String(values.shared_instructions || "").trim(),
      };

      setSaving(true);
      if (editingTeam) {
        await updateAgentTeam(editingTeam.team_uid, payload);
        message.success(`已更新智能体团队「${payload.name}」`);
      } else {
        const created = await createAgentTeam(payload);
        const recCount = created.recruited_agents?.length || 0;
        message.success(
          recCount > 0
            ? `已组建团队「${created.name}」并同步招募 ${recCount} 位新专家`
            : `已创建智能体团队「${created.name}」`,
        );
      }
      setDrawerOpen(false);
      await loadAll();
    } catch (err) {
      if (err && typeof err === "object" && "errorFields" in err) return;
      message.error(err instanceof ApiError ? err.message : "保存智能体团队失败");
    } finally {
      setSaving(false);
    }
  };

  const handleLaunchTeamChat = async (team: AgentTeamItem) => {
    setLaunchingUid(team.team_uid);
    try {
      const session = await createTeamSession(team.team_uid);
      navigate(`/chat?session=${encodeURIComponent(session.session_uid)}`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "启动团队协作会话失败");
    } finally {
      setLaunchingUid(null);
    }
  };

  const handleClone = async (team: AgentTeamItem) => {
    try {
      const cloned = await cloneAgentTeam(team.team_uid);
      message.success(`已克隆为个人团队「${cloned.name}」`);
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "克隆团队失败");
    }
  };

  const handleDelete = async (team: AgentTeamItem) => {
    try {
      await deleteAgentTeam(team.team_uid);
      message.success(`已删除团队「${team.name}」（底层专家 Agent 已保留）`);
      await loadAll();
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : "删除团队失败");
    }
  };

  const coordinatorOptions = useMemo(
    () =>
      agents.map((a) => ({
        value: a.agent_uid,
        label: a.is_default ? `${a.name}（全局默认协调助手）` : `${a.name} (${a.code})`,
      })),
    [agents],
  );

  const specialistPickerOptions = useMemo(() => {
    const coordUid = form.getFieldValue("coordinator_agent_uid") || defaultCoordinatorUid;
    return agents
      .filter((a) => !a.is_default && a.agent_uid !== coordUid)
      .map((a) => ({
        value: a.agent_uid,
        label: `${a.name} (${a.code})`,
      }));
  }, [agents, form, defaultCoordinatorUid]);

  return (
    <div className="yp-page-scroll">
      <div className="yp-page-container" style={{ maxWidth: 1200 }}>
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "flex-start",
            justifyContent: "space-between",
            gap: 16,
            marginBottom: 22,
          }}
        >
          <div>
            <div style={{ display: "inline-flex", alignItems: "center", gap: 10 }}>
              <UsersRound size={22} style={{ color: "var(--yp-color-brand)" }} />
              <Title level={3} style={{ margin: 0 }}>
                智能体团队
              </Title>
              <Tag color="blue" style={{ marginInlineStart: 2 }}>
                Agent Team
              </Tag>
            </div>
            <Paragraph type="secondary" style={{ margin: "6px 0 0", maxWidth: 720 }}>
              将多个专业 Agent 编组为有明确岗位分工、共享知识库与轻量 SOP 协作协议的专属 AI 团队——支持自由协调、顺序接力 SOP 与「门下省」并行质检审核，也支持在对话里一句话「招兵买马」一键建队。
            </Paragraph>
          </div>
          <Space wrap>
            <Button
              icon={<Sparkles size={15} />}
              onClick={() => navigate("/chat?new=1&recruit=1")}
            >
              对话招兵买马
            </Button>
            <Button type="primary" icon={<Plus size={15} />} onClick={openCreateDrawer}>
              新建团队
            </Button>
          </Space>
        </div>

        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            marginBottom: 20,
          }}
        >
          <Segmented
            value={modeFilter}
            onChange={(val) => setModeFilter(String(val))}
            options={[
              { label: `全部 (${teams.length})`, value: "all" },
              { label: "自由协调", value: "coordinator" },
              { label: "顺序接力 SOP", value: "pipeline" },
              { label: "并行 + 质检审核", value: "parallel_review" },
            ]}
          />
          <Input
            allowClear
            prefix={<Search size={14} style={{ color: "var(--yp-color-text-muted)" }} />}
            placeholder="搜索团队名称、职责或成员角色…"
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            style={{ width: 260 }}
          />
        </div>

        {loading ? (
          <div style={{ display: "flex", justifyContent: "center", padding: "72px 0" }}>
            <Spin size="large" />
          </div>
        ) : filteredTeams.length === 0 ? (
          <Card>
            <Empty
              description={searchText || modeFilter !== "all" ? "没有匹配的智能体团队" : "还没有智能体团队，试试新建或对话一键招兵买马"}
            >
              <Space>
                <Button icon={<Sparkles size={14} />} onClick={() => navigate("/chat?new=1&recruit=1")}>
                  对话招兵买马
                </Button>
                <Button type="primary" icon={<Plus size={14} />} onClick={openCreateDrawer}>
                  新建团队
                </Button>
              </Space>
            </Empty>
          </Card>
        ) : (
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(360px, 1fr))",
              gap: 16,
            }}
          >
            {filteredTeams.map((team) => {
              const modeInfo = getModeInfo(team.collaboration_mode);
              return (
                <Card
                  key={team.team_uid}
                  hoverable
                  styles={{
                    body: {
                      display: "flex",
                      flexDirection: "column",
                      gap: 14,
                      height: "100%",
                      padding: 20,
                    },
                  }}
                >
                  <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 10 }}>
                    <div style={{ minWidth: 0 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <Text strong style={{ fontSize: 16 }}>
                          {team.name}
                        </Text>
                        {team.is_builtin ? <Tag color="geekblue">开箱模板</Tag> : null}
                      </div>
                      <Space size={6} wrap style={{ marginTop: 6 }}>
                        <Tag color={modeInfo.color} style={{ margin: 0 }}>
                          {modeInfo.label}
                        </Tag>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          协调者：{team.coordinator_agent_name}
                        </Text>
                      </Space>
                    </div>
                  </div>

                  <Paragraph
                    type="secondary"
                    ellipsis={{ rows: 2 }}
                    style={{ margin: 0, fontSize: 13.5, lineHeight: 1.6 }}
                  >
                    {team.description || modeInfo.desc}
                  </Paragraph>

                  {/* Members roster */}
                  <div>
                    <div style={{ fontSize: 12, color: "var(--yp-color-text-muted)", marginBottom: 6 }}>
                      岗位成员（{team.members.length}）
                    </div>
                    <Space size={[6, 6]} wrap>
                      {team.members.length === 0 ? (
                        <Text type="secondary" style={{ fontSize: 12.5 }}>
                          尚未配置专属成员（将自动匹配平台可用专家）
                        </Text>
                      ) : (
                        team.members.map((m) => {
                          const isRev = m.role_kind === "reviewer" || m.agent_uid === team.reviewer_agent_uid;
                          return (
                            <Tooltip key={m.agent_uid} title={m.responsibility || m.name}>
                              <Tag
                                color={isRev ? "gold" : "default"}
                                style={{
                                  margin: 0,
                                  display: "inline-flex",
                                  alignItems: "center",
                                  gap: 4,
                                  padding: "2px 8px",
                                }}
                              >
                                {isRev ? <ShieldCheck size={12} /> : <Bot size={12} />}
                                <span>{m.role_title || m.name}</span>
                              </Tag>
                            </Tooltip>
                          );
                        })
                      )}
                    </Space>
                  </div>

                  {/* Lightweight SOP or Parallel Review visual strip */}
                  {team.collaboration_mode === "pipeline" && team.sop_steps.length > 0 ? (
                    <div
                      style={{
                        padding: "10px 12px",
                        borderRadius: 10,
                        background: "var(--yp-color-bg-subtle, rgba(127,127,127,0.06))",
                        border: "1px solid var(--yp-color-border-subtle, rgba(127,127,127,0.16))",
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 6,
                          fontSize: 11.5,
                          color: "var(--yp-color-text-muted)",
                          marginBottom: 6,
                        }}
                      >
                        <Workflow size={12} />
                        <span>顺序接力 SOP（{team.sop_steps.length} 阶段）</span>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 6, fontSize: 12 }}>
                        {team.sop_steps.map((s, idx) => (
                          <span
                            key={s.step_id || idx}
                            style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                          >
                            <Tag style={{ margin: 0 }} color={s.require_confirmation ? "orange" : "purple"}>
                              {idx + 1}. {s.title}
                              {s.require_confirmation ? " · 人工确认" : ""}
                            </Tag>
                            {idx < team.sop_steps.length - 1 ? <ArrowRight size={12} style={{ opacity: 0.55 }} /> : null}
                          </span>
                        ))}
                      </div>
                    </div>
                  ) : team.collaboration_mode === "parallel_review" ? (
                    <div
                      style={{
                        padding: "10px 12px",
                        borderRadius: 10,
                        background: "var(--yp-color-bg-subtle, rgba(127,127,127,0.06))",
                        border: "1px solid var(--yp-color-border-subtle, rgba(127,127,127,0.16))",
                        fontSize: 12,
                        display: "flex",
                        alignItems: "center",
                        gap: 8,
                        flexWrap: "wrap",
                      }}
                    >
                      <GitMerge size={13} style={{ color: "var(--yp-color-brand)" }} />
                      <span>专家并行产出</span>
                      <ArrowRight size={12} style={{ opacity: 0.55 }} />
                      <Tag color="gold" style={{ margin: 0 }}>
                        质检审核：{team.reviewer_agent_name || "待指定"}
                      </Tag>
                      <Text type="secondary" style={{ fontSize: 11.5 }}>
                        最多返工 {team.max_review_rounds} 轮
                      </Text>
                    </div>
                  ) : null}

                  {/* Shared assets summary */}
                  {team.shared_kbs.length > 0 || team.shared_skills.length > 0 ? (
                    <Space size={8} wrap style={{ fontSize: 12 }}>
                      {team.shared_kbs.length > 0 ? (
                        <Tag icon={<BookOpen size={11} />} style={{ margin: 0, display: "inline-flex", alignItems: "center", gap: 4 }}>
                          共享知识库 {team.shared_kbs.length}
                        </Tag>
                      ) : null}
                      {team.shared_skills.length > 0 ? (
                        <Tag icon={<Sparkles size={11} />} style={{ margin: 0, display: "inline-flex", alignItems: "center", gap: 4 }}>
                          共享技能 {team.shared_skills.length}
                        </Tag>
                      ) : null}
                    </Space>
                  ) : null}

                  {/* Footer Actions */}
                  <div
                    style={{
                      marginTop: "auto",
                      paddingTop: 10,
                      borderTop: "1px solid var(--yp-color-border-subtle, rgba(127,127,127,0.14))",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 8,
                    }}
                  >
                    <Button
                      type="primary"
                      size="small"
                      icon={<MessageSquarePlus size={14} />}
                      loading={launchingUid === team.team_uid}
                      onClick={() => void handleLaunchTeamChat(team)}
                    >
                      开始协作
                    </Button>
                    <Space size={4}>
                      <Tooltip title="发布为业务轻应用">
                        <Button
                          size="small"
                          type="text"
                          icon={<Rocket size={14} />}
                          onClick={() => navigate(`/apps?publish_team=${encodeURIComponent(team.team_uid)}`)}
                        />
                      </Tooltip>
                      <Tooltip title="克隆为可编辑的个人团队">
                        <Button size="small" type="text" icon={<Copy size={14} />} onClick={() => void handleClone(team)} />
                      </Tooltip>
                      {team.can_edit ? (
                        <>
                          <Tooltip title="编辑团队配置">
                            <Button size="small" type="text" icon={<Edit3 size={14} />} onClick={() => openEditDrawer(team)} />
                          </Tooltip>
                          <Popconfirm
                            title={`确认删除「${team.name}」？`}
                            description="仅删除团队编组，底层专家 Agent 将完整保留。"
                            okText="删除"
                            cancelText="取消"
                            okButtonProps={{ danger: true }}
                            onConfirm={() => void handleDelete(team)}
                          >
                            <Tooltip title="删除团队">
                              <Button size="small" type="text" danger icon={<Trash2 size={14} />} />
                            </Tooltip>
                          </Popconfirm>
                        </>
                      ) : null}
                    </Space>
                  </div>
                </Card>
              );
            })}
          </div>
        )}
      </div>

      {/* Create / Edit Team Drawer */}
      <Drawer
        title={editingTeam ? `编辑智能体团队 · ${editingTeam.name}` : "新建智能体团队"}
        width={680}
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        destroyOnHidden
        extra={
          <Space>
            <Button onClick={() => setDrawerOpen(false)}>取消</Button>
            <Button type="primary" loading={saving} onClick={() => void handleSubmit()}>
              {editingTeam ? "保存修改" : "创建团队"}
            </Button>
          </Space>
        }
      >
        <Form form={form} layout="vertical">
          <Form.Item
            name="name"
            label="团队名称"
            rules={[{ required: true, message: "请输入团队名称" }]}
          >
            <Input placeholder="例如：电商经营分析团队 / 技术方案评审团" maxLength={128} />
          </Form.Item>

          <Form.Item name="description" label="团队使命与适用场景">
            <Input.TextArea rows={2} placeholder="简要说明该团队擅长解决什么业务问题…" maxLength={512} />
          </Form.Item>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 180px", gap: 12 }}>
            <Form.Item name="coordinator_agent_uid" label="团队助理 / 协调者（唯一总入口）">
              <Select options={coordinatorOptions} placeholder="默认使用全局协调助手" />
            </Form.Item>
            <Form.Item name="visibility" label="可见范围">
              <Select
                options={[
                  { value: "private", label: "仅自己可见" },
                  { value: "workspace", label: "团队共享" },
                  { value: "public", label: "全员可见" },
                ]}
              />
            </Form.Item>
          </div>

          <Form.Item label="协作模式" name="collaboration_mode">
            <Segmented
              block
              value={collabMode}
              onChange={(val) => {
                const nextMode = val as TeamCollaborationMode;
                setCollabMode(nextMode);
                form.setFieldValue("collaboration_mode", nextMode);
              }}
              options={[
                { label: "自由协调", value: "coordinator" },
                { label: "顺序接力 SOP", value: "pipeline" },
                { label: "并行 + 质检审核", value: "parallel_review" },
              ]}
            />
          </Form.Item>
          <div style={{ fontSize: 12.5, color: "var(--yp-color-text-muted)", marginTop: -12, marginBottom: 16 }}>
            {MODE_META[collabMode].desc}
          </div>

          <Divider orientation="left" style={{ margin: "16px 0 12px" }}>
            岗位成员编组
          </Divider>

          <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
            <Select
              style={{ flex: 1 }}
              showSearch
              optionFilterProp="label"
              placeholder="从已有专家 Agent 中选择加入团队…"
              value={addExistingAgentUid}
              onChange={setAddExistingAgentUid}
              options={specialistPickerOptions}
            />
            <Button icon={<Plus size={14} />} onClick={handleAddExistingMember} disabled={!addExistingAgentUid}>
              添加成员
            </Button>
            <Button icon={<UserPlus size={14} />} onClick={handleAddRecruitMember}>
              招新专家
            </Button>
          </div>

          {memberRows.map((row, idx) => (
            <div
              key={row.agent_uid}
              style={{
                padding: 12,
                borderRadius: 10,
                border: "1px solid var(--yp-color-border-subtle, rgba(127,127,127,0.2))",
                marginBottom: 10,
              }}
            >
              <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 8 }}>
                <Tag color="blue" style={{ margin: 0 }}>
                  已有专家
                </Tag>
                <Input
                  size="small"
                  style={{ flex: 1 }}
                  value={row.role_title}
                  placeholder="岗位称呼"
                  onChange={(e) => {
                    const val = e.target.value;
                    setMemberRows((prev) => prev.map((m, i) => (i === idx ? { ...m, role_title: val } : m)));
                  }}
                />
                <Select
                  size="small"
                  style={{ width: 120 }}
                  value={row.role_kind}
                  onChange={(val: TeamMemberRoleKind) =>
                    setMemberRows((prev) => prev.map((m, i) => (i === idx ? { ...m, role_kind: val } : m)))
                  }
                  options={[
                    { value: "specialist", label: "专业执行" },
                    { value: "reviewer", label: "质检审核官" },
                  ]}
                />
                <Button
                  size="small"
                  type="text"
                  danger
                  icon={<Trash2 size={14} />}
                  onClick={() => setMemberRows((prev) => prev.filter((_, i) => i !== idx))}
                />
              </div>
              <Input
                size="small"
                value={row.responsibility}
                placeholder="在该团队中的具体职责与交付边界…"
                onChange={(e) => {
                  const val = e.target.value;
                  setMemberRows((prev) => prev.map((m, i) => (i === idx ? { ...m, responsibility: val } : m)));
                }}
              />
            </div>
          ))}

          {recruitRows.map((rec, idx) => (
            <div
              key={rec.temp_id}
              style={{
                padding: 12,
                borderRadius: 10,
                border: "1px dashed var(--yp-color-brand)",
                marginBottom: 10,
              }}
            >
              <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 8 }}>
                <Tag color="purple" style={{ margin: 0 }}>
                  同步新建专家
                </Tag>
                <Input
                  size="small"
                  style={{ flex: 1 }}
                  value={rec.name}
                  placeholder="新专家名称（如：竞品调研员）"
                  onChange={(e) => {
                    const val = e.target.value;
                    setRecruitRows((prev) =>
                      prev.map((r, i) => (i === idx ? { ...r, name: val, role_title: r.role_title || val } : r)),
                    );
                  }}
                />
                <Select
                  size="small"
                  style={{ width: 120 }}
                  value={rec.role_kind}
                  onChange={(val: TeamMemberRoleKind) =>
                    setRecruitRows((prev) => prev.map((r, i) => (i === idx ? { ...r, role_kind: val } : r)))
                  }
                  options={[
                    { value: "specialist", label: "专业执行" },
                    { value: "reviewer", label: "质检审核官" },
                  ]}
                />
                <Button
                  size="small"
                  type="text"
                  danger
                  icon={<Trash2 size={14} />}
                  onClick={() => setRecruitRows((prev) => prev.filter((_, i) => i !== idx))}
                />
              </div>
              <Input
                size="small"
                style={{ marginBottom: 6 }}
                value={rec.responsibility}
                placeholder="岗位职责（将同步用于专家简介与团队分工）"
                onChange={(e) => {
                  const val = e.target.value;
                  setRecruitRows((prev) => prev.map((r, i) => (i === idx ? { ...r, responsibility: val } : r)));
                }}
              />
              <Input.TextArea
                rows={2}
                size="small"
                value={rec.system_prompt}
                placeholder="可选：自定义专家系统提示词（留空则按职责自动生成）"
                onChange={(e) => {
                  const val = e.target.value;
                  setRecruitRows((prev) => prev.map((r, i) => (i === idx ? { ...r, system_prompt: val } : r)));
                }}
              />
            </div>
          ))}

          {collabMode === "pipeline" ? (
            <>
              <Divider orientation="left" style={{ margin: "16px 0 12px" }}>
                顺序接力 SOP 阶段（3~6 步为佳）
              </Divider>
              {sopRows.map((step, idx) => (
                <div
                  key={step.step_id}
                  style={{
                    padding: 12,
                    borderRadius: 10,
                    border: "1px solid var(--yp-color-border-subtle, rgba(127,127,127,0.2))",
                    marginBottom: 10,
                  }}
                >
                  <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 8 }}>
                    <Tag color="purple" style={{ margin: 0 }}>
                      第 {idx + 1} 步
                    </Tag>
                    <Input
                      size="small"
                      style={{ flex: 1 }}
                      value={step.title}
                      placeholder="阶段名称（如：指标核算）"
                      onChange={(e) => {
                        const val = e.target.value;
                        setSopRows((prev) => prev.map((s, i) => (i === idx ? { ...s, title: val } : s)));
                      }}
                    />
                    <Select
                      size="small"
                      style={{ width: 170 }}
                      value={step.member_key || undefined}
                      placeholder="选择执行成员"
                      options={selectableMemberOptions}
                      onChange={(val: string) =>
                        setSopRows((prev) => prev.map((s, i) => (i === idx ? { ...s, member_key: val } : s)))
                      }
                    />
                    <Button size="small" type="text" icon={<ArrowUp size={13} />} disabled={idx === 0} onClick={() => moveSopStep(idx, -1)} />
                    <Button
                      size="small"
                      type="text"
                      icon={<ArrowDown size={13} />}
                      disabled={idx === sopRows.length - 1}
                      onClick={() => moveSopStep(idx, 1)}
                    />
                    <Button
                      size="small"
                      type="text"
                      danger
                      icon={<Trash2 size={13} />}
                      onClick={() => setSopRows((prev) => prev.filter((_, i) => i !== idx))}
                    />
                  </div>
                  <Input
                    size="small"
                    value={step.instruction}
                    placeholder="本阶段输出要求与上下游衔接说明…"
                    style={{ marginBottom: 8 }}
                    onChange={(e) => {
                      const val = e.target.value;
                      setSopRows((prev) => prev.map((s, i) => (i === idx ? { ...s, instruction: val } : s)));
                    }}
                  />
                  <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }}>
                    <Switch
                      size="small"
                      checked={step.require_confirmation}
                      onChange={(checked) =>
                        setSopRows((prev) => prev.map((s, i) => (i === idx ? { ...s, require_confirmation: checked } : s)))
                      }
                    />
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      本阶段完成后暂停，通过 Ask User 请人类确认后再进入下一步
                    </Text>
                  </div>
                </div>
              ))}
              <Button block type="dashed" icon={<Plus size={14} />} onClick={handleAddSopStep} style={{ marginBottom: 8 }}>
                添加 SOP 阶段
              </Button>
            </>
          ) : null}

          {collabMode === "parallel_review" ? (
            <>
              <Divider orientation="left" style={{ margin: "16px 0 12px" }}>
                门下省质检审核配置
              </Divider>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 160px", gap: 12 }}>
                <Form.Item
                  name="reviewer_key"
                  label="质检审核官（留空自动取首位「质检审核官」成员）"
                >
                  <Select
                    allowClear
                    placeholder="选择团队中的质检审核官"
                    options={selectableMemberOptions}
                  />
                </Form.Item>
                <Form.Item name="max_review_rounds" label="最大打回重做轮数">
                  <InputNumber min={0} max={3} style={{ width: "100%" }} />
                </Form.Item>
              </div>
            </>
          ) : null}

          <Divider orientation="left" style={{ margin: "16px 0 12px" }}>
            团队共享资产与章程
          </Divider>

          <Form.Item name="shared_kb_uids" label="团队共享知识库（成员间自动共享检索，对话上下文仍硬隔离）">
            <Select
              mode="multiple"
              allowClear
              placeholder="选择团队共享知识库…"
              options={kbs.map((k) => ({ value: k.kb_uid, label: k.name }))}
            />
          </Form.Item>

          <Form.Item name="shared_skill_uids" label="团队共享技能 Skills">
            <Select
              mode="multiple"
              allowClear
              placeholder="选择团队共享技能包…"
              options={skills.map((s) => ({ value: s.skill_uid, label: s.name }))}
            />
          </Form.Item>

          <Form.Item name="shared_instructions" label="团队章程与统一交付规范">
            <Input.TextArea
              rows={3}
              placeholder="例如：所有数值必须标注统计口径与信源；长报告必须产出命名 Markdown / Word 产物并附高管摘要…"
              maxLength={12000}
            />
          </Form.Item>
        </Form>
      </Drawer>
    </div>
  );
}
