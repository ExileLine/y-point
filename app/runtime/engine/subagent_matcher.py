# @Time    : 2026-12-10 17:05:00
# @Author  : yangyuexiong
# @File    : subagent_matcher.py

import re
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import SubagentExecutionMode
from app.core.permissions import is_platform_admin
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.knowledge.agent_kb_binding import AgentKbBinding
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.skills.agent_skill_binding import AgentSkillBinding
from app.models.skills.skill_definition import SkillDefinition
from app.models.tools.agent_tool_binding import AgentToolBinding
from app.models.tools.tool_definition import ToolDefinition

_EN_TOKEN_RE = re.compile(r"[a-z0-9_+#.-]{2,}")
_ZH_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

_STOP_WORDS = {
    "请帮我",
    "帮我",
    "一下",
    "一个",
    "可以",
    "需要",
    "怎么",
    "如何",
    "什么",
    "进行",
    "完成",
    "输出",
    "给我",
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
}


def _extract_tokens(text: str) -> set[str]:
    """提取中英文混合检索词元（英文词元 + 中文 2-gram/3-gram）。"""
    if not text:
        return set()
    lower = text.lower()
    tokens: set[str] = set()
    for word in _EN_TOKEN_RE.findall(lower):
        if word not in _STOP_WORDS:
            tokens.add(word)
    for block in _ZH_BLOCK_RE.findall(text):
        length = len(block)
        for n in (2, 3):
            if length < n:
                continue
            for idx in range(length - n + 1):
                gram = block[idx : idx + n]
                if gram not in _STOP_WORDS:
                    tokens.add(gram)
    return tokens


def _overlap_terms(query_tokens: set[str], target_text: str) -> list[str]:
    """计算查询词元与目标文本的命中共现词。"""
    if not query_tokens or not target_text:
        return []
    target_tokens = _extract_tokens(target_text)
    lower_target = target_text.lower()
    hits = [tok for tok in query_tokens if tok in target_tokens or tok in lower_target]
    return sorted(set(hits))


async def load_available_subagents(
    db: AsyncSession,
    *,
    exclude_agent_uids: set[str] | None = None,
    actor: Admin | None = None,
) -> list[dict[str, Any]]:
    """查询当前用户可见的所有已启用非默认业务 Agent，并汇总其能力画像（标签、简介、工具、技能、知识库）。"""
    excluded = exclude_agent_uids or set()
    stmt = (
        select(AgentProfile)
        .where(
            AgentProfile.is_deleted == 0,
            AgentProfile.is_enabled.is_(True),
            AgentProfile.is_default.is_(False),
        )
        .order_by(AgentProfile.id.asc())
    )
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(
            or_(
                AgentProfile.owner_id == actor.id,
                AgentProfile.visibility.in_(["workspace", "public"]),
            )
        )
    rows = (await db.execute(stmt)).scalars().all()
    candidates: list[dict[str, Any]] = []

    for row in rows:
        if row.agent_uid in excluded:
            continue

        tool_uids = (
            await db.execute(
                select(AgentToolBinding.tool_uid).where(
                    AgentToolBinding.agent_uid == row.agent_uid,
                    AgentToolBinding.is_enabled.is_(True),
                )
            )
        ).scalars().all()
        tool_names: list[str] = []
        if tool_uids:
            tools = (
                await db.execute(
                    select(ToolDefinition).where(
                        ToolDefinition.tool_uid.in_(tool_uids),
                        ToolDefinition.is_enabled.is_(True),
                        ToolDefinition.is_deleted == 0,
                    )
                )
            ).scalars().all()
            tool_names = [f"{t.name}({t.code})" for t in tools]

        skill_uids = (
            await db.execute(
                select(AgentSkillBinding.skill_uid).where(
                    AgentSkillBinding.agent_uid == row.agent_uid,
                    AgentSkillBinding.is_enabled.is_(True),
                )
            )
        ).scalars().all()
        skill_names: list[str] = []
        if skill_uids:
            skills = (
                await db.execute(
                    select(SkillDefinition).where(
                        SkillDefinition.skill_uid.in_(skill_uids),
                        SkillDefinition.is_enabled.is_(True),
                        SkillDefinition.is_deleted == 0,
                    )
                )
            ).scalars().all()
            skill_names = [s.name for s in skills]

        kb_uids = (
            await db.execute(
                select(AgentKbBinding.kb_uid).where(
                    AgentKbBinding.agent_uid == row.agent_uid,
                    AgentKbBinding.is_enabled.is_(True),
                )
            )
        ).scalars().all()
        kb_names: list[str] = []
        if kb_uids:
            kbs = (
                await db.execute(
                    select(KnowledgeBase).where(
                        KnowledgeBase.kb_uid.in_(kb_uids),
                        KnowledgeBase.is_enabled.is_(True),
                        KnowledgeBase.is_deleted == 0,
                    )
                )
            ).scalars().all()
            kb_names = [k.name for k in kbs]

        candidates.append(
            {
                "agent_uid": row.agent_uid,
                "alias_name": row.code,
                "code": row.code,
                "name": row.name,
                "delegation_description": row.description or row.name,
                "tags": list(row.tags_json or []),
                "capabilities_summary": {
                    "tools": tool_names,
                    "skills": skill_names,
                    "knowledge_bases": kb_names,
                },
                "system_prompt_excerpt": (row.system_prompt or "")[:240],
                "execution_mode": SubagentExecutionMode.SYNC,
                "max_calls_per_run": None,
            }
        )

    return candidates


