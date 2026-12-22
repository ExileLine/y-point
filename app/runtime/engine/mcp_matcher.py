# @Time    : 2026-12-11 16:45:00
# @Author  : yangyuexiong
# @File    : mcp_matcher.py

import re
from typing import Any

from app.core.enums import McpHealthState
from app.models.tools.mcp_server import McpServer

_EN_TOKEN_RE = re.compile(r"[a-z0-9_+#.-]{2,}")
_ZH_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_ALNUM_CJK_RE = re.compile(r"[a-z0-9]+[\u4e00-\u9fff]{1,3}")
_CJK_ALNUM_RE = re.compile(r"[\u4e00-\u9fff]{1,3}[a-z0-9]+")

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
    "你好",
    "在吗",
    "谢谢",
    "请问",
    "这个",
    "那个",
    "查询",
    "获取",
    "查看",
    "使用",
    "调用",
    "最新",
    "了解",
    "问题",
    "说明",
    "介绍",
    "分析",
    "总结",
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "how",
    "what",
    "use",
    "query",
    "get",
    "list",
    "info",
    "data",
}

# 轻量中英领域同义扩展：让中文提问（如“官方文档/用法/示例”）能稳定命中英文 MCP 工具描述（如 docs/documentation/library）
_BILINGUAL_SYNONYMS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("文档", "官方文档", "最新文档", "接口文档", "查文档", "手册", "用法", "示例", "代码示例", "教程", "框架", "库", "sdk", "api"),
        ("docs", "documentation", "library", "reference", "examples", "guide", "snippet", "snippets"),
    ),
    (
        ("天气", "气温", "预报", "降雨", "温度"),
        ("weather", "forecast", "temperature", "climate"),
    ),
    (
        ("搜索", "检索", "联网", "网页", "抓取", "爬虫", "链接"),
        ("search", "web", "fetch", "browse", "url", "scrape"),
    ),
    (
        ("仓库", "提交", "议题", "代码库", "分支", "合并请求"),
        ("github", "git", "repo", "repository", "issue", "pull", "commit"),
    ),
    (
        ("数据库", "数据表", "表结构", "查询表", "慢查询"),
        ("sql", "database", "query", "schema", "table", "postgres", "mysql", "sqlite"),
    ),
    (
        ("文件", "目录", "路径", "读取文件", "写入文件"),
        ("file", "filesystem", "directory", "folder", "read", "write"),
    ),
    (
        ("时间", "日期", "时区", "几点"),
        ("time", "date", "timezone", "clock"),
    ),
    (
        ("邮件", "发信", "日历", "会议", "日程"),
        ("email", "mail", "calendar", "event", "meeting", "schedule"),
    ),
    (
        ("工单", "任务单", "看板", "缺陷"),
        ("ticket", "issue", "jira", "linear", "board"),
    ),
    (
        ("地图", "导航", "位置", "路线", "坐标"),
        ("map", "maps", "location", "route", "geocode", "places"),
    ),
)


def _extract_tokens(text: str) -> set[str]:
    """提取中英文混合词元（英文词元 + 中英数字复合词元 + 中文 2-gram/3-gram）。"""
    if not text:
        return set()
    lower = text.lower()
    tokens: set[str] = set()
    for word in _EN_TOKEN_RE.findall(lower):
        if word not in _STOP_WORDS:
            tokens.add(word)
    for compound in _ALNUM_CJK_RE.findall(lower):
        if compound not in _STOP_WORDS:
            tokens.add(compound)
        m_tail = re.match(r"^([a-z0-9]+)([\u4e00-\u9fff]{1,3})$", compound)
        if m_tail:
            alnum_part, zh_part = m_tail.group(1), m_tail.group(2)
            if len(zh_part) > 1:
                tokens.add(f"{alnum_part}{zh_part[0]}")
            if len(zh_part) > 2:
                tokens.add(f"{alnum_part}{zh_part[:2]}")
    for compound in _CJK_ALNUM_RE.findall(lower):
        if compound not in _STOP_WORDS:
            tokens.add(compound)
        m_head = re.match(r"^([\u4e00-\u9fff]{1,3})([a-z0-9]+)$", compound)
        if m_head:
            zh_part, alnum_part = m_head.group(1), m_head.group(2)
            if len(zh_part) > 1:
                tokens.add(f"{zh_part[-1]}{alnum_part}")
            if len(zh_part) > 2:
                tokens.add(f"{zh_part[-2:]}{alnum_part}")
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


