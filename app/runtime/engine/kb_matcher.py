# @Time    : 2026-12-11 17:46:30
# @Author  : yangyuexiong
# @File    : kb_matcher.py

import os
import re
from typing import Any

from app.models.knowledge.knowledge_base import KnowledgeBase
from app.runtime.engine.mcp_matcher import (
    _expand_bilingual_tokens,
    _expand_synonym_table,
    _extract_tokens,
    _overlap_terms,
)

_FILENAME_SEP_RE = re.compile(r"[_\-\./]+")

# 知识库专属轻量中英领域扩展，提升中文提问对英文知识库名/文档名的召回率
_KB_BILINGUAL_SYNONYMS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("知识库", "内部文档", "规范", "手册", "制度", "报销", "政策", "流程", "指南", "规定"),
        ("kb", "knowledge", "policy", "guide", "manual", "handbook", "standard", "spec"),
    ),
    (
        ("架构", "设计", "系统", "部署", "运维", "断线", "恢复", "路由", "协同"),
        ("architecture", "design", "system", "deploy", "ops", "recovery", "routing", "agent"),
    ),
    (
        ("向量", "召回", "检索", "分块", "切片", "嵌入"),
        ("rag", "embedding", "vector", "retrieval", "chunk", "ollama", "bm25"),
    ),
)


def _expand_kb_tokens(user_message: str, direct_tokens: set[str]) -> set[str]:
    """合并通用双语扩展与知识库领域双向扩展词元。"""
    expanded = set(_expand_bilingual_tokens(user_message, direct_tokens))
    expanded.update(_expand_synonym_table(user_message, direct_tokens, _KB_BILINGUAL_SYNONYMS))
    return expanded - direct_tokens


def _normalize_filenames_blob(filenames: list[str] | None) -> str:
    """将文档文件名清洗为空格分隔的可检索文本（去扩展名、拆分下划线与连字符）。"""
    if not filenames:
        return ""
    parts: list[str] = []
    for name in filenames:
        stem, _ext = os.path.splitext(str(name or "").strip())
        cleaned = _FILENAME_SEP_RE.sub(" ", stem).strip()
        if cleaned:
            parts.append(cleaned)
    return " ".join(parts)


def _kb_row_to_spec(
    row: KnowledgeBase,
    *,
    match_source: str,
    match_score: float = 0.0,
    match_reasons: list[str] | None = None,
    retrieval_mode: str | None = None,
    top_k: int = 5,
    score_threshold: float = 0.0,
) -> dict[str, Any]:
    """将 KnowledgeBase ORM 记录序列化为运行快照条目。"""
    return {
        "kb_uid": row.kb_uid,
        "code": row.code,
        "name": row.name,
        "description": row.description or "",
        "retrieval_mode": retrieval_mode or row.default_retrieval_mode,
        "top_k": top_k,
        "score_threshold": score_threshold,
        "match_source": match_source,
        "match_score": round(match_score, 2),
        "match_reasons": list(match_reasons or []),
    }


