# @Time    : 2026-12-22 21:05:00
# @Author  : yangyuexiong
# @File    : context_helpers.py

import json
from typing import Any

from loguru import logger

from app.core.config import get_config
from app.core.enums import ModelProviderType, ThinkingMode
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.services.attachments import document_indexer
from app.services.attachments.attachment_service import read_attachment_bytes


def _estimate_bytes(text: str) -> int:
    """计算文本的 UTF-8 字节长度。"""
    if not text:
        return 0
    return len(text.encode("utf-8"))


def _estimate_tokens(text: str) -> int:
    """中英混合文本的轻量 Token 估算器（CJK 约 0.68 token/字，ASCII 约 0.25 token/字符）。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef")
    other = len(text) - cjk
    est = int(round(cjk * 0.68 + other * 0.25))
    return max(1, est)


def _prepare_multimodal_turn_input(
    user_prompt: str,
    attachments: list[Attachment] | None,
    *,
    supports_vision: bool,
) -> tuple[Any, dict[str, int]]:
    """将文本输入、参考文档正文与图片 BinaryContent 组装为 PydanticAI 多模态入参，并统计真实字节与 Token。"""
    stats: dict[str, int] = {
        "att_tokens": 0,
        "att_bytes": 0,
        "att_count": 0,
        "img_tokens": 0,
        "img_bytes": 0,
        "img_count": 0,
    }
    if not attachments:
        return user_prompt, stats

    doc_blocks: list[str] = []
    image_parts: list[Any] = []
    unsupported_vision_notes: list[str] = []
    total_doc_chars = 0
    max_single_doc_chars = 16_000
    max_total_doc_chars = 36_000

    for att in attachments:
        if att.kind == "image":
            stats["img_count"] += 1
            stats["img_bytes"] += int(att.size_bytes or 0)
            stats["img_tokens"] += 768
            if supports_vision:
                try:
                    from pydantic_ai import BinaryContent

                    raw_bytes = read_attachment_bytes(att)
                    image_parts.append(BinaryContent(data=raw_bytes, media_type=att.mime_type or "image/png"))
                except Exception as exc:
                    logger.warning(f"读取图片附件失败: attachment_uid={att.attachment_uid}, err={exc}")
                    unsupported_vision_notes.append(f"[图片 {att.filename} 读取失败，已跳过]")
            else:
                unsupported_vision_notes.append(
                    f"[系统提示：用户上传了图片「{att.filename}」，但当前模型未在「模型管理」开启支持视觉理解（Vision），请提示用户切换视觉模型或在模型目录中开启支持视觉理解。]"
                )
        else:
            stats["att_count"] += 1
            idx = document_indexer.read_attachment_index(att)
            full_body = document_indexer.read_attachment_full_text(att)
            total_chars = len(full_body)
            page_count = int(idx.get("page_count") or 0)
            sections = list(idx.get("sections") or [])
            scanned_pages = list(idx.get("scanned_pages") or [])
            is_long_doc = total_chars > document_indexer.LONG_DOCUMENT_THRESHOLD_CHARS

            if att.parse_status in {"needs_ocr", "partial_ocr"} and scanned_pages:
                scanned_preview = ", ".join(str(p) for p in scanned_pages[:20])
                if len(scanned_pages) > 20:
                    scanned_preview += f" 等共 {len(scanned_pages)} 页"
                header = (
                    f"--- 参考附件：{att.filename} (attachment_uid={att.attachment_uid}, {att.size_bytes} bytes, "
                    f"共 {page_count} 页, parse_status={att.parse_status}) ---\n"
                    f"[扫描件提示：检测到 {len(scanned_pages)} 页扫描图像页（页码：{scanned_preview}）。"
                    f'如需读取扫描页文字/表格，请调用 ocr_attachment_pages(attachment_uid="{att.attachment_uid}", '
                    "start_page=..., end_page=...) 执行视觉 OCR；"
                    "已有文本页可调用 get_attachment_outline / read_attachment_section / search_attachment 查阅。]"
                )
                if full_body and att.parse_status == "partial_ocr":
                    excerpt = full_body[: min(6_000, max(0, max_total_doc_chars - total_doc_chars))]
                    total_doc_chars += len(excerpt)
                    block = f"{header}\n\n【已提取文本节选】\n{excerpt}"
                else:
                    block = header
            elif full_body and is_long_doc:
                toc_lines = []
                for sec in sections[:60]:
                    p_str = ""
                    if sec.get("page_start"):
                        p1, p2 = sec.get("page_start"), sec.get("page_end") or sec.get("page_start")
                        p_str = f", 第{p1}页" if p1 == p2 else f", 第{p1}-{p2}页"
                    toc_lines.append(f"  - {sec['section_id']} | {sec['title']} ({sec['char_count']}字{p_str})")
                if len(sections) > 60:
                    toc_lines.append(f"  - ...（共 {len(sections)} 个章节/分段，完整目录请调用 get_attachment_outline）")
                remain = max(0, max_total_doc_chars - total_doc_chars)
                excerpt_len = min(6_000, remain)
                excerpt = full_body[:excerpt_len]
                total_doc_chars += len(excerpt)
                page_part = f", {page_count} 页" if page_count else ""
                block = (
                    f"--- 长文档附件：{att.filename} (attachment_uid={att.attachment_uid}, 共 {total_chars} 字{page_part}, {len(sections)} 个章节/分段) ---\n"
                    "【文档目录索引】\n"
                    + "\n".join(toc_lines)
                    + "\n\n【文档开头节选】\n"
                    + excerpt
                    + "\n...[以上仅为长文档目录与开头节选；如需审查或查阅后续章节与具体参数，"
                    "请调用 read_attachment_section 或 search_attachment 分段精读，不要臆测未读内容]"
                )
            elif full_body:
                remain = max(0, max_total_doc_chars - total_doc_chars)
                clipped = full_body[: min(max_single_doc_chars, remain)]
                if len(full_body) > len(clipped):
                    clipped += "\n...[节选截断，完整内容可调用 read_attachment_section 读取]"
                total_doc_chars += len(clipped)
                block = f"--- 参考附件：{att.filename} (attachment_uid={att.attachment_uid}, {att.size_bytes} bytes) ---\n{clipped}"
            else:
                block = f"--- 参考附件：{att.filename} (attachment_uid={att.attachment_uid}，暂未能提取纯文本，parse_status={att.parse_status}) ---"
            doc_blocks.append(block)
            stats["att_bytes"] += _estimate_bytes(block)
            stats["att_tokens"] += _estimate_tokens(block)

    text_sections: list[str] = []
    if doc_blocks:
        text_sections.append("【用户上传参考附件】\n" + "\n\n".join(doc_blocks))
    if unsupported_vision_notes:
        text_sections.append("\n".join(unsupported_vision_notes))
    text_sections.append(user_prompt)
    combined_text = "\n\n".join(s for s in text_sections if s)

    if image_parts:
        return [combined_text, *image_parts], stats
    return combined_text, stats


def _build_context_breakdown(
    *,
    snapshot: dict[str, Any],
    instructions: str,
    user_prompt: str,
    history_messages: list[SessionMessage],
    tool_result_texts: list[str],
    delegation_enabled: bool,
    attachment_stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    """按系统提示、工具 Schema、历史及工具结果、当前输入、附件与图片预留拆解请求构成。"""
    model_cfg = snapshot.get("model") or {}
    builtin_schemas: list[dict[str, Any]] = [
        {
            "name": "create_plan",
            "description": "先拆解当前任务为清晰步骤清单并实时展示给用户",
            "parameters": {"titles": ["string"]},
        },
        {
            "name": "mark_task_progress",
            "description": "更新指定任务拆解项的状态与进度",
            "parameters": {"task_uid": "string", "state": "string", "progress_percent": "integer"},
        },
        {
            "name": "save_artifact",
            "description": "将报告、代码或结构化文档保存为可预览产物",
            "parameters": {"name": "string", "content": "string", "kind": "string"},
        },
        {
            "name": "save_excel_artifact",
            "description": "生成可预览与可下载的真实 Excel (.xlsx) 多工作表产物",
            "parameters": {"name": "string", "sheets": [{"name": "string", "headers": ["string"], "rows": [["any"]]}]},
        },
    ]
    if delegation_enabled:
        builtin_schemas.extend(
            [
                {
                    "name": "discover_subagents",
                    "description": "按任务关键词动态搜索全平台可用子 Agent",
                    "parameters": {"query": "string"},
                },
                {
                    "name": "delegate_subagent",
                    "description": "按子 Agent 编码或名称动态委派专业子 Agent 执行独立子任务",
                    "parameters": {"agent_code": "string", "task": "string"},
                },
            ]
        )
    if snapshot.get("knowledge_bases"):
        builtin_schemas.append(
            {
                "name": "search_knowledge_base",
                "description": "从已挂载的知识库中混合召回（语义向量 + 关键词 BM25）相关文档片段",
                "parameters": {"query": "string", "kb_code": "string", "top_k": "integer"},
            }
        )
    snap_runtime = snapshot.get("runtime_settings") or {}
    if snap_runtime.get("enable_web_search", True):
        conf = get_config()
        if conf.WEB_SEARCH_ENABLED:
            builtin_schemas.append(
                {
                    "name": "web_search",
                    "description": "联网检索最新公开资料、文档与资讯，返回带来源 URL 的结构化摘要",
                    "parameters": {"query": "string", "max_results": "integer", "time_range": "string"},
                }
            )
        if conf.WEB_FETCH_ENABLED:
            builtin_schemas.append(
                {
                    "name": "fetch_webpage",
                    "description": "抓取指定公开网页 URL 并转换为干净 Markdown 正文（支持分页阅读）",
                    "parameters": {"url": "string", "max_chars": "integer", "start_char": "integer"},
                }
            )
    if snap_runtime.get("enable_code_interpreter", True) and get_config().CODE_INTERPRETER_ENABLED:
        builtin_schemas.append(
            {
                "name": "run_python_analysis",
                "description": "在隔离沙箱中执行 Python 数据分析、清洗计算、制表与图表绘制代码并自动保存产出文件",
                "parameters": {"code": "string", "description": "string", "workspace_files": "object", "timeout_seconds": "integer"},
            }
        )
    builtin_schemas.extend(
        [
            {
                "name": "create_workshop_project",
                "description": "创建长文工坊工程并在后台规划大纲、逐节撰写及合稿导出 .md 与 .docx 书稿",
                "parameters": {"title": "string", "topic_prompt": "string", "doc_type": "string", "target_total_words": "integer"},
            },
            {
                "name": "list_workshop_projects",
                "description": "查询当前用户的长文工坊工程进度、累计字数与产物状态",
                "parameters": {"keyword": "string"},
            },
        ]
    )
    bound_tools = snapshot.get("tools") or []
    all_tool_schemas = builtin_schemas + [
        {
            "name": t.get("code") or t.get("name"),
            "description": t.get("description") or "",
            "parameters": t.get("input_schema_json") or {},
        }
        for t in bound_tools
    ]
    tool_schema_str = json.dumps(all_tool_schemas, ensure_ascii=False)

    history_chunks: list[str] = []
    for m in history_messages[:-1]:
        if m.content_text:
            history_chunks.append(m.content_text)
    history_chunks.extend(t for t in tool_result_texts if t)
    history_text = "\n".join(history_chunks)

    sys_bytes = _estimate_bytes(instructions)
    sys_tokens = _estimate_tokens(instructions)
    tool_bytes = _estimate_bytes(tool_schema_str)
    tool_tokens = _estimate_tokens(tool_schema_str)
    hist_bytes = _estimate_bytes(history_text)
    hist_tokens = _estimate_tokens(history_text)
    input_bytes = _estimate_bytes(user_prompt)
    input_tokens = _estimate_tokens(user_prompt)
    att_stats = attachment_stats or {}
    att_tokens = int(att_stats.get("att_tokens") or 0)
    att_bytes = int(att_stats.get("att_bytes") or 0)
    att_count = int(att_stats.get("att_count") or 0)
    img_tokens = int(att_stats.get("img_tokens") or 0)
    img_bytes = int(att_stats.get("img_bytes") or 0)
    img_count = int(att_stats.get("img_count") or 0)

    return {
        "total_request_bytes": sys_bytes + tool_bytes + hist_bytes + input_bytes + att_bytes + img_bytes,
        "input_limit_tokens": None,
        "output_reserved_tokens": model_cfg.get("max_output_tokens"),
        "system_prompt": {"tokens": sys_tokens, "bytes": sys_bytes},
        "tool_schemas": {"tokens": tool_tokens, "bytes": tool_bytes, "count": len(all_tool_schemas)},
        "history_and_tools": {"tokens": hist_tokens, "bytes": hist_bytes},
        "current_input": {"tokens": input_tokens, "bytes": input_bytes},
        "attachments": {"tokens": att_tokens, "bytes": att_bytes, "count": att_count},
        "images": {"tokens": img_tokens, "bytes": img_bytes, "count": img_count},
    }


def _build_effective_model_settings(
    *,
    provider_type: str,
    model_cfg: dict[str, Any],
    thinking_mode: str,
) -> dict[str, Any]:
    """按当前思考模式与供应商协议拼装安全的 PydanticAI model_settings，避免关闭思考时上游仍空耗推理时间。"""
    settings: dict[str, Any] = {}
    raw_params = model_cfg.get("params") or {}
    if isinstance(raw_params, dict):
        for k, v in raw_params.items():
            if v is not None:
                settings[str(k)] = v

    model_code_lower = str(model_cfg.get("model_code") or "").strip().lower()
    if thinking_mode == ThinkingMode.DISABLED:
        settings["thinking"] = False
        if provider_type == ModelProviderType.OPENAI_COMPATIBLE and any(marker in model_code_lower for marker in ("qwen3", "qwen-3", "qwq")):
            extra_body = dict(settings.get("extra_body") or {})
            extra_body.setdefault("enable_thinking", False)
            settings["extra_body"] = extra_body
    elif thinking_mode == ThinkingMode.ENABLED and bool(model_cfg.get("supports_reasoning")):
        settings["thinking"] = True
    return settings