def _trigger_matched(trigger: str, lower_msg: str, direct_tokens: set[str]) -> bool:
    if trigger in direct_tokens:
        return True
    # 短英文词元必须整词命中 direct_tokens，避免 "api"/"go"/"ui" 在普通英文单词子串中误触发
    if trigger.isascii() and len(trigger) <= 3:
        return False
    return trigger in lower_msg


def _expand_synonym_table(
    user_message: str,
    direct_tokens: set[str],
    table: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...],
) -> set[str]:
    """双向中英同义扩展：中文触发英文同义词，英文也可反向触发中文同义词。"""
    if not user_message:
        return set()
    lower_msg = user_message.lower()
    expanded: set[str] = set()
    for group_a, group_b in table:
        hit_a = any(_trigger_matched(t, lower_msg, direct_tokens) for t in group_a)
        hit_b = any(_trigger_matched(t, lower_msg, direct_tokens) for t in group_b)
        if hit_a:
            expanded.update(group_b)
        if hit_b:
            expanded.update(group_a)
    return expanded - direct_tokens


def _expand_bilingual_tokens(user_message: str, direct_tokens: set[str]) -> set[str]:
    """按轻量领域词典双向扩展中英跨语言检索词，不修改原始直接词元。"""
    return _expand_synonym_table(user_message, direct_tokens, _BILINGUAL_SYNONYMS)


def _is_cjk_token(tok: str) -> bool:
    return bool(tok) and all("\u4e00" <= ch <= "\u9fff" for ch in tok)


def _overlap_terms(query_tokens: set[str], target_text: str) -> list[str]:
    """计算查询词元与目标文本的命中共现词，并剔除已被 3-gram 覆盖的冗余 2-gram 防线性虚高。"""
    if not query_tokens or not target_text:
        return []
    target_tokens = _extract_tokens(target_text)
    lower_target = target_text.lower()
    raw_hits = {tok for tok in query_tokens if tok in target_tokens or (len(tok) >= 3 and tok in lower_target)}
    if not raw_hits:
        return []
    cjk_tri = [h for h in raw_hits if len(h) >= 3 and _is_cjk_token(h)]
    if cjk_tri:
        pruned = {
            h
            for h in raw_hits
            if not (len(h) == 2 and _is_cjk_token(h) and any(h in tri for tri in cjk_tri))
        }
        return sorted(pruned)
    return sorted(raw_hits)


def _mcp_row_to_spec(
    row: McpServer,
    *,
    match_source: str,
    match_score: float = 0.0,
    match_reasons: list[str] | None = None,
    allowed_tool_names: list[str] | None = None,
    blocked_tool_names: list[str] | None = None,
    approval_tool_names: list[str] | None = None,
) -> dict[str, Any]:
    """将 McpServer ORM 记录序列化为无明文凭据的运行快照条目。"""
    return {
        "mcp_uid": row.mcp_uid,
        "code": row.code,
        "name": row.name,
        "description": row.description or "",
        "transport_type": row.transport_type,
        "endpoint_url": row.endpoint_url,
        "allowed_tool_names": allowed_tool_names,
        "blocked_tool_names": blocked_tool_names or [],
        "approval_tool_names": approval_tool_names or [],
        "default_requires_approval": row.default_requires_approval,
        "timeout_seconds": row.timeout_seconds,
        "match_source": match_source,
        "match_score": round(match_score, 2),
        "match_reasons": list(match_reasons or []),
    }