def match_subagents_for_message(
    user_message: str | None,
    candidates: list[dict[str, Any]],
    *,
    pinned_agent_uids: list[str] | None = None,
    max_candidates: int = 8,
) -> dict[str, Any]:
    """两阶段子 Agent 动态匹配（支持用户 @ 点名强制置顶 + Stage 1 加权召回 + Stage 2 供主 Agent 策略 B 决策）。

    - 用户 @ 点名的子 Agent 永不被 Top-K 截断，并始终排在候选列表最前；同时保留 Top 语义备选，便于不适配时走策略 B 自动补位。
    - 大规模（可用子 Agent > max_candidates）：非点名候选截断为 Top-K，主 Agent 仍可通过 discover_subagents 工具二次搜索全库。
    """
    pinned_order: list[str] = []
    pinned_set: set[str] = set()
    for raw_uid in pinned_agent_uids or []:
        uid = str(raw_uid or "").strip()
        if uid and uid not in pinned_set:
            pinned_set.add(uid)
            pinned_order.append(uid)
    pinned_rank = {uid: idx for idx, uid in enumerate(pinned_order)}

    query_tokens = _extract_tokens(user_message or "")
    pinned_scored: list[dict[str, Any]] = []
    non_pinned_scored: list[dict[str, Any]] = []

    for item in candidates:
        score = 0.0
        reasons: list[str] = []

        name_hits = _overlap_terms(query_tokens, f"{item['name']} {item['code']}")
        if name_hits:
            score += 4.0 * len(name_hits)
            reasons.append(f"名称命中: {'/'.join(name_hits[:3])}")

        tags_text = " ".join(item.get("tags") or [])
        tag_hits = _overlap_terms(query_tokens, tags_text)
        if tag_hits:
            score += 3.5 * len(tag_hits)
            reasons.append(f"标签命中: {'/'.join(tag_hits[:3])}")

        desc_hits = _overlap_terms(query_tokens, item.get("delegation_description") or "")
        if desc_hits:
            score += 2.5 * len(desc_hits)
            reasons.append(f"简介命中: {'/'.join(desc_hits[:3])}")

        caps = item.get("capabilities_summary") or {}
        cap_text = " ".join(
            list(caps.get("tools") or []) + list(caps.get("skills") or []) + list(caps.get("knowledge_bases") or []),
        )
        cap_hits = _overlap_terms(query_tokens, cap_text)
        if cap_hits:
            score += 2.0 * len(cap_hits)
            reasons.append(f"能力命中: {'/'.join(cap_hits[:3])}")

        prompt_hits = _overlap_terms(query_tokens, item.get("system_prompt_excerpt") or "")
        if prompt_hits:
            score += 1.0 * len(prompt_hits)

        is_pinned = item["agent_uid"] in pinned_set
        if is_pinned:
            reasons.insert(0, "用户 @ 点名")

        enriched = dict(item)
        enriched["match_score"] = round(score, 2)
        enriched["match_reasons"] = reasons
        enriched["pinned"] = is_pinned
        enriched["match_source"] = "pinned_user" if is_pinned else ("auto_matched" if score > 0 else "candidate")
        enriched["recommended"] = True if is_pinned else (score > 0)
        if is_pinned:
            pinned_scored.append(enriched)
        else:
            non_pinned_scored.append(enriched)

    pinned_scored.sort(key=lambda x: pinned_rank.get(x["agent_uid"], 9999))
    non_pinned_scored.sort(key=lambda x: (-x["match_score"], x["name"]))

    if pinned_scored:
        non_pinned_limit = max(3, max_candidates - len(pinned_scored))
        selected = pinned_scored + non_pinned_scored[:non_pinned_limit]
    else:
        selected = non_pinned_scored if len(non_pinned_scored) <= max_candidates else non_pinned_scored[:max_candidates]

    pinned_uids = [c["agent_uid"] for c in pinned_scored]
    recommended_uids = [c["agent_uid"] for c in selected if c["recommended"]]
    routing_items = [
        {
            "agent_uid": c["agent_uid"],
            "code": c["code"],
            "name": c["name"],
            "match_source": c["match_source"],
            "pinned": bool(c["pinned"]),
            "recommended": bool(c["recommended"]),
            "match_score": c["match_score"],
            "match_reasons": list(c.get("match_reasons") or []),
            "capabilities_summary": c.get("capabilities_summary") or {},
        }
        for c in selected
    ]

    return {
        "strategy": "pinned_plus_dynamic_match" if pinned_uids else "two_stage_dynamic_match",
        "total_available": len(candidates),
        "selected_count": len(selected),
        "pinned_count": len(pinned_uids),
        "pinned_uids": pinned_uids,
        "recommended_uids": recommended_uids,
        "items": routing_items,
        "matched_candidates": selected,
    }
