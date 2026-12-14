# @Time    : 2026-12-11 19:03:00
# @Author  : yangyuexiong
# @File    : context_compactor.py

import asyncio
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import MessageRole, MessageVisibility, ModelProviderType
from app.models.base import shanghai_now
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage
from app.runtime.engine.agent_factory import (
    build_pydantic_ai_model,
    close_pydantic_ai_model,
    resolve_provider_credentials,
    resolve_provider_runtime_config,
)
from app.runtime.engine.text_sanitizer import sanitize_llm_output_text

_COMPACTION_SYSTEM_PROMPT = (
    "你是严谨的对话上下文压缩器。请将已有的历史摘要（如有）与新增的历史对话轮次合并提炼为结构化 Markdown 摘要，"
    "要求：\n"
    "1. 保留用户的核心目标、关键约束、已确认结论、重要数字、代码标识符、文件路径与未完结事项；\n"
    "2. 去除寒暄、重复表述与冗长过程；\n"
    "3. 使用简洁的三段结构：`### 核心目标与背景`、`### 已确认结论与关键事实`、`### 未完结事项与约束`；\n"
    "4. 总长度严格控制在 800 字以内，只输出摘要正文，不要额外解释。"
)


def estimate_tokens(text: str) -> int:
    """中英混合文本轻量 Token 估算器。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef")
    other = len(text) - cjk
    return max(1, int(round(cjk * 0.68 + other * 0.25)))


def build_extractive_summary(existing_summary: str | None, messages: list[SessionMessage]) -> str:
    """确定性提取式摘要兜底（演示模式或模型超时降级时使用，永不失败）。"""
    lines: list[str] = []
    if existing_summary and existing_summary.strip():
        lines.append("### 前序历史摘要")
        lines.append(existing_summary.strip()[:900])
        lines.append("")

    lines.append("### 压缩轮次要点")
    turn_idx = 0
    for msg in messages:
        text = (msg.content_text or "").strip().replace("\r\n", "\n")
        if not text:
            continue
        first_line = " ".join(part.strip() for part in text.splitlines()[:3] if part.strip())
        snippet = first_line[:160] + ("..." if len(first_line) > 160 else "")
        if msg.role == MessageRole.USER:
            turn_idx += 1
            lines.append(f"- **用户诉求 #{turn_idx}**：{snippet}")
        elif msg.role == MessageRole.ASSISTANT:
            lines.append(f"  - **核心结论**：{snippet}")

    result = "\n".join(lines).strip()
    return result[:2200] if result else "（前序历史对话已压缩。）"


async def generate_llm_summary(
    snapshot: dict[str, Any] | None,
    existing_summary: str | None,
    messages: list[SessionMessage],
) -> str | None:
    """尝试调用当前会话模型生成高质量结构化摘要，失败或超时返回 None 自动降级。"""
    if not snapshot:
        return None
    model_cfg = snapshot.get("model") or {}
    provider_code = str(model_cfg.get("provider_code") or "")
    model_code = str(model_cfg.get("model_code") or "")
    if provider_code == "local_demo" or model_code == "yp-demo-multi-agent" or not model_code:
        return None

    provider_uid = str(model_cfg.get("provider_uid") or "")
    if not provider_uid:
        return None

    try:
        provider_cfg = await resolve_provider_runtime_config(provider_uid)
        api_key, base_url, provider_type = await resolve_provider_credentials(provider_uid)
        allow_keyless = provider_type == ModelProviderType.OPENAI_COMPATIBLE and bool(base_url)
        if not api_key and not allow_keyless:
            return None
    except Exception:
        return None

    transcript_lines: list[str] = []
    if existing_summary and existing_summary.strip():
        transcript_lines.append("【已有历史摘要】")
        transcript_lines.append(existing_summary.strip()[:1500])
        transcript_lines.append("")
    transcript_lines.append("【待压缩的新增历史消息】")
    for msg in messages:
        role_label = "用户" if msg.role == MessageRole.USER else "助手"
        raw_body = msg.content_text or ""
        clean_body = sanitize_llm_output_text(raw_body) if msg.role == MessageRole.ASSISTANT else raw_body
        body = clean_body.strip()[:1000]
        if body:
            transcript_lines.append(f"{role_label}: {body}")
    prompt = "\n".join(transcript_lines)

    from pydantic_ai import Agent

    model = build_pydantic_ai_model(
        provider_type=provider_type,
        model_code=model_code,
        api_key=api_key,
        base_url=base_url,
        provider_code=provider_code or provider_cfg.get("provider_code"),
        timeout_seconds=25,
        max_retries=0,
        extra_headers=provider_cfg.get("extra_headers") or {},
    )
    try:
        ag = Agent(model=model, instructions=_COMPACTION_SYSTEM_PROMPT)
        res = await asyncio.wait_for(ag.run(prompt), timeout=25.0)
        summary = sanitize_llm_output_text(str(res.output or "")).strip()
        return summary[:2400] if summary else None
    except Exception as exc:
        logger.warning(f"LLM 上下文压缩失败，自动降级为提取式摘要: err={type(exc).__name__}: {exc}")
        return None
    finally:
        await close_pydantic_ai_model(model)


def _align_split_index_to_turn_boundary(uncompacted: list[SessionMessage], keep_msg_count: int) -> int:
    """确保切分点落在完整轮次边界，避免保留区首条消息成为孤立的 assistant 消息。"""
    if keep_msg_count <= 0:
        return len(uncompacted)
    if len(uncompacted) <= keep_msg_count:
        return 0
    split_idx = len(uncompacted) - keep_msg_count
    # 若保留区首条不是 USER，向前微调找到最近的 USER 起点
    while split_idx > 0 and uncompacted[split_idx].role != MessageRole.USER:
        split_idx -= 1
    return split_idx


async def compact_session_context(
    db: AsyncSession,
    *,
    session_uid: str,
    snapshot: dict[str, Any] | None = None,
    history_messages: list[SessionMessage] | None = None,
    keep_recent_turns: int | None = None,
    trigger_ratio: float | None = None,
    force: bool = False,
    exclude_latest_user: bool = False,
    allow_llm: bool = True,
) -> dict[str, Any]:
    """执行会话上下文压缩（支持自动阈值触发与手动一键压缩），持久化摘要与压缩锚点。"""
    session_row = (
        await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid, AgentSession.is_deleted == 0))
    ).scalars().first()
    if not session_row:
        return {"compacted": False, "reason": "会话不存在", "context_summary": None, "compaction": None}

    runtime_cfg = (snapshot or {}).get("runtime_settings") or {}
    eff_keep_turns = int(keep_recent_turns if keep_recent_turns is not None else runtime_cfg.get("keep_recent_turns", 6))
    eff_keep_turns = max(0, min(eff_keep_turns, 20))
    eff_ratio = float(trigger_ratio if trigger_ratio is not None else runtime_cfg.get("context_compaction_trigger_ratio", 0.75))
    eff_ratio = max(0.3, min(eff_ratio, 0.95))

    if history_messages is None:
        rows = (
            await db.execute(
                select(SessionMessage)
                .where(
                    SessionMessage.session_uid == session_uid,
                    SessionMessage.visibility == MessageVisibility.PUBLIC,
                    SessionMessage.is_deleted == 0,
                )
                .order_by(SessionMessage.seq.asc())
            )
        ).scalars().all()
        all_msgs = list(rows)
    else:
        all_msgs = list(history_messages)

    candidates = [m for m in all_msgs if m.role in {MessageRole.USER, MessageRole.ASSISTANT} and (m.content_text or "").strip()]
    if exclude_latest_user and candidates and candidates[-1].role == MessageRole.USER:
        candidates = candidates[:-1]

    prev_meta = dict((session_row.metadata_json or {}).get("compaction") or {})
    prev_seq = int(prev_meta.get("compacted_up_to_seq") or 0)
    uncompacted = [m for m in candidates if m.seq > prev_seq]

    keep_msg_count = eff_keep_turns * 2
    split_idx = _align_split_index_to_turn_boundary(uncompacted, keep_msg_count)
    to_compact = uncompacted[:split_idx]

    if len(to_compact) < 2:
        return {
            "compacted": False,
            "reason": "当前可压缩的历史轮次不足（保留最近轮次后无多余历史）",
            "context_summary": session_row.context_summary,
            "compaction": prev_meta or None,
        }

    uncompacted_tokens = sum(estimate_tokens(m.content_text or "") for m in uncompacted)
    uncompacted_turns = sum(1 for m in uncompacted if m.role == MessageRole.USER)
    budget_tokens = max(4000, int(32000 * eff_ratio))
    turn_threshold = max(eff_keep_turns * 2, 12)

    if not force and uncompacted_tokens < budget_tokens and uncompacted_turns < turn_threshold:
        return {
            "compacted": False,
            "reason": "未达到自动压缩阈值",
            "context_summary": session_row.context_summary,
            "compaction": prev_meta or None,
        }

    llm_summary = await generate_llm_summary(snapshot, session_row.context_summary, to_compact) if allow_llm else None
    mode = "llm" if llm_summary else "extractive"
    summary_text = llm_summary or build_extractive_summary(session_row.context_summary, to_compact)

    new_up_to_seq = int(to_compact[-1].seq)
    all_compacted = [m for m in candidates if m.seq <= new_up_to_seq]
    original_tokens = sum(estimate_tokens(m.content_text or "") for m in all_compacted)
    summary_tokens = estimate_tokens(summary_text)
    saved_tokens = max(0, original_tokens - summary_tokens)
    compacted_turns = sum(1 for m in all_compacted if m.role == MessageRole.USER)

    compaction_meta = {
        "compacted_up_to_seq": new_up_to_seq,
        "compacted_message_count": len(all_compacted),
        "compacted_turn_count": compacted_turns,
        "summary_tokens": summary_tokens,
        "original_tokens": original_tokens,
        "saved_tokens": saved_tokens,
        "mode": mode,
        "compacted_at": shanghai_now(naive=True).strftime("%Y-%m-%d %H:%M:%S"),
    }

    session_row.context_summary = summary_text
    new_meta = dict(session_row.metadata_json or {})
    new_meta["compaction"] = compaction_meta
    session_row.metadata_json = new_meta
    await db.commit()

    return {
        "compacted": True,
        "context_summary": summary_text,
        "compaction": compaction_meta,
    }


async def clear_session_compaction(db: AsyncSession, session_uid: str) -> None:
    """清除会话的上下文压缩摘要与锚点，恢复发送完整历史消息。"""
    session_row = (
        await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid, AgentSession.is_deleted == 0))
    ).scalars().first()
    if not session_row:
        return
    session_row.context_summary = None
    new_meta = dict(session_row.metadata_json or {})
    new_meta.pop("compaction", None)
    session_row.metadata_json = new_meta
    await db.commit()
