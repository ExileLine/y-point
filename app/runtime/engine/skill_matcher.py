# @Time    : 2026-12-11 18:16:40
# @Author  : yangyuexiong
# @File    : skill_matcher.py

from typing import Any

from app.core.enums import SkillLoadMode
from app.models.skills.skill_definition import SkillDefinition
from app.runtime.engine.mcp_matcher import (
    _expand_bilingual_tokens,
    _expand_synonym_table,
    _extract_tokens,
    _overlap_terms,
)

# 轻量技能领域中英同义扩展，提升中文任务描述对英文技能名称/说明的召回率
_SKILL_BILINGUAL_SYNONYMS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("审查", "代码审查", "评审", "规范", "重构", "检视"),
        ("review", "audit", "lint", "refactor", "standard", "code"),
    ),
    (
        ("慢查询", "索引", "执行计划", "数据库", "调优"),
        ("sql", "query", "index", "explain", "mysql", "postgres", "database", "audit"),
    ),
    (
        ("测试", "单测", "用例", "回归", "覆盖率"),
        ("test", "tdd", "pytest", "unit", "spec", "coverage"),
    ),
    (
        ("排查", "排障", "报错", "调试", "定位", "异常", "性能"),
        ("debug", "diagnose", "troubleshoot", "error", "trace", "profile"),
    ),
    (
        ("文档", "周报", "纪要", "方案", "写作", "总结"),
        ("doc", "docs", "markdown", "report", "summary", "writing"),
    ),
    (
        ("前端", "界面", "样式", "组件", "设计"),
        ("ui", "ux", "frontend", "react", "css", "design"),
    ),
    (
        ("表格", "工作簿", "报表", "统计表", "导出excel", "电子表格"),
        ("excel", "xlsx", "spreadsheet", "openpyxl", "pandas", "csv", "workbook"),
    ),
)


def _expand_skill_tokens(user_message: str, direct_tokens: set[str]) -> set[str]:
    """合并通用双语扩展与技能领域双向扩展词元。"""
    expanded = set(_expand_bilingual_tokens(user_message, direct_tokens))
    expanded.update(_expand_synonym_table(user_message, direct_tokens, _SKILL_BILINGUAL_SYNONYMS))
    return expanded - direct_tokens