def resolve_kb_candidates_for_turn(
    *,
    user_message: str | None,
    agent_bound_specs: list[dict[str, Any]],
    pinned_user_uids: list[str] | None,
    all_enabled_kbs: list[KnowledgeBase],
    doc_filenames_by_kb: dict[str, list[str]] | None = None,
    max_auto_kbs: int = 2,
    min_auto_score: float = 2.0,
) -> dict[str, Any]:
    """计算本轮候选知识库集合（Layer 1）：Agent 绑定 + 用户手动勾选（必选）+ 按消息自动匹配（Top-K）。"""
    kb_by_uid = {row.kb_uid: row for row in all_enabled_kbs}
    pinned_uid_set = {str(uid).strip() for uid in (pinned_user_uids or []) if str(uid).strip()}
    docs_map = doc_filenames_by_kb or {}

    selected_kbs: list[dict[str, Any]] = []
    seen_uids: set[str] = set()
    pinned_count = 0

    # 1. Agent 显式绑定的知识库（必选进入候选池，保留检索模式/top_k/阈值覆写）
    for bound in agent_bound_specs:
        uid = str(bound.get("kb_uid") or "")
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
        selected_kbs.append(enriched)
        pinned_count += 1

    # 2. 用户在对话框 "+" 手动勾选的知识库（必选进入候选池，绕过 allow_auto_match 与空库限制）
    for uid in pinned_user_uids or []:
        if uid in seen_uids:
            continue
        row = kb_by_uid.get(uid)
        if not row:
            continue
        seen_uids.add(uid)
        selected_kbs.append(
            _kb_row_to_spec(
                row,
                match_source="pinned_user",
                match_score=100.0,
                match_reasons=["用户手动勾选"],
                top_k=5,
                score_threshold=0.0,
            )
        )
        pinned_count += 1

    # 3. 按用户消息内容自动匹配剩余启用、非空且允许自动匹配的知识库
    clean_msg = (user_message or "").strip()
    direct_tokens = _extract_tokens(clean_msg)
    expanded_tokens = _expand_kb_tokens(clean_msg, direct_tokens)

    auto_candidates: list[tuple[float, KnowledgeBase, list[str]]] = []
    for row in all_enabled_kbs:
        if row.kb_uid in seen_uids:
            continue
        if not row.allow_auto_match:
            continue
        if int(row.document_count or 0) <= 0:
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

        desc_target = row.description or ""
        desc_direct = _overlap_terms(direct_tokens, desc_target)
        if desc_direct:
            score += 3.0 * min(len(desc_direct), 4)
            reasons.append(f"说明命中: {'/'.join(desc_direct[:3])}")
        desc_exp = _overlap_terms(expanded_tokens, desc_target)
        if desc_exp:
            score += 1.5 * min(len(desc_exp), 3)
            reasons.append(f"语义命中说明: {'/'.join(desc_exp[:3])}")

        docs_blob = _normalize_filenames_blob(docs_map.get(row.kb_uid))
        if docs_blob:
            doc_direct = _overlap_terms(direct_tokens, docs_blob)
            if doc_direct:
                score += 2.8 * min(len(doc_direct), 4)
                reasons.append(f"文档名命中: {'/'.join(doc_direct[:3])}")
            doc_exp = _overlap_terms(expanded_tokens, docs_blob)
            if doc_exp:
                score += 1.2 * min(len(doc_exp), 3)
                reasons.append(f"文档语义命中: {'/'.join(doc_exp[:3])}")

        if score >= min_auto_score:
            auto_candidates.append((score, row, reasons))

    auto_candidates.sort(key=lambda item: (-item[0], item[1].name))
    chosen_auto = auto_candidates[:max_auto_kbs]
    for score, row, reasons in chosen_auto:
        seen_uids.add(row.kb_uid)
        selected_kbs.append(
            _kb_row_to_spec(
                row,
                match_source="auto_matched",
                match_score=score,
                match_reasons=reasons,
                top_k=5,
                score_threshold=0.0,
            )
        )

    skipped_count = max(0, len(all_enabled_kbs) - len(selected_kbs))
    routing_meta = {
        "strategy": "pinned_plus_auto_match",
        "total_enabled": len(all_enabled_kbs),
        "pinned_count": pinned_count,
        "auto_matched_count": len(chosen_auto),
        "skipped_count": skipped_count,
        "items": [
            {
                "kb_uid": k["kb_uid"],
                "code": k["code"],
                "name": k["name"],
                "match_source": k.get("match_source", "agent_bound"),
                "match_score": k.get("match_score", 0.0),
                "match_reasons": k.get("match_reasons") or [],
            }
            for k in selected_kbs
        ],
    }

    return {
        "selected_kbs": selected_kbs,
        "kb_routing": routing_meta,
    }
