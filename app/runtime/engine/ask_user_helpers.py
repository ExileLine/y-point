# @Time    : 2026-12-22 21:05:00
# @Author  : yangyuexiong
# @File    : ask_user_helpers.py

import json
import re
from typing import Any

from pydantic import BaseModel

from app.core.enums import InterruptState


class AskUserQuestionItem(BaseModel):
    """ask_user 多问题表单中的单个问题项定义（保持基础类型以兼容全协议 LLM 工具校验）。"""

    id: str | None = None
    question: str
    options: list[str] | None = None
    multi_select: bool = False
    allow_custom: bool = True
    context: str | None = None
    placeholder: str | None = None
    required: bool = True


def _normalize_ask_user_options(raw_options: Any) -> list[dict[str, str]]:
    """规范化 ask_user 候选项为统一的 [{label, description}] 列表，兼容字符串与对象格式。"""
    if not raw_options or not isinstance(raw_options, list):
        return []
    normalized: list[dict[str, str]] = []
    seen_labels: set[str] = set()
    for item in raw_options:
        label = ""
        description = ""
        if isinstance(item, dict):
            label = str(item.get("label") or item.get("title") or item.get("name") or item.get("value") or "").strip()
            description = str(item.get("description") or item.get("desc") or "").strip()
        elif isinstance(item, str):
            text = item.strip()
            if not text:
                continue
            for sep in ("｜", " | ", " — "):
                if sep in text:
                    left, right = text.split(sep, 1)
                    if left.strip() and right.strip():
                        label = left.strip()
                        description = right.strip()
                        break
            if not label:
                label = text
        else:
            label = str(item).strip()
        if not label or label in seen_labels:
            continue
        seen_labels.add(label)
        normalized.append({"label": label[:200], "description": description[:300]})
        if len(normalized) >= 12:
            break
    return normalized