def _skill_row_to_spec(
    row: SkillDefinition,
    *,
    load_mode: str,
    match_source: str,
    match_score: float = 0.0,
    match_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """将 SkillDefinition ORM 记录序列化为运行快照条目。"""
    return {
        "skill_uid": row.skill_uid,
        "code": row.code,
        "name": row.name,
        "load_mode": load_mode,
        "description": row.description or "",
        "instructions_markdown": row.instructions_markdown,
        "package_uri": getattr(row, "package_uri", None),
        "package_manifest": list(getattr(row, "package_manifest_json", None) or []),
        "scripts_require_approval": bool(getattr(row, "scripts_require_approval", True)),
        "tags": list(row.tags_json or []),
        "match_source": match_source,
        "match_score": round(match_score, 2),
        "match_reasons": list(match_reasons or []),
    }


def resolve_skill_candidates_for_turn(
    *,
    user_message: str | None,
    agent_bound_specs: list[dict[str, Any]],
    pinned_user_uids: list[str] | None,
    all_enabled_skills: list[SkillDefinition],
    max_auto_skills: int = 2,
    min_auto_score: float = 2.0,
) -> dict[str, Any]:
    """计算本轮候选技能集合（Layer 1）：Agent 绑定 + 用户手动勾选（必选）+ 按消息自动匹配（Top-K 按需加载）。"""
    skill_by_uid = {row.skill_uid: row for row in all_enabled_skills}
    pinned_uid_set = {str(uid).strip() for uid in (pinned_user_uids or []) if str(uid).strip()}

    selected_skills: list[dict[str, Any]] = []
    seen_uids: set[str] = set()
    pinned_count = 0

    # 1. Agent 显式绑定的技能（必选进入候选池；若同时被用户手动勾选则升级为 always_inject）
    for bound in agent_bound_specs:
        uid = str(bound.get("skill_uid") or "")
        if not uid or uid in seen_uids:
            continue
        seen_uids.add(uid)
        enriched = dict(bound)
        if uid in pinned_uid_set:
            enriched["load_mode"] = SkillLoadMode.ALWAYS_INJECT
            enriched["match_source"] = "pinned_user"
            enriched["match_reasons"] = ["用户手动勾选（且为 Agent 绑定）"]
        else:
            enriched["match_source"] = "agent_bound"
            enriched["match_reasons"] = ["Agent 配置绑定"]
        enriched["match_score"] = 100.0
        selected_skills.append(enriched)
        pinned_count += 1

    # 2. 用户在对话框 "+" 手动勾选的技能（必选进入候选池，绕过 allow_auto_match，常驻注入）
    for uid in pinned_user_uids or []:
        if uid in seen_uids:
            continue
        row = skill_by_uid.get(uid)
        if not row:
            continue
        seen_uids.add(uid)
        selected_skills.append(
            _skill_row_to_spec(
                row,
                load_mode=SkillLoadMode.ALWAYS_INJECT,
                match_source="pinned_user",
                match_score=100.0,
                match_reasons=["用户手动勾选"],
            )
        )
        pinned_count += 1

    # 3. 按用户消息内容自动匹配剩余启用、非空且允许自动匹配的技能（按需加载 on_demand）
    clean_msg = (user_message or "").strip()
    direct_tokens = _extract_tokens(clean_msg)
    expanded_tokens = _expand_skill_tokens(clean_msg, direct_tokens)

    auto_candidates: list[tuple[float, SkillDefinition, list[str]]] = []
    for row in all_enabled_skills:
        if row.skill_uid in seen_uids:
            continue
        if not row.allow_auto_match:
            continue
        if not (row.instructions_markdown or "").strip():
            continue
        if not direct_tokens and not expanded_tokens:
            continue

        score = 0.0
        reasons: list[str] = []

        name_target = f"{row.name} {row.code}"
        name_hits = _overlap_terms(direct_tokens, name_target)
        if name_hits:
            score += 5.0 * min(len(name_hits), 4)
            reasons.append(f"名称命中: {'/'.join(name_hits[:3])}")
        else:
            name_exp = _overlap_terms(expanded_tokens, name_target)
            if name_exp:
                score += 2.5 * min(len(name_exp), 2)
                reasons.append(f"语义命中名称: {'/'.join(name_exp[:3])}")

        tags_blob = " ".join(str(t) for t in (row.tags_json or []) if t)
        if tags_blob:
            tag_hits = _overlap_terms(direct_tokens, tags_blob)
            if tag_hits:
                score += 4.0 * min(len(tag_hits), 3)
                reasons.append(f"标签命中: {'/'.join(tag_hits[:3])}")
            else:
                tag_exp = _overlap_terms(expanded_tokens, tags_blob)
                if tag_exp:
                    score += 2.0 * min(len(tag_exp), 2)
                    reasons.append(f"语义命中标签: {'/'.join(tag_exp[:3])}")

        desc_target = row.description or ""
        desc_direct = _overlap_terms(direct_tokens, desc_target)
        if desc_direct:
            score += 3.0 * min(len(desc_direct), 4)
            reasons.append(f"说明命中: {'/'.join(desc_direct[:3])}")
        desc_exp = _overlap_terms(expanded_tokens, desc_target)
        if desc_exp:
            score += 1.5 * min(len(desc_exp), 3)
            reasons.append(f"语义命中说明: {'/'.join(desc_exp[:3])}")

        if score >= min_auto_score:
            auto_candidates.append((score, row, reasons))

    auto_candidates.sort(key=lambda item: (-item[0], item[1].name))
    chosen_auto = auto_candidates[:max_auto_skills]
    for score, row, reasons in chosen_auto:
        seen_uids.add(row.skill_uid)
        selected_skills.append(
            _skill_row_to_spec(
                row,
                load_mode=SkillLoadMode.ON_DEMAND,
                match_source="auto_matched",
                match_score=score,
                match_reasons=reasons,
            )
        )

    skipped_count = max(0, len(all_enabled_skills) - len(selected_skills))
    routing_meta = {
        "strategy": "pinned_plus_auto_match",
        "total_enabled": len(all_enabled_skills),
        "pinned_count": pinned_count,
        "auto_matched_count": len(chosen_auto),
        "skipped_count": skipped_count,
        "items": [
            {
                "skill_uid": s["skill_uid"],
                "code": s["code"],
                "name": s["name"],
                "load_mode": s.get("load_mode", SkillLoadMode.ON_DEMAND),
                "match_source": s.get("match_source", "agent_bound"),
                "match_score": s.get("match_score", 0.0),
                "match_reasons": s.get("match_reasons") or [],
            }
            for s in selected_skills
        ],
    }

    return {
        "selected_skills": selected_skills,
        "skill_routing": routing_meta,
    }
