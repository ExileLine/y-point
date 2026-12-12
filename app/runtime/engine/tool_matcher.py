# @Time    : 2026-12-11 21:30:00
# @Author  : yangyuexiong
# @File    : tool_matcher.py

from typing import Any

from app.core.enums import ApprovalPolicy, ToolCallability, ToolExecutionType
from app.models.tools.tool_definition import ToolDefinition
from app.runtime.engine.mcp_matcher import _expand_bilingual_tokens, _extract_tokens, _overlap_terms

_CUSTOM_EXECUTION_TYPES = frozenset(
    {
        ToolExecutionType.HTTP_WEBHOOK,
        ToolExecutionType.PYTHON_SCRIPT,
        ToolExecutionType.SHELL_SCRIPT,
    }
)

_TOOL_BILINGUAL_SYNONYMS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("脚本", "运行", "执行", "python", "shell", "bash", "命令行"),
        ("script", "python", "shell", "bash", "run", "exec", "cli"),
    ),
    (
        ("端口", "网络", "连通", "健康", "检查", "探测", "运维", "监控"),
        ("port", "network", "health", "check", "ping", "probe", "ops", "monitor"),
    ),
    (
        ("统计", "计算", "汇总", "解析", "转换", "格式化", "csv", "json"),
        ("calc", "compute", "stats", "parse", "convert", "format", "csv", "json", "data"),
    ),
    (
        ("告警", "通知", "推送", "工单", "webhook", "接口"),
        ("alert", "notify", "webhook", "ticket", "api", "http"),
    ),
    (
        ("磁盘", "内存", "日志", "进程", "系统", "服务器"),
        ("disk", "memory", "log", "process", "system", "server", "host"),
    ),
)


def _expand_tool_tokens(user_message: str, direct_tokens: set[str]) -> set[str]:
    """合并通用双语扩展与自定义工具领域词元。"""
    expanded = set(_expand_bilingual_tokens(user_message, direct_tokens))
    if not user_message:
        return expanded
    lower_msg = user_message.lower()
    for triggers, synonyms in _TOOL_BILINGUAL_SYNONYMS:
        if any(t in lower_msg or t in direct_tokens for t in triggers):
            expanded.update(synonyms)
    return expanded - direct_tokens


def _resolve_tool_approval(
    *,
    approval_policy: str,
    binding_override: bool | None,
    default_requires_approval: bool,
    risk_level: str = "",
) -> bool:
    """按优先级判定自定义工具是否需要人工审批（遵循工具自身的 default_requires_approval 开关）。"""
    _ = risk_level
    if binding_override is not None:
        return binding_override
    if approval_policy == ApprovalPolicy.ALWAYS:
        return True
    if approval_policy == ApprovalPolicy.ON_RISKY_TOOLS:
        return bool(default_requires_approval)
    return False