def _normalize_ask_user_questions(
    raw_questions: Any,
    *,
    fallback_single: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """规范化单题或多题 ask_user 提问列表（最多 6 题），统一输出标准结构。"""
    source_items: list[dict[str, Any]] = []
    if isinstance(raw_questions, list) and raw_questions:
        for raw in raw_questions:
            if isinstance(raw, BaseModel):
                source_items.append(raw.model_dump())
            elif isinstance(raw, dict):
                source_items.append(raw)
    elif isinstance(fallback_single, dict) and str(fallback_single.get("question") or "").strip():
        source_items.append(fallback_single)

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(source_items, start=1):
        clean_q = str(item.get("question") or "").strip()[:1000]
        if not clean_q:
            continue
        raw_id = str(item.get("id") or "").strip()[:48]
        q_id = raw_id if raw_id and raw_id not in seen_ids else f"q{idx}"
        while q_id in seen_ids:
            q_id = f"{q_id}_{len(normalized) + 1}"
        seen_ids.add(q_id)
        norm_opts = _normalize_ask_user_options(item.get("options"))
        normalized.append(
            {
                "id": q_id,
                "question": clean_q,
                "context": str(item.get("context") or "").strip()[:600] or None,
                "options": norm_opts,
                "multi_select": bool(item.get("multi_select", False)),
                "allow_custom": bool(item.get("allow_custom", True)) if norm_opts else True,
                "placeholder": str(item.get("placeholder") or "").strip()[:200] or None,
                "required": bool(item.get("required", True)),
            }
        )
        if len(normalized) >= 6:
            break
    return normalized


def _format_ask_user_tool_result(
    resolution_payload: dict[str, Any] | None,
    interrupt_state: str | None,
) -> tuple[str, str]:
    """将用户对 ask_user（单题或多问题表单）中断的回复格式化为 (工具返回 JSON 字符串, 审计可读摘要)。"""
    payload = resolution_payload if isinstance(resolution_payload, dict) else {}
    if interrupt_state == InterruptState.CANCELLED or payload.get("skipped") is True:
        skip_msg = "用户选择跳过该问题，请你根据最佳工程实践自行做出合理默认决策并简明说明假设，不要再次重复询问同一问题。"
        return (
            json.dumps({"answered": False, "skipped": True, "message": skip_msg}, ensure_ascii=False),
            "用户跳过（由模型自行决定）",
        )

    raw_answers = payload.get("answers")
    if isinstance(raw_answers, list) and raw_answers:
        normalized_answers: list[dict[str, Any]] = []
        summary_parts: list[str] = []
        for idx, item in enumerate(raw_answers, start=1):
            if not isinstance(item, dict):
                continue
            q_id = str(item.get("id") or f"q{idx}").strip()
            q_text = str(item.get("question") or f"问题 {idx}").strip()
            sel_opts: list[str] = []
            if isinstance(item.get("selected_options"), list):
                for opt in item["selected_options"]:
                    v = str(opt).strip()
                    if v and v not in sel_opts:
                        sel_opts.append(v)
            c_text = str(item.get("custom_text") or "").strip()
            item_skipped = bool(item.get("skipped")) or (not sel_opts and not c_text and not str(item.get("answer_text") or "").strip())
            if item_skipped:
                item_ans = "跳过（由模型自行决定）"
            else:
                explicit_item_ans = str(item.get("answer_text") or "").strip()
                if explicit_item_ans:
                    item_ans = explicit_item_ans
                else:
                    sub_parts: list[str] = []
                    if sel_opts:
                        sub_parts.append(f"已选择：{'、'.join(sel_opts)}")
                    if c_text:
                        sub_parts.append(f"补充说明：{c_text}" if sel_opts else c_text)
                    item_ans = "；".join(sub_parts) or "已确认"
            normalized_answers.append(
                {
                    "id": q_id,
                    "question": q_text,
                    "selected_options": sel_opts,
                    "custom_text": c_text,
                    "skipped": item_skipped,
                    "answer_text": item_ans,
                }
            )
            short_q = q_text[:28] + ("…" if len(q_text) > 28 else "")
            summary_parts.append(f"{idx}. {short_q} -> {item_ans}")

        explicit_summary = str(payload.get("answer_text") or "").strip()
        summary_text = explicit_summary or "；".join(summary_parts) or "用户已提交表单确认"
        result_obj: dict[str, Any] = {
            "answered": True,
            "skipped": False,
            "answers": normalized_answers,
            "answer_text": summary_text,
        }
        if len(normalized_answers) == 1:
            result_obj["selected_options"] = normalized_answers[0]["selected_options"]
            result_obj["custom_text"] = normalized_answers[0]["custom_text"]
        return json.dumps(result_obj, ensure_ascii=False), summary_text[:500]

    raw_selected = payload.get("selected_options")
    selected_options: list[str] = []
    if isinstance(raw_selected, list):
        for opt in raw_selected:
            val = str(opt).strip()
            if val and val not in selected_options:
                selected_options.append(val)
    custom_text = str(payload.get("custom_text") or "").strip()
    explicit_answer = str(payload.get("answer_text") or "").strip()

    if explicit_answer:
        summary_text = explicit_answer
    else:
        parts: list[str] = []
        if selected_options:
            parts.append(f"已选择：{'、'.join(selected_options)}")
        if custom_text:
            parts.append(f"补充说明：{custom_text}" if selected_options else custom_text)
        summary_text = "；".join(parts) or "用户已确认继续"

    result_obj = {
        "answered": True,
        "skipped": False,
        "selected_options": selected_options,
        "custom_text": custom_text,
        "answer_text": summary_text,
    }
    return json.dumps(result_obj, ensure_ascii=False), summary_text[:500]


_VERDICT_TAG_RE = re.compile(r"\[\s*VERDICT\s*:\s*(PASS|REJECT)\s*\]", re.IGNORECASE)


def _parse_review_verdict(summary_text: str) -> str:
    """解析门下省质检审核结论（优先匹配 [VERDICT: PASS|REJECT]，兼容中文退回关键词）。"""
    text = str(summary_text or "").strip()
    if not text:
        return "PASS"
    matches = _VERDICT_TAG_RE.findall(text)
    if matches:
        return matches[-1].upper()
    lower = text.lower()
    reject_markers = ("verdict: reject", "审核结论：不通过", "审核结论: 不通过", "审核不通过", "质检不通过", "打回重做", "拒绝通过")
    pass_markers = ("verdict: pass", "审核结论：通过", "审核结论: 通过", "审核通过", "质检通过")
    if any(m in lower for m in reject_markers):
        return "REJECT"
    if any(m in lower for m in pass_markers):
        return "PASS"
    return "PASS"