def resolve_mcp_candidates_for_turn(
    *,
    user_message: str | None,
    agent_bound_specs: list[dict[str, Any]],
    pinned_user_uids: list[str] | None,
    all_enabled_mcps: list[McpServer],
    max_auto_mcps: int = 2,
    min_auto_score: float = 2.0,
) -> dict[str, Any]:
    """计算本轮候选 MCP 集合：Agent 绑定 + 用户手动勾选（必选）+ 按消息语义自动匹配（Top-K）。"""
    mcp_by_uid = {row.mcp_uid: row for row in all_enabled_mcps}
    pinned_uid_set = {str(uid).strip() for uid in (pinned_user_uids or []) if str(uid).strip()}

    selected_mcps: list[dict[str, Any]] = []
    seen_uids: set[str] = set()
    pinned_count = 0

    # 1. Agent 显式绑定的 MCP（必选进入候选池，保留白名单/黑名单/审批覆写）
    for bound in agent_bound_specs:
        uid = str(bound.get("mcp_uid") or "")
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
        selected_mcps.append(enriched)
        pinned_count += 1

    # 2. 用户在对话框 "+" 手动勾选的 MCP（必选进入候选池，绕过自动过滤与 allow_auto_match 限制）
    for uid in pinned_user_uids or []:
        if uid in seen_uids:
            continue
        row = mcp_by_uid.get(uid)
        if not row:
            continue
        seen_uids.add(uid)
        selected_mcps.append(
            _mcp_row_to_spec(
                row,
                match_source="pinned_user",
                match_score=100.0,
                match_reasons=["用户手动勾选"],
            )
        )
        pinned_count += 1

    # 3. 按用户消息内容自动匹配剩余启用且允许自动匹配的 MCP
    clean_msg = (user_message or "").strip()
    direct_tokens = _extract_tokens(clean_msg)
    expanded_tokens = _expand_bilingual_tokens(clean_msg, direct_tokens)

    auto_candidates: list[tuple[float, McpServer, list[str]]] = []
    for row in all_enabled_mcps:
        if row.mcp_uid in seen_uids:
            continue
        if not row.allow_auto_match:
            continue
        if row.health_state == McpHealthState.UNREACHABLE:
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

        tool_texts: list[str] = []
        for t in row.cached_tools_json or []:
            if isinstance(t, dict):
                tool_texts.append(f"{t.get('name', '')} {t.get('description', '')}")
        tools_blob = " ".join(tool_texts)
        if tools_blob:
            tool_direct = _overlap_terms(direct_tokens, tools_blob)
            if tool_direct:
                score += 2.5 * min(len(tool_direct), 4)
                reasons.append(f"工具命中: {'/'.join(tool_direct[:3])}")
            tool_exp = _overlap_terms(expanded_tokens, tools_blob)
            if tool_exp:
                score += 1.2 * min(len(tool_exp), 4)
                reasons.append(f"工具语义命中: {'/'.join(tool_exp[:3])}")

        if score >= min_auto_score:
            auto_candidates.append((score, row, reasons))

    auto_candidates.sort(key=lambda item: (-item[0], item[1].name))
    chosen_auto = auto_candidates[:max_auto_mcps]
    for score, row, reasons in chosen_auto:
        seen_uids.add(row.mcp_uid)
        selected_mcps.append(
            _mcp_row_to_spec(
                row,
                match_source="auto_matched",
                match_score=score,
                match_reasons=reasons,
            )
        )

    skipped_count = max(0, len(all_enabled_mcps) - len(selected_mcps))
    routing_meta = {
        "strategy": "pinned_plus_auto_match",
        "total_enabled": len(all_enabled_mcps),
        "pinned_count": pinned_count,
        "auto_matched_count": len(chosen_auto),
        "skipped_count": skipped_count,
        "items": [
            {
                "mcp_uid": m["mcp_uid"],
                "code": m["code"],
                "name": m["name"],
                "match_source": m.get("match_source", "agent_bound"),
                "match_score": m.get("match_score", 0.0),
                "match_reasons": m.get("match_reasons") or [],
            }
            for m in selected_mcps
        ],
    }

    return {
        "selected_mcps": selected_mcps,
        "mcp_routing": routing_meta,
    }