def _tool_row_to_spec(
    row: ToolDefinition,
    *,
    approval_policy: str,
    match_source: str,
    match_score: float = 0.0,
    match_reasons: list[str] | None = None,
    binding_override: bool | None = None,
    parameter_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """将 ToolDefinition ORM 序列化为运行时快照条目。"""
    effective_approval = _resolve_tool_approval(
        approval_policy=approval_policy,
        binding_override=binding_override,
        default_requires_approval=bool(row.default_requires_approval),
        risk_level=row.risk_level,
    )
    return {
        "tool_uid": row.tool_uid,
        "code": row.code,
        "name": row.name,
        "description": row.description or "",
        "source_type": row.source_type,
        "execution_type": row.execution_type,
        "risk_level": row.risk_level,
        "default_requires_approval": bool(row.default_requires_approval),
        "effective_requires_approval": effective_approval,
        "timeout_seconds": int(row.timeout_seconds or 30),
        "input_schema_json": row.input_schema_json or {},
        "execution_config_json": row.execution_config_json or {},
        "parameter_overrides": dict(parameter_overrides or {}),
        "tags": list(row.tags_json or []),
        "match_source": match_source,
        "match_score": round(match_score, 2),
        "match_reasons": list(match_reasons or []),
    }


def resolve_tool_candidates_for_turn(
    *,
    user_message: str | None,
    agent_bound_specs: list[dict[str, Any]],
    pinned_user_uids: list[str] | None,
    all_enabled_tools: list[ToolDefinition],
    approval_policy: str = ApprovalPolicy.ON_RISKY_TOOLS,
    max_auto_tools: int = 3,
    min_auto_score: float = 2.0,
) -> dict[str, Any]:
    """计算本轮候选自定义工具集合（Layer 1）：Agent 绑定 + 用户手动勾选（必选）+ 按消息自动匹配（Top-K）。"""
    tool_by_uid = {
        row.tool_uid: row
        for row in all_enabled_tools
        if row.is_enabled
        and not row.is_builtin
        and row.execution_type in _CUSTOM_EXECUTION_TYPES
        and row.callability not in {ToolCallability.DISABLED, ToolCallability.MISCONFIGURED}
    }
    pinned_uid_set = {str(uid).strip() for uid in (pinned_user_uids or []) if str(uid).strip()}

    selected_tools: list[dict[str, Any]] = []
    seen_uids: set[str] = set()
    pinned_count = 0

    # 1. Agent 显式绑定的工具（必选进入候选池）
    for bound in agent_bound_specs:
        uid = str(bound.get("tool_uid") or "")
        if not uid or uid in seen_uids:
            continue
        seen_uids.add(uid)
        enriched = dict(bound)
        if uid in pinned_uid_set:
            enriched["match_source"] = "pinned_user"
            enriched["match_reasons"] = ["用户手动勾选（且为 Agent 绑定）"]
        else:
            enriched["match_source"] = "agent_bound"
            enriched["match_reasons"] = ["Agent 配置绑定"]
        enriched["match_score"] = 100.0
        selected_tools.append(enriched)
        pinned_count += 1

    # 2. 用户在对话框 "+" 手动勾选的工具（绕过 allow_auto_match，强制进入候选池）
    for uid in pinned_user_uids or []:
        clean_uid = str(uid).strip()
        if not clean_uid or clean_uid in seen_uids:
            continue
        row = tool_by_uid.get(clean_uid)
        if not row:
            continue
        seen_uids.add(clean_uid)
        selected_tools.append(
            _tool_row_to_spec(
                row,
                approval_policy=approval_policy,
                match_source="pinned_user",
                match_score=100.0,
                match_reasons=["用户对话手动勾选"],
            )
        )
        pinned_count += 1

    # 3. 剩余开启 allow_auto_match 的自定义工具按消息自动打分
    clean_msg = (user_message or "").strip()
    lower_msg = clean_msg.lower()
    direct_tokens = _extract_tokens(clean_msg)
    expanded_tokens = _expand_tool_tokens(clean_msg, direct_tokens)

    scored_candidates: list[tuple[float, ToolDefinition, list[str]]] = []
    skipped: list[dict[str, Any]] = []

    for row in tool_by_uid.values():
        if row.tool_uid in seen_uids:
            continue
        if not row.allow_auto_match:
            skipped.append({"tool_uid": row.tool_uid, "code": row.code, "name": row.name, "reason": "allow_auto_match=false"})
            continue
        if not clean_msg:
            skipped.append({"tool_uid": row.tool_uid, "code": row.code, "name": row.name, "reason": "空消息不触发自动匹配"})
            continue

        score = 0.0
        reasons: list[str] = []

        name_l = (row.name or "").strip().lower()
        code_l = (row.code or "").strip().lower()
        if name_l and len(name_l) >= 2 and name_l in lower_msg:
            score += 6.0
            reasons.append(f"点名工具「{row.name}」")
        if code_l and len(code_l) >= 2 and code_l in lower_msg:
            score += 6.0
            reasons.append(f"命中编码 {row.code}")

        tag_list = [str(t).strip() for t in (row.tags_json or []) if str(t).strip()]
        tag_hits = [t for t in tag_list if t.lower() in lower_msg]
        if tag_hits:
            score += min(6.0, len(tag_hits) * 3.0)
            reasons.append(f"命中标签: {', '.join(tag_hits[:3])}")

        schema_props = (row.input_schema_json or {}).get("properties") or {}
        schema_text = " ".join(
            f"{k} {v.get('description', '') if isinstance(v, dict) else ''}"
            for k, v in schema_props.items()
        )
        profile_text = f"{row.name} {row.code} {row.description or ''} {' '.join(tag_list)} {schema_text}"

        direct_overlap = _overlap_terms(direct_tokens, profile_text)
        if direct_overlap:
            score += min(5.0, len(direct_overlap) * 1.5)
            reasons.append(f"直接词元命中: {', '.join(direct_overlap[:4])}")

        expanded_overlap = _overlap_terms(expanded_tokens, profile_text)
        if expanded_overlap:
            score += min(3.0, len(expanded_overlap) * 0.8)
            reasons.append(f"语义扩展命中: {', '.join(expanded_overlap[:4])}")

        if score >= min_auto_score:
            scored_candidates.append((score, row, reasons))
        else:
            skipped.append(
                {
                    "tool_uid": row.tool_uid,
                    "code": row.code,
                    "name": row.name,
                    "reason": f"相关度得分 {round(score, 2)} 低于阈值 {min_auto_score}",
                }
            )

    scored_candidates.sort(key=lambda x: (-x[0], x[1].id))
    auto_matched_count = 0
    for score, row, reasons in scored_candidates[:max_auto_tools]:
        seen_uids.add(row.tool_uid)
        selected_tools.append(
            _tool_row_to_spec(
                row,
                approval_policy=approval_policy,
                match_source="auto_matched",
                match_score=score,
                match_reasons=reasons,
            )
        )
        auto_matched_count += 1

    for score, row, _reasons in scored_candidates[max_auto_tools:]:
        skipped.append(
            {
                "tool_uid": row.tool_uid,
                "code": row.code,
                "name": row.name,
                "reason": f"超出自动匹配上限 Top-{max_auto_tools}（得分 {round(score, 2)}）",
            }
        )

    tool_routing = {
        "pinned_count": pinned_count,
        "auto_matched_count": auto_matched_count,
        "total_enabled": len(tool_by_uid),
        "selected": [
            {
                "tool_uid": t["tool_uid"],
                "code": t["code"],
                "name": t["name"],
                "execution_type": t["execution_type"],
                "match_source": t.get("match_source", "agent_bound"),
                "match_score": t.get("match_score", 0.0),
                "match_reasons": t.get("match_reasons") or [],
                "requires_approval": bool(t.get("effective_requires_approval")),
            }
            for t in selected_tools
        ],
        "skipped": skipped,
    }
    return {
        "selected_tools": selected_tools,
        "tool_routing": tool_routing,
    }
