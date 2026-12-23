# @Time    : 2026-12-23 09:46:00
# @Author  : yangyuexiong
# @File    : workshop_service.py

"""长程作业与超长文档工坊核心编排服务：大纲规划、O(1) 滚动记忆逐节撰写、断点续跑与双格式合稿交付。"""

import asyncio
from contextlib import suppress
from datetime import datetime
import json
import math
import re
from typing import Any

from loguru import logger
import shortuuid
from sqlalchemy import desc, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import (
    ArtifactKind,
    MessageRole,
    MessageState,
    MessageVisibility,
    ModelProviderType,
    RunFailureCode,
    RunKind,
    RunState,
    RunTriggerType,
)
from app.core.permissions import is_platform_admin
from app.db.pagination import build_page_result
from app.db.session import AsyncSessionLocal
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.base import shanghai_now
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.llm.model_config import ModelConfig
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage
from app.models.workshop.workshop_project import WorkshopProject
from app.models.workshop.workshop_section import WorkshopSection
from app.runtime.engine.agent_factory import (
    build_pydantic_ai_model,
    close_pydantic_ai_model,
    resolve_provider_runtime_config,
)
from app.runtime.engine.text_sanitizer import sanitize_llm_output_text
from app.runtime.harness.artifact_toolset import create_binary_run_artifact, create_run_artifact
from app.runtime.harness.web_toolset import execute_web_search
from app.schemas.sessions.session import SessionCreateIn
from app.schemas.workshop.workshop import (
    WorkshopOutlineGenerateIn,
    WorkshopProjectCreateIn,
    WorkshopProjectUpdateIn,
    WorkshopSectionItemIn,
    WorkshopSectionUpdateIn,
)
from app.services.agents.agent_service import assert_can_use_agent, assert_can_use_model
from app.services.knowledge import rag_service
from app.services.sessions import session_service
from app.services.workshop.docx_exporter import (
    DOCX_MIME_TYPE,
    build_extractive_section_summary,
    build_workshop_docx_bytes,
    compile_project_markdown,
    count_effective_words,
    strip_duplicate_leading_heading,
)

_active_tasks: dict[str, asyncio.Task[None]] = {}
_pause_events: dict[str, asyncio.Event] = {}

_DOC_TYPE_TITLES: dict[str, str] = {
    "book": "技术专著 / 长篇书籍",
    "whitepaper": "企业架构白皮书",
    "handbook": "工程实战手册 / SOP",
    "batch_report": "批量专题研究报告",
}

_SAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _fmt_dt(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else None


def _safe_filename(title: str, ext: str) -> str:
    clean = _SAFE_FILENAME_RE.sub("_", (title or "长文合稿").strip()).strip(" ._") or "长文合稿"
    return f"{clean[:80]}{ext}"


def _is_pause_requested(project_uid: str) -> bool:
    ev = _pause_events.get(project_uid)
    return bool(ev and ev.is_set())


def _clear_pause_flag(project_uid: str) -> None:
    ev = _pause_events.get(project_uid)
    if ev is not None:
        ev.clear()


def _request_pause_flag(project_uid: str) -> None:
    ev = _pause_events.get(project_uid)
    if ev is None:
        ev = asyncio.Event()
        _pause_events[project_uid] = ev
    ev.set()


def _has_active_task(project_uid: str) -> bool:
    task = _active_tasks.get(project_uid)
    return bool(task is not None and not task.done())


def _register_background_task(project_uid: str, coro: Any) -> asyncio.Task[None]:
    task = asyncio.create_task(coro, name=f"workshop:{project_uid}")
    _active_tasks[project_uid] = task

    def _on_done(_t: asyncio.Task[None]) -> None:
        if _active_tasks.get(project_uid) is _t:
            _active_tasks.pop(project_uid, None)
        if not _t.cancelled():
            exc = _t.exception()
            if exc is not None:
                logger.exception(f"长文工坊后台任务异常退出: project_uid={project_uid}, err={exc}")

    task.add_done_callback(_on_done)
    return task


async def recover_interrupted_workshop_projects() -> int:
    """服务启动时将上次进程异常退出遗留在运行态的工坊工程与小节安全回退至 paused / pending，保护已完成断点。"""
    async with AsyncSessionLocal() as db:
        proj_rows = (
            await db.execute(
                select(WorkshopProject).where(
                    WorkshopProject.is_deleted == 0,
                    WorkshopProject.state.in_(["running", "generating_outline"]),
                )
            )
        ).scalars().all()
        if not proj_rows:
            return 0
        uids = [p.project_uid for p in proj_rows]
        for proj in proj_rows:
            if proj.total_sections > 0:
                proj.state = "paused"
            else:
                proj.state = "draft"
            proj.current_section_uid = None
        await db.execute(
            update(WorkshopSection)
            .where(
                WorkshopSection.project_uid.in_(uids),
                WorkshopSection.is_deleted == 0,
                WorkshopSection.state == "running",
            )
            .values(state="pending")
        )
        await db.commit()
        logger.info(f"启动恢复长文工坊中断工程: count={len(uids)}, projects={uids}")
        return len(uids)


async def shutdown_workshop_tasks() -> None:
    """应用关闭时优雅中断所有活跃的长文工坊协程，并将对应工程置为 paused 保护断点。"""
    active_items = list(_active_tasks.items())
    for p_uid, task in active_items:
        _request_pause_flag(p_uid)
        if not task.done():
            task.cancel()
    for _p_uid, task in active_items:
        with suppress(asyncio.CancelledError, Exception):
            await task
    _active_tasks.clear()
    _pause_events.clear()


def _serialize_section(sec: WorkshopSection) -> dict[str, Any]:
    return {
        "section_uid": sec.section_uid,
        "project_uid": sec.project_uid,
        "chapter_index": int(sec.chapter_index or 1),
        "chapter_title": sec.chapter_title,
        "section_index": int(sec.section_index or 1),
        "title": sec.title,
        "outline_points": list(sec.outline_points_json or []),
        "target_words": int(sec.target_words or 3000),
        "state": sec.state,
        "content_markdown": sec.content_markdown,
        "rolling_summary": sec.rolling_summary,
        "word_count": int(sec.word_count or 0),
        "retry_count": int(sec.retry_count or 0),
        "error_message": sec.error_message,
        "started_at": _fmt_dt(sec.started_at),
        "finished_at": _fmt_dt(sec.finished_at),
    }


def _serialize_project(
    proj: WorkshopProject,
    *,
    sections: list[WorkshopSection] | None = None,
    artifacts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    total = int(proj.total_sections or 0)
    completed = int(proj.completed_sections or 0)
    progress = int(round((completed / total) * 100)) if total > 0 else 0
    data: dict[str, Any] = {
        "project_uid": proj.project_uid,
        "owner_id": int(proj.owner_id),
        "title": proj.title,
        "topic_prompt": proj.topic_prompt,
        "doc_type": proj.doc_type,
        "style_guide": proj.style_guide or "",
        "glossary": dict(proj.glossary_json or {}),
        "target_total_words": int(proj.target_total_words or 30000),
        "agent_uid": proj.agent_uid,
        "model_uid": proj.model_uid,
        "kb_uids": list(proj.kb_uids_json or []),
        "enable_web_search": bool(proj.enable_web_search),
        "state": proj.state,
        "is_running_locally": _has_active_task(proj.project_uid),
        "total_sections": total,
        "completed_sections": completed,
        "failed_sections": int(proj.failed_sections or 0),
        "actual_word_count": int(proj.actual_word_count or 0),
        "progress_percent": progress,
        "current_section_uid": proj.current_section_uid,
        "session_uid": proj.session_uid,
        "last_run_uid": proj.last_run_uid,
        "markdown_artifact_uid": proj.markdown_artifact_uid,
        "docx_artifact_uid": proj.docx_artifact_uid,
        "error_message": proj.error_message,
        "started_at": _fmt_dt(proj.started_at),
        "finished_at": _fmt_dt(proj.finished_at),
        "create_time": _fmt_dt(proj.create_time),
        "update_time": _fmt_dt(proj.update_time),
    }
    if sections is not None:
        ordered = sorted(sections, key=lambda s: (int(s.section_index or 0), int(s.id or 0)))
        data["sections"] = [_serialize_section(s) for s in ordered]
    if artifacts is not None:
        data["artifacts"] = artifacts
    return data


async def _get_project_with_access(
    db: AsyncSession,
    project_uid: str,
    actor: Admin,
) -> WorkshopProject:
    proj = (
        await db.execute(
            select(WorkshopProject).where(
                WorkshopProject.project_uid == project_uid,
                WorkshopProject.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not proj:
        raise CustomException(status_code=404, detail=f"未找到长文工程 {project_uid}", custom_code=404)
    if not is_platform_admin(actor) and int(proj.owner_id) != int(actor.id):
        raise CustomException(status_code=403, detail="无权访问他人的长文工坊工程", custom_code=403)
    return proj


async def _validate_project_bindings(
    db: AsyncSession,
    *,
    agent_uid: str | None,
    model_uid: str | None,
    kb_uids: list[str] | None,
    actor: Admin,
) -> tuple[str | None, str | None, list[str]]:
    resolved_agent_uid: str | None = None
    if agent_uid:
        ag = (
            await db.execute(
                select(AgentProfile).where(AgentProfile.agent_uid == agent_uid, AgentProfile.is_deleted == 0)
            )
        ).scalars().first()
        if not ag:
            raise CustomException(status_code=404, detail=f"未找到绑定 Agent: {agent_uid}", custom_code=404)
        assert_can_use_agent(ag, actor)
        resolved_agent_uid = ag.agent_uid

    resolved_model_uid: str | None = None
    if model_uid:
        mdl = (
            await db.execute(
                select(ModelConfig).where(ModelConfig.model_uid == model_uid, ModelConfig.is_deleted == 0)
            )
        ).scalars().first()
        if not mdl:
            raise CustomException(status_code=404, detail=f"未找到指定模型: {model_uid}", custom_code=404)
        await assert_can_use_model(db, mdl.model_uid, actor)
        resolved_model_uid = mdl.model_uid

    clean_kbs: list[str] = []
    if kb_uids:
        dedup = list(dict.fromkeys([str(k).strip() for k in kb_uids if str(k).strip()]))
        if dedup:
            rows = (
                await db.execute(
                    select(KnowledgeBase).where(KnowledgeBase.kb_uid.in_(dedup), KnowledgeBase.is_deleted == 0)
                )
            ).scalars().all()
            kb_map = {k.kb_uid: k for k in rows}
            for ku in dedup:
                kb = kb_map.get(ku)
                if not kb:
                    continue
                if is_platform_admin(actor) or kb.owner_id is None or int(kb.owner_id) == int(actor.id) or kb.visibility != "private":
                    clean_kbs.append(ku)
    return resolved_agent_uid, resolved_model_uid, clean_kbs


async def _load_project_sections(db: AsyncSession, project_uid: str) -> list[WorkshopSection]:
    rows = (
        await db.execute(
            select(WorkshopSection)
            .where(WorkshopSection.project_uid == project_uid, WorkshopSection.is_deleted == 0)
            .order_by(WorkshopSection.section_index.asc(), WorkshopSection.id.asc())
        )
    ).scalars().all()
    return list(rows)


def _sync_project_aggregates(proj: WorkshopProject, sections: list[WorkshopSection]) -> None:
    proj.total_sections = len(sections)
    proj.completed_sections = sum(1 for s in sections if s.state == "completed")
    proj.failed_sections = sum(1 for s in sections if s.state == "failed")
    proj.actual_word_count = sum(int(s.word_count or 0) for s in sections if s.state == "completed")


async def _load_project_artifacts(db: AsyncSession, proj: WorkshopProject) -> list[dict[str, Any]]:
    uids = [u for u in (proj.markdown_artifact_uid, proj.docx_artifact_uid) if u]
    if not uids:
        return []
    rows = (
        await db.execute(
            select(RunArtifact)
            .where(RunArtifact.artifact_uid.in_(uids), RunArtifact.is_deleted == 0)
            .order_by(RunArtifact.id.asc())
        )
    ).scalars().all()
    return [
        {
            "artifact_uid": r.artifact_uid,
            "run_uid": r.run_uid,
            "root_run_uid": r.root_run_uid,
            "name": r.name,
            "kind": r.kind,
            "mime_type": r.mime_type,
            "size_bytes": r.size_bytes,
            "state": r.state,
        }
        for r in rows
    ]


async def _resolve_model_and_agent_context(
    db: AsyncSession,
    proj: WorkshopProject,
) -> tuple[AgentProfile | None, str, dict[str, Any]]:
    agent_obj: AgentProfile | None = None
    if proj.agent_uid:
        agent_obj = (
            await db.execute(
                select(AgentProfile).where(AgentProfile.agent_uid == proj.agent_uid, AgentProfile.is_deleted == 0)
            )
        ).scalars().first()
    if agent_obj is None:
        agent_obj = (
            await db.execute(
                select(AgentProfile).where(AgentProfile.is_default.is_(True), AgentProfile.is_deleted == 0)
            )
        ).scalars().first()

    target_model_uid = proj.model_uid or (agent_obj.model_uid if agent_obj else None)
    model_obj: ModelConfig | None = None
    if target_model_uid:
        model_obj = (
            await db.execute(
                select(ModelConfig).where(ModelConfig.model_uid == target_model_uid, ModelConfig.is_deleted == 0)
            )
        ).scalars().first()
    if model_obj is None:
        model_obj = (
            await db.execute(
                select(ModelConfig)
                .where(ModelConfig.is_enabled.is_(True), ModelConfig.is_deleted == 0)
                .order_by(desc(ModelConfig.is_default), ModelConfig.id.asc())
            )
        ).scalars().first()

    if model_obj is None:
        return agent_obj, "yp-demo-multi-agent", {"provider_code": "local_demo", "provider_type": "openai_compatible"}

    prov_cfg = await resolve_provider_runtime_config(model_obj.provider_uid)
    return agent_obj, model_obj.model_code, prov_cfg


async def _run_pydantic_prompt(
    *,
    provider_cfg: dict[str, Any],
    model_code: str,
    system_prompt: str,
    user_prompt: str,
    timeout_seconds: int = 240,
) -> str:
    """使用 PydanticAI 对指定模型执行单次非流式生成并自动关闭底层连接池（便于测试 monkeypatch）。"""
    from pydantic_ai import Agent

    model = build_pydantic_ai_model(
        provider_type=str(provider_cfg.get("provider_type") or ModelProviderType.OPENAI_COMPATIBLE),
        model_code=model_code,
        api_key=str(provider_cfg.get("api_key") or ""),
        base_url=provider_cfg.get("base_url"),
        provider_code=provider_cfg.get("provider_code"),
        timeout_seconds=max(int(provider_cfg.get("timeout_seconds") or 120), timeout_seconds),
        max_retries=int(provider_cfg.get("max_retries") or 1),
        extra_headers=provider_cfg.get("extra_headers") or {},
    )
    try:
        ag = Agent(model=model, instructions=system_prompt)
        res = await asyncio.wait_for(ag.run(user_prompt), timeout=timeout_seconds)
        raw_text = str(getattr(res, "output", "") or "")
        return sanitize_llm_output_text(raw_text).strip()
    finally:
        await close_pydantic_ai_model(model)


async def _invoke_workshop_llm(
    *,
    provider_cfg: dict[str, Any],
    model_code: str,
    system_prompt: str,
    user_prompt: str,
    timeout_seconds: int = 240,
) -> str | None:
    """调用模型生成大纲或小节正文；离线演示模型（local_demo）返回 None 走本地确定性降级。"""
    p_code = str(provider_cfg.get("provider_code") or "")
    if p_code == "local_demo" or model_code == "yp-demo-multi-agent" or not model_code:
        return None
    p_type = str(provider_cfg.get("provider_type") or ModelProviderType.OPENAI_COMPATIBLE)
    allow_keyless = p_type == ModelProviderType.OPENAI_COMPATIBLE and bool(provider_cfg.get("base_url"))
    if not provider_cfg.get("api_key") and not allow_keyless:
        return None
    return await _run_pydantic_prompt(
        provider_cfg=provider_cfg,
        model_code=model_code,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        timeout_seconds=timeout_seconds,
    )


def _compute_default_structure(target_total_words: int, chapter_count: int | None, sections_per_chapter: int | None) -> tuple[int, int, int]:
    """根据目标总字数推导合理的章数、每章小节数与单节目标字数（覆盖 1,500 字至 100 万字）。"""
    safe_total = max(1500, min(int(target_total_words or 30000), 1000000))
    if chapter_count and sections_per_chapter:
        ch = max(1, min(chapter_count, 60))
        sp = max(1, min(sections_per_chapter, 12))
        per_sec = max(500, min(12000, int(round(safe_total / (ch * sp)))))
        return ch, sp, per_sec

    # 每节最佳生成区间：短文档 ~1500~2500 字，中长书 ~3000~5000 字
    ideal_sec_words = 2000 if safe_total <= 12000 else (3200 if safe_total <= 80000 else 5000)
    total_secs = max(3, min(140, int(math.ceil(safe_total / ideal_sec_words))))

    if chapter_count:
        ch = max(1, min(chapter_count, 60))
        sp = max(1, min(12, int(math.ceil(total_secs / ch))))
    elif sections_per_chapter:
        sp = max(1, min(sections_per_chapter, 12))
        ch = max(1, min(60, int(math.ceil(total_secs / sp))))
    else:
        if total_secs <= 6:
            ch = min(3, total_secs)
        elif total_secs <= 20:
            ch = max(3, min(6, int(round(total_secs / 3))))
        else:
            ch = max(6, min(20, int(round(total_secs / 6))))
        sp = max(1, min(10, int(math.ceil(total_secs / ch))))

    per_sec = max(500, min(10000, int(round(safe_total / max(1, ch * sp)))))
    return ch, sp, per_sec


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """从模型输出中稳健提取 JSON 对象（兼容 ```json 代码围栏与前后解释文字）。"""
    text = (raw_text or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    candidate = fenced.group(1) if fenced else text
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None


def _build_offline_outline(
    proj: WorkshopProject,
    ch_count: int,
    sp_count: int,
    per_sec_words: int,
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """为 local_demo 离线模式或 JSON 解析降级生成确定性结构化多章大纲。"""
    glossary = dict(proj.glossary_json or {})
    if not glossary:
        glossary = {
            proj.title[:20]: f"本工程核心研究与实践主题《{proj.title}》的统一架构口径",
            "工程化治理": "涵盖可观测性、稳定性 SLA、权限审计与成本度量的全生命周期规范",
        }
    chapter_themes = [
        "顶层定位与演进边界",
        "核心架构设计与分层模型",
        "关键数据链路与引擎实践",
        "治理体系、安全合规与质量保障",
        "性能调优、成本控制与弹性调度",
        "生产运维、团队协同与落地案例",
    ]
    chapters: list[dict[str, Any]] = []
    for ci in range(1, ch_count + 1):
        theme = chapter_themes[(ci - 1) % len(chapter_themes)]
        ch_title = f"第{ci}章 {theme}"
        secs: list[dict[str, Any]] = []
        for si in range(1, sp_count + 1):
            secs.append(
                {
                    "title": f"{ci}.{si} {theme}关键实践（{si}）",
                    "target_words": per_sec_words,
                    "outline_points": [
                        f"阐明《{proj.title}》在「{theme}」阶段的核心目标与设计权衡",
                        "拆解工程落地步骤、核心配置检查清单与典型反模式避坑",
                        "结合可复用的架构模式给出可量化验收指标与阶段总结",
                    ],
                }
            )
        chapters.append({"chapter_title": ch_title, "sections": secs})
    return glossary, chapters


def _build_offline_section_markdown(
    proj: WorkshopProject,
    sec: WorkshopSection,
    prev_summary: str | None,
) -> str:
    """local_demo 离线模式下的确定性结构化小节正文生成器。"""
    pts = list(sec.outline_points_json or ["核心设计原则", "工程实施路径", "常见反模式与检查清单"])
    lines: list[str] = []
    if prev_summary:
        lines.append(f"承接前文脉络（{prev_summary[:120]}），本节围绕 **{sec.title}** 展开系统化工程拆解。")
    else:
        lines.append(f"本节围绕《{proj.title}》中「{sec.chapter_title}」的 **{sec.title}** 展开系统化阐述。")
    lines.append("")
    for idx, pt in enumerate(pts, start=1):
        lines.extend(
            [
                f"### {idx}. {pt}",
                "",
                f"在生产级落地过程中，围绕「{pt}」必须同时兼顾架构可扩展性、运行时稳定性与长期维护成本。"
                f"结合《{proj.title}》的整体边界要求，推荐采用契约先行、分层解耦与持续观测的工程闭环。",
                "",
                "- **设计基准**：明确输入输出边界、故障隔离域与回滚策略，避免隐式强耦合。",
                "- **执行要点**：通过自动化校验门禁、指标监控与灰度发布控制变更爆炸半径。",
                "",
            ]
        )
    lines.extend(
        [
            "### 工程检查清单",
            "",
            "| 检查维度 | 核心要求 | 验收标准 |",
            "| --- | --- | --- |",
            "| 架构解耦 | 职责边界清晰，无循环依赖 | 模块可独立测试与部署 |",
            "| 可观测性 | 关键链路具备耗时、错误率与审计留痕 | 故障 5 分钟内可定位根因 |",
            "| 成本与弹性 | 资源配额与超时退避机制完备 | 峰值流量下不雪崩 |",
            "",
        ]
    )
    return "\n".join(lines).strip()


def _replace_sections_list(
    proj: WorkshopProject,
    existing_sections: list[WorkshopSection],
    incoming: list[WorkshopSectionItemIn],
) -> tuple[list[WorkshopSection], list[WorkshopSection]]:
    """按 section_uid 保留已完成正文并更新/重排小节列表，返回 (保留/新增小节, 需软删除小节)。"""
    existing_by_uid = {s.section_uid: s for s in existing_sections}
    kept_uids: set[str] = set()
    active_list: list[WorkshopSection] = []

    for idx, item in enumerate(incoming, start=1):
        sec_idx = idx
        existing = existing_by_uid.get(item.section_uid) if item.section_uid else None
        if existing is not None:
            kept_uids.add(existing.section_uid)
            existing.chapter_index = int(item.chapter_index or 1)
            existing.chapter_title = item.chapter_title.strip()
            existing.section_index = sec_idx
            existing.title = item.title.strip()
            existing.outline_points_json = [str(p).strip() for p in (item.outline_points or []) if str(p).strip()]
            existing.target_words = int(item.target_words or 3000)
            active_list.append(existing)
        else:
            new_sec = WorkshopSection(
                section_uid=f"wks_{shortuuid.uuid()[:12]}",
                project_uid=proj.project_uid,
                chapter_index=int(item.chapter_index or 1),
                chapter_title=item.chapter_title.strip(),
                section_index=sec_idx,
                title=item.title.strip(),
                outline_points_json=[str(p).strip() for p in (item.outline_points or []) if str(p).strip()],
                target_words=int(item.target_words or 3000),
                state="pending",
                word_count=0,
                retry_count=0,
            )
            active_list.append(new_sec)

    to_delete = [s for s in existing_sections if s.section_uid not in kept_uids]
    return active_list, to_delete


async def list_projects(
    db: AsyncSession,
    *,
    actor: Admin,
    state: str | None = None,
    doc_type: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """分页查询当前用户的长文工坊工程列表（按更新时间倒序）。"""
    stmt = select(WorkshopProject).where(
        WorkshopProject.is_deleted == 0,
        WorkshopProject.owner_id == int(actor.id),
    )
    if state:
        stmt = stmt.where(WorkshopProject.state == state.strip())
    if doc_type:
        stmt = stmt.where(WorkshopProject.doc_type == doc_type.strip())
    if q and q.strip():
        kw = f"%{q.strip()}%"
        stmt = stmt.where(or_(WorkshopProject.title.ilike(kw), WorkshopProject.topic_prompt.ilike(kw)))

    rows = (await db.execute(stmt.order_by(desc(WorkshopProject.update_time), desc(WorkshopProject.id)))).scalars().all()
    safe_page = max(1, int(page or 1))
    safe_size = max(1, min(int(page_size or 20), 100))
    total = len(rows)
    start = (safe_page - 1) * safe_size
    sliced = rows[start : start + safe_size]
    items = [_serialize_project(p) for p in sliced]
    return build_page_result(items=items, total=total, page=safe_page, page_size=safe_size)


async def get_project_detail(
    db: AsyncSession,
    *,
    project_uid: str,
    actor: Admin,
) -> dict[str, Any]:
    """查询单个长文工坊工程的完整详情、有序章节列表与合稿产物元数据。"""
    proj = await _get_project_with_access(db, project_uid, actor)
    sections = await _load_project_sections(db, proj.project_uid)
    artifacts = await _load_project_artifacts(db, proj)
    return _serialize_project(proj, sections=sections, artifacts=artifacts)


async def create_project(
    db: AsyncSession,
    *,
    payload: WorkshopProjectCreateIn,
    actor: Admin,
) -> dict[str, Any]:
    """创建长文工坊工程，可选附带初始大纲或自动异步规划大纲与启动流水线。"""
    agent_uid, model_uid, kb_uids = await _validate_project_bindings(
        db,
        agent_uid=payload.agent_uid,
        model_uid=payload.model_uid,
        kb_uids=payload.kb_uids,
        actor=actor,
    )
    project_uid = f"wkp_{shortuuid.uuid()[:12]}"
    proj = WorkshopProject(
        project_uid=project_uid,
        owner_id=int(actor.id),
        title=payload.title.strip(),
        topic_prompt=payload.topic_prompt.strip(),
        doc_type=payload.doc_type,
        style_guide=(payload.style_guide or "").strip(),
        glossary_json={str(k).strip(): str(v).strip() for k, v in (payload.glossary or {}).items() if str(k).strip()},
        target_total_words=int(payload.target_total_words or 30000),
        agent_uid=agent_uid,
        model_uid=model_uid,
        kb_uids_json=kb_uids,
        enable_web_search=bool(payload.enable_web_search),
        state="draft",
    )
    db.add(proj)

    sections: list[WorkshopSection] = []
    if payload.sections:
        sections, _ = _replace_sections_list(proj, [], payload.sections)
        for sec in sections:
            db.add(sec)
        proj.state = "outline_ready"
        _sync_project_aggregates(proj, sections)

    await db.commit()
    await db.refresh(proj)

    if payload.auto_generate_outline and not sections:
        proj.state = "generating_outline"
        await db.commit()
        _clear_pause_flag(project_uid)
        _register_background_task(
            project_uid,
            _background_outline_then_optionally_run(
                project_uid=project_uid,
                chapter_count=None,
                sections_per_chapter=None,
                auto_start=bool(payload.auto_start),
            ),
        )
    elif payload.auto_start and sections:
        await start_or_resume_project(db, project_uid=project_uid, actor=actor)
        await db.refresh(proj)
        sections = await _load_project_sections(db, project_uid)

    return _serialize_project(proj, sections=sections, artifacts=[])


async def update_project(
    db: AsyncSession,
    *,
    project_uid: str,
    payload: WorkshopProjectUpdateIn,
    actor: Admin,
) -> dict[str, Any]:
    """更新长文工程基础配置、全局术语表及大纲小节（运行中禁止修改大纲结构）。"""
    proj = await _get_project_with_access(db, project_uid, actor)
    if proj.state in {"running", "generating_outline"} and payload.sections is not None:
        raise CustomException(status_code=409, detail="工程正在运行中，请先暂停后再修改章节大纲", custom_code=409)

    next_agent = payload.agent_uid if payload.agent_uid is not None else proj.agent_uid
    next_model = payload.model_uid if payload.model_uid is not None else proj.model_uid
    next_kbs = payload.kb_uids if payload.kb_uids is not None else list(proj.kb_uids_json or [])
    agent_uid, model_uid, kb_uids = await _validate_project_bindings(
        db,
        agent_uid=next_agent or None,
        model_uid=next_model or None,
        kb_uids=next_kbs,
        actor=actor,
    )

    if payload.title is not None:
        proj.title = payload.title.strip()
    if payload.topic_prompt is not None:
        proj.topic_prompt = payload.topic_prompt.strip()
    if payload.doc_type is not None:
        proj.doc_type = payload.doc_type
    if payload.style_guide is not None:
        proj.style_guide = payload.style_guide.strip()
    if payload.glossary is not None:
        proj.glossary_json = {str(k).strip(): str(v).strip() for k, v in payload.glossary.items() if str(k).strip()}
    if payload.target_total_words is not None:
        proj.target_total_words = int(payload.target_total_words)
    if payload.agent_uid is not None:
        proj.agent_uid = agent_uid
    if payload.model_uid is not None:
        proj.model_uid = model_uid
    if payload.kb_uids is not None:
        proj.kb_uids_json = kb_uids
    if payload.enable_web_search is not None:
        proj.enable_web_search = bool(payload.enable_web_search)

    sections = await _load_project_sections(db, proj.project_uid)
    if payload.sections is not None:
        kept, to_delete = _replace_sections_list(proj, sections, payload.sections)
        for sec in to_delete:
            sec.is_deleted = 1
        for sec in kept:
            if sec.id is None:
                db.add(sec)
        sections = kept
        _sync_project_aggregates(proj, sections)
        if proj.state == "draft" and sections:
            proj.state = "outline_ready"
        elif not sections and proj.state != "running":
            proj.state = "draft"

    await db.commit()
    await db.refresh(proj)
    artifacts = await _load_project_artifacts(db, proj)
    return _serialize_project(proj, sections=sections, artifacts=artifacts)


async def delete_project(
    db: AsyncSession,
    *,
    project_uid: str,
    actor: Admin,
) -> dict[str, Any]:
    """停止活跃任务并逻辑删除长文工坊工程及其所有章节。"""
    proj = await _get_project_with_access(db, project_uid, actor)
    _request_pause_flag(project_uid)
    task = _active_tasks.pop(project_uid, None)
    if task is not None and not task.done():
        task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task

    proj.is_deleted = 1
    proj.state = "paused"
    proj.current_section_uid = None
    await db.execute(
        update(WorkshopSection)
        .where(WorkshopSection.project_uid == project_uid, WorkshopSection.is_deleted == 0)
        .values(is_deleted=1)
    )
    await db.commit()
    return {"project_uid": project_uid, "deleted": True}


async def _do_generate_outline_internal(
    project_uid: str,
    *,
    chapter_count: int | None = None,
    sections_per_chapter: int | None = None,
) -> dict[str, Any]:
    """执行大纲与全局术语表规划的核心逻辑（支持同步接口与后台异步任务复用）。"""
    async with AsyncSessionLocal() as db:
        proj = (
            await db.execute(
                select(WorkshopProject).where(
                    WorkshopProject.project_uid == project_uid,
                    WorkshopProject.is_deleted == 0,
                )
            )
        ).scalars().first()
        if not proj:
            raise CustomException(status_code=404, detail=f"未找到长文工程 {project_uid}", custom_code=404)

        proj.state = "generating_outline"
        proj.error_message = None
        await db.commit()

        ch_cnt, sp_cnt, per_sec_words = _compute_default_structure(
            proj.target_total_words,
            chapter_count,
            sections_per_chapter,
        )
        agent_obj, model_code, provider_cfg = await _resolve_model_and_agent_context(db, proj)

        doc_label = _DOC_TYPE_TITLES.get(proj.doc_type, proj.doc_type)
        agent_persona = (agent_obj.system_prompt or "").strip()[:1200] if agent_obj else ""
        sys_prompt = (
            "你是资深出版总编与企业级技术架构师，负责为超长文档/专著制定严谨、互不重叠、层次递进的完整大纲与统一术语表。\n"
            "你必须严格输出单个合法 JSON 对象（不要输出额外说明文字），格式如下：\n"
            '{\n'
            '  "glossary": {"核心术语": "全书统一定义与使用约束"},\n'
            '  "chapters": [\n'
            '    {\n'
            '      "chapter_title": "第1章 章节主标题",\n'
            '      "sections": [\n'
            '        {"title": "1.1 小节标题", "target_words": 3000, "outline_points": ["要点1", "要点2", "要点3"]}\n'
            '      ]\n'
            '    }\n'
            '  ]\n'
            '}\n'
        )
        if agent_persona:
            sys_prompt = f"{sys_prompt}\n【主笔 Agent 角色设定】\n{agent_persona}"

        user_prompt = (
            f"请为以下{doc_label}规划完整章节目录与核心术语表：\n"
            f"- 标题：{proj.title}\n"
            f"- 目标总字数：约 {proj.target_total_words:,} 字\n"
            f"- 建议结构：约 {ch_cnt} 章，每章约 {sp_cnt} 节，单节目标约 {per_sec_words} 字\n"
            f"- 主题与必覆盖内容：\n{proj.topic_prompt}\n"
        )
        if proj.style_guide:
            user_prompt += f"- 风格与写作红线：\n{proj.style_guide}\n"
        if proj.glossary_json:
            user_prompt += f"- 已有基础术语（请保留并扩充）：{json.dumps(proj.glossary_json, ensure_ascii=False)}\n"

        parsed_obj: dict[str, Any] | None = None
        try:
            raw_out = await _invoke_workshop_llm(
                provider_cfg=provider_cfg,
                model_code=model_code,
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                timeout_seconds=180,
            )
            if raw_out:
                parsed_obj = _extract_json_object(raw_out)
        except Exception as exc:
            logger.warning(f"长文工坊大纲生成调用模型异常，触发结构化降级: project_uid={project_uid}, err={exc}")
            parsed_obj = None

        glossary_merged = dict(proj.glossary_json or {})
        chapters_raw: list[dict[str, Any]] = []
        if parsed_obj and isinstance(parsed_obj.get("chapters"), list) and parsed_obj["chapters"]:
            raw_g = parsed_obj.get("glossary")
            if isinstance(raw_g, dict):
                for k, v in raw_g.items():
                    if str(k).strip() and str(v).strip():
                        glossary_merged[str(k).strip()] = str(v).strip()
            for c_item in parsed_obj["chapters"]:
                if isinstance(c_item, dict) and c_item.get("sections"):
                    chapters_raw.append(c_item)

        if not chapters_raw:
            fallback_glossary, chapters_raw = _build_offline_outline(proj, ch_cnt, sp_cnt, per_sec_words)
            for k, v in fallback_glossary.items():
                glossary_merged.setdefault(k, v)

        # 软删除旧小节并写入新大纲
        await db.execute(
            update(WorkshopSection)
            .where(WorkshopSection.project_uid == project_uid, WorkshopSection.is_deleted == 0)
            .values(is_deleted=1)
        )

        new_sections: list[WorkshopSection] = []
        global_sec_idx = 0
        for ch_idx, ch in enumerate(chapters_raw, start=1):
            ch_title = str(ch.get("chapter_title") or f"第{ch_idx}章").strip()[:255]
            raw_secs = ch.get("sections") or []
            if not isinstance(raw_secs, list):
                continue
            for sec_raw in raw_secs:
                if not isinstance(sec_raw, dict):
                    continue
                global_sec_idx += 1
                s_title = str(sec_raw.get("title") or f"{ch_idx}.{global_sec_idx} 核心内容").strip()[:255]
                raw_pts = sec_raw.get("outline_points") or []
                pts = [str(p).strip() for p in raw_pts if str(p).strip()][:8] if isinstance(raw_pts, list) else []
                tw = int(sec_raw.get("target_words") or per_sec_words)
                tw = max(300, min(30000, tw))
                sec_row = WorkshopSection(
                    section_uid=f"wks_{shortuuid.uuid()[:12]}",
                    project_uid=project_uid,
                    chapter_index=ch_idx,
                    chapter_title=ch_title,
                    section_index=global_sec_idx,
                    title=s_title,
                    outline_points_json=pts,
                    target_words=tw,
                    state="pending",
                    word_count=0,
                    retry_count=0,
                )
                db.add(sec_row)
                new_sections.append(sec_row)

        proj.glossary_json = glossary_merged
        proj.state = "outline_ready" if new_sections else "draft"
        proj.current_section_uid = None
        proj.error_message = None
        _sync_project_aggregates(proj, new_sections)
        await db.commit()
        await db.refresh(proj)
        return _serialize_project(proj, sections=new_sections, artifacts=await _load_project_artifacts(db, proj))


async def _background_outline_then_optionally_run(
    *,
    project_uid: str,
    chapter_count: int | None,
    sections_per_chapter: int | None,
    auto_start: bool,
) -> None:
    try:
        await _do_generate_outline_internal(
            project_uid,
            chapter_count=chapter_count,
            sections_per_chapter=sections_per_chapter,
        )
    except Exception as exc:
        logger.exception(f"后台大纲规划失败: project_uid={project_uid}, err={exc}")
        async with AsyncSessionLocal() as db:
            proj = (
                await db.execute(select(WorkshopProject).where(WorkshopProject.project_uid == project_uid))
            ).scalars().first()
            if proj:
                proj.state = "failed"
                proj.error_message = f"大纲生成失败：{str(exc)[:400]}"
                await db.commit()
        return

    if auto_start and not _is_pause_requested(project_uid):
        await _execute_project_pipeline(project_uid)


async def generate_outline(
    db: AsyncSession,
    *,
    project_uid: str,
    payload: WorkshopOutlineGenerateIn,
    actor: Admin,
) -> dict[str, Any]:
    """触发 AI 大纲与术语表规划（支持同步直接返回大纲或异步后台规划+连跑）。"""
    proj = await _get_project_with_access(db, project_uid, actor)
    if _has_active_task(project_uid) or proj.state in {"running", "generating_outline"}:
        raise CustomException(status_code=409, detail="当前工程已有运行中的任务，请先暂停", custom_code=409)

    _clear_pause_flag(project_uid)
    if payload.run_in_background:
        proj.state = "generating_outline"
        proj.error_message = None
        await db.commit()
        _register_background_task(
            project_uid,
            _background_outline_then_optionally_run(
                project_uid=project_uid,
                chapter_count=payload.chapter_count,
                sections_per_chapter=payload.sections_per_chapter,
                auto_start=bool(payload.auto_start),
            ),
        )
        sections = await _load_project_sections(db, project_uid)
        return _serialize_project(proj, sections=sections, artifacts=await _load_project_artifacts(db, proj))

    detail = await _do_generate_outline_internal(
        project_uid,
        chapter_count=payload.chapter_count,
        sections_per_chapter=payload.sections_per_chapter,
    )
    if payload.auto_start:
        return await start_or_resume_project(db, project_uid=project_uid, actor=actor)
    return detail


def _build_section_writing_prompts(
    *,
    proj: WorkshopProject,
    sections: list[WorkshopSection],
    current: WorkshopSection,
    agent_system_prompt: str,
    kb_context: str,
    web_context: str,
) -> tuple[str, str]:
    """拼装 O(1) 恒定上下文窗口的系统指令与小节撰写提示词（防上下文爆炸与术语漂移）。"""
    doc_label = _DOC_TYPE_TITLES.get(proj.doc_type, proj.doc_type)
    sys_parts = [
        f"你是专业出版级主笔，正在撰写{doc_label}《{proj.title}》。",
        "写作硬性纪律：",
        "1. 严格围绕当前小节提纲展开深度撰写，禁止提前抢写后续章节内容，禁止重复前文已讲透的基础概念；",
        "2. 术语、缩写与口径必须与全局术语表完全一致；",
        "3. 直接输出结构化 Markdown 正文（子标题从 ### 开始，禁止输出寒暄、元解释或「此处省略」等占位符）；",
        "4. 善用工程实践案例、对比表格、关键代码/配置片段、检查清单与反模式总结，确保内容扎实可落地。",
    ]
    if proj.style_guide:
        sys_parts.append(f"【统一文风与约束】\n{proj.style_guide}")
    if agent_system_prompt:
        sys_parts.append(f"【绑定主笔 Agent 专业背景】\n{agent_system_prompt[:1200]}")

    # 1. 全局目录骨架（标注已完成 / 当前撰写 / 待撰写边界）
    toc_lines: list[str] = []
    for s in sections:
        if s.section_uid == current.section_uid:
            mark = "▶ 当前撰写"
        elif s.state == "completed":
            mark = "已完成"
        else:
            mark = "待撰写"
        toc_lines.append(f"- [{mark}] {s.chapter_title} / {s.title}")
    if len(toc_lines) > 60:
        cur_pos = next((i for i, s in enumerate(sections) if s.section_uid == current.section_uid), 0)
        lo = max(0, cur_pos - 18)
        hi = min(len(toc_lines), cur_pos + 22)
        toc_lines = (["...（前序目录略）"] if lo > 0 else []) + toc_lines[lo:hi] + (["...（后续目录略）"] if hi < len(toc_lines) else [])

    # 2. 前序滚动记忆摘要（O(1) 恒定大小）
    prior_completed = [
        s
        for s in sections
        if int(s.section_index or 0) < int(current.section_index or 0) and s.state == "completed"
    ]
    memory_lines: list[str] = []
    if prior_completed:
        recent_summaries = prior_completed[-10:]
        for ps in recent_summaries:
            s_txt = (ps.rolling_summary or "").strip() or f"已完成《{ps.title}》"
            memory_lines.append(f"- {ps.title}：{s_txt}")
        immediate_prev = prior_completed[-1]
        tail_prose = (immediate_prev.content_markdown or "").strip()[-450:]
        if tail_prose:
            memory_lines.append(f"\n【紧邻上一节《{immediate_prev.title}》末尾衔接段】\n{tail_prose}")

    user_parts = [
        f"【全稿核心目标】\n{proj.topic_prompt[:2000]}",
        "【全书目录边界】\n" + "\n".join(toc_lines),
    ]
    if proj.glossary_json:
        user_parts.append(f"【全局统一术语表】\n{json.dumps(proj.glossary_json, ensure_ascii=False)}")
    if memory_lines:
        user_parts.append("【前序已完成章节滚动记忆（请自然承接、切勿重复）】\n" + "\n".join(memory_lines))
    if kb_context:
        user_parts.append(f"【关联知识库参考资料】\n{kb_context}")
    if web_context:
        user_parts.append(f"【联网实时参考资料】\n{web_context}")

    pts_str = "\n".join(f"- {p}" for p in (current.outline_points_json or [])) or "- 按小节主题深入展开"
    user_parts.append(
        f"【本次撰写任务】\n"
        f"- 所属章：{current.chapter_title}\n"
        f"- 本节标题：{current.title}\n"
        f"- 目标篇幅：约 {current.target_words} 字（请充分展开深度细节，切勿敷衍缩短）\n"
        f"- 本节必覆盖提纲要点：\n{pts_str}\n\n"
        f"请直接开始撰写《{current.title}》的完整 Markdown 正文："
    )
    return "\n\n".join(sys_parts), "\n\n".join(user_parts)


async def _gather_section_grounding(
    db: AsyncSession,
    proj: WorkshopProject,
    sec: WorkshopSection,
) -> tuple[str, str]:
    """按需为当前小节检索关联知识库切片与可选联网参考资料（失败不阻断写作）。"""
    kb_ctx = ""
    kb_uids = list(proj.kb_uids_json or [])
    if kb_uids:
        query_text = f"{sec.chapter_title} {sec.title} {' '.join((sec.outline_points_json or [])[:3])}"
        try:
            res = await rag_service.retrieve_from_knowledge_bases(
                db,
                kb_uids=kb_uids,
                query=query_text[:300],
                top_k=4,
            )
            hits = res.get("hits") or []
            if hits:
                chunks = [
                    f"- [{h.get('filename') or h.get('doc_title')}] {str(h.get('content_text') or '')[:420]}"
                    for h in hits[:4]
                ]
                kb_ctx = "\n".join(chunks)
        except Exception as exc:
            logger.warning(f"长文工坊知识库检索跳过: project_uid={proj.project_uid}, err={exc}")

    web_ctx = ""
    if proj.enable_web_search and get_config().WEB_SEARCH_ENABLED:
        try:
            web_res = await execute_web_search(f"{proj.title} {sec.title}"[:120], max_results=3)
            if web_res.get("ok") and web_res.get("results"):
                items = [
                    f"- {r.get('title')}: {str(r.get('snippet') or '')[:260]} ({r.get('url')})"
                    for r in web_res["results"][:3]
                ]
                web_ctx = "\n".join(items)
        except Exception as exc:
            logger.warning(f"长文工坊联网参考跳过: project_uid={proj.project_uid}, err={exc}")
    return kb_ctx, web_ctx


async def _ensure_project_delivery_session(
    db: AsyncSession,
    proj: WorkshopProject,
    owner: Admin,
    agent_obj: AgentProfile | None,
) -> str:
    if proj.session_uid:
        existing = (
            await db.execute(
                select(AgentSession).where(
                    AgentSession.session_uid == proj.session_uid,
                    AgentSession.is_deleted == 0,
                )
            )
        ).scalars().first()
        if existing:
            return existing.session_uid

    sess_data = await session_service.create_session(
        db,
        int(owner.id),
        SessionCreateIn(
            default_agent_uid=agent_obj.agent_uid if agent_obj else None,
            title=f"[长文工坊] {proj.title}"[:64],
        ),
        actor=owner,
    )
    proj.session_uid = sess_data["session_uid"]
    return proj.session_uid


async def _record_workshop_alert_run(
    project_uid: str,
    error_message: str,
) -> None:
    """当长文流水线失败停在断点时，写入一条 FAILED AgentRun 以便 5.1 批阅收件箱立即告警。"""
    async with AsyncSessionLocal() as db:
        proj = (
            await db.execute(select(WorkshopProject).where(WorkshopProject.project_uid == project_uid))
        ).scalars().first()
        if not proj:
            return
        owner = (
            await db.execute(select(Admin).where(Admin.id == proj.owner_id, Admin.is_deleted == 0))
        ).scalars().first()
        if not owner:
            return
        agent_obj, model_code, _ = await _resolve_model_and_agent_context(db, proj)
        session_uid = await _ensure_project_delivery_session(db, proj, owner, agent_obj)
        now = shanghai_now(naive=True)
        run_uid = f"run_wkp_{shortuuid.uuid()[:10]}"
        db.add(
            AgentRun(
                run_uid=run_uid,
                session_uid=session_uid,
                root_run_uid=run_uid,
                agent_uid=agent_obj.agent_uid if agent_obj else "agt_workshop",
                agent_name=agent_obj.name if agent_obj else "长文工坊主笔",
                run_kind=RunKind.ROOT,
                depth=0,
                trigger_type=RunTriggerType.WORKSHOP,
                state=RunState.FAILED,
                failure_code=RunFailureCode.LLM_ERROR,
                error_message=error_message[:1000],
                input_payload_json={
                    "workshop_project_uid": proj.project_uid,
                    "workshop_title": proj.title,
                    "doc_type": proj.doc_type,
                },
                usage_json={"model_code": model_code},
                started_at=proj.started_at or now,
                finished_at=now,
            )
        )
        proj.last_run_uid = run_uid
        await db.commit()


async def export_project_deliverables(
    db: AsyncSession,
    *,
    project_uid: str,
    actor: Admin | None = None,
    mark_completed: bool = False,
) -> dict[str, Any]:
    """将工程全部已完成小节合稿导出为 Markdown 与 Word (.docx) 双格式产物并登记至交付会话与收件箱。"""
    if actor is not None:
        proj = await _get_project_with_access(db, project_uid, actor)
    else:
        proj = (
            await db.execute(
                select(WorkshopProject).where(
                    WorkshopProject.project_uid == project_uid,
                    WorkshopProject.is_deleted == 0,
                )
            )
        ).scalars().first()
        if not proj:
            raise CustomException(status_code=404, detail=f"未找到长文工程 {project_uid}", custom_code=404)

    sections = await _load_project_sections(db, proj.project_uid)
    completed_secs = [s for s in sections if (s.content_markdown or "").strip()]
    if not completed_secs:
        raise CustomException(status_code=400, detail="当前尚无已撰写完成的小节可供合稿导出", custom_code=400)

    owner = (
        await db.execute(select(Admin).where(Admin.id == proj.owner_id, Admin.is_deleted == 0))
    ).scalars().first()
    if not owner:
        raise CustomException(status_code=404, detail="工程归属用户不存在", custom_code=404)

    agent_obj, model_code, _ = await _resolve_model_and_agent_context(db, proj)
    session_uid = await _ensure_project_delivery_session(db, proj, owner, agent_obj)

    full_markdown = compile_project_markdown(proj, sections)
    docx_bytes = build_workshop_docx_bytes(proj, sections)
    total_words = sum(count_effective_words(s.content_markdown) for s in completed_secs)
    now = shanghai_now(naive=True)

    run_uid = f"run_wkp_{shortuuid.uuid()[:10]}"
    msg_uid = f"msg_wkp_{shortuuid.uuid()[:10]}"
    summary_md = (
        f"### 《{proj.title}》长文合稿已完成交付\n\n"
        f"- **文档类型**：{_DOC_TYPE_TITLES.get(proj.doc_type, proj.doc_type)}\n"
        f"- **完成进度**：{len(completed_secs)} / {len(sections)} 节\n"
        f"- **累计有效字数**：约 **{total_words:,}** 字\n"
        f"- **交付产物**：已生成完整 Markdown（`.md`）与规范排版 Word 书稿（`.docx`），支持直接在线预览与下载。\n"
    )

    # 计算当前归档会话下一个消息序号
    last_seq = (
        await db.execute(
            select(SessionMessage.seq)
            .where(SessionMessage.session_uid == session_uid)
            .order_by(desc(SessionMessage.seq))
            .limit(1)
        )
    ).scalar_one_or_none()
    next_seq = int(last_seq or 0) + 1

    db.add(
        AgentRun(
            run_uid=run_uid,
            session_uid=session_uid,
            root_run_uid=run_uid,
            agent_uid=agent_obj.agent_uid if agent_obj else "agt_workshop",
            agent_name=agent_obj.name if agent_obj else "长文工坊主笔",
            run_kind=RunKind.ROOT,
            depth=0,
            trigger_type=RunTriggerType.WORKSHOP,
            state=RunState.COMPLETED,
            output_summary=summary_md[:600],
            input_payload_json={
                "workshop_project_uid": proj.project_uid,
                "workshop_title": proj.title,
                "doc_type": proj.doc_type,
                "completed_sections": len(completed_secs),
                "total_sections": len(sections),
                "actual_word_count": total_words,
            },
            usage_json={"model_code": model_code},
            started_at=proj.started_at or now,
            finished_at=now,
        )
    )
    db.add(
        SessionMessage(
            message_uid=msg_uid,
            session_uid=session_uid,
            root_run_uid=run_uid,
            run_uid=run_uid,
            seq=next_seq,
            role=MessageRole.ASSISTANT,
            visibility=MessageVisibility.PUBLIC,
            state=MessageState.COMPLETED,
            content_text=summary_md,
        )
    )
    await db.commit()

    md_art = await create_run_artifact(
        session_uid=session_uid,
        root_run_uid=run_uid,
        run_uid=run_uid,
        message_uid=msg_uid,
        name=_safe_filename(proj.title, ".md"),
        content_text=full_markdown,
        kind=ArtifactKind.MARKDOWN,
        mime_type="text/markdown",
        metadata={"workshop_project_uid": proj.project_uid, "word_count": total_words},
    )
    docx_art = await create_binary_run_artifact(
        session_uid=session_uid,
        root_run_uid=run_uid,
        run_uid=run_uid,
        message_uid=msg_uid,
        name=_safe_filename(proj.title, ".docx"),
        raw_bytes=docx_bytes,
        kind=ArtifactKind.FILE,
        mime_type=DOCX_MIME_TYPE,
        metadata={"workshop_project_uid": proj.project_uid, "word_count": total_words},
    )

    proj.last_run_uid = run_uid
    proj.markdown_artifact_uid = md_art["artifact_uid"]
    proj.docx_artifact_uid = docx_art["artifact_uid"]
    proj.actual_word_count = total_words
    if mark_completed:
        proj.state = "completed"
        proj.current_section_uid = None
        proj.finished_at = now
        proj.error_message = None
    await db.commit()
    await db.refresh(proj)

    return _serialize_project(
        proj,
        sections=sections,
        artifacts=await _load_project_artifacts(db, proj),
    )


async def _write_single_section_core(
    proj: WorkshopProject,
    sections: list[WorkshopSection],
    target: WorkshopSection,
    *,
    agent_obj: AgentProfile | None,
    model_code: str,
    provider_cfg: dict[str, Any],
    db: AsyncSession,
) -> str:
    """为单个小节拼装滚动上下文并调用模型生成正文（带最多 2 次自动重试）。"""
    kb_ctx, web_ctx = await _gather_section_grounding(db, proj, target)
    sys_prompt, user_prompt = _build_section_writing_prompts(
        proj=proj,
        sections=sections,
        current=target,
        agent_system_prompt=(agent_obj.system_prompt or "") if agent_obj else "",
        kb_context=kb_ctx,
        web_context=web_ctx,
    )

    last_exc: Exception | None = None
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        try:
            raw_out = await _invoke_workshop_llm(
                provider_cfg=provider_cfg,
                model_code=model_code,
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                timeout_seconds=240,
            )
            if raw_out is None:
                prior = [
                    s
                    for s in sections
                    if int(s.section_index or 0) < int(target.section_index or 0) and s.state == "completed"
                ]
                prev_sum = prior[-1].rolling_summary if prior else None
                return _build_offline_section_markdown(proj, target, prev_sum)
            cleaned = strip_duplicate_leading_heading(raw_out, target.title)
            if not cleaned:
                raise RuntimeError("模型返回空正文")
            return cleaned
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt < max_attempts:
                await asyncio.sleep(min(3.0, 0.5 * attempt))
            else:
                break
    raise RuntimeError(str(last_exc or "小节撰写失败"))


async def _execute_project_pipeline(project_uid: str) -> None:
    """长文工坊后台逐节撰写主循环：每节独立落盘 Checkpoint，支持安全暂停与失败断点续跑。"""
    try:
        async with AsyncSessionLocal() as db:
            proj = (
                await db.execute(
                    select(WorkshopProject).where(
                        WorkshopProject.project_uid == project_uid,
                        WorkshopProject.is_deleted == 0,
                    )
                )
            ).scalars().first()
            if not proj:
                return
            agent_obj, model_code, provider_cfg = await _resolve_model_and_agent_context(db, proj)
            if not proj.started_at:
                proj.started_at = shanghai_now(naive=True)
            proj.state = "running"
            proj.error_message = None
            await db.commit()

        while True:
            if _is_pause_requested(project_uid):
                async with AsyncSessionLocal() as db:
                    proj = (
                        await db.execute(select(WorkshopProject).where(WorkshopProject.project_uid == project_uid))
                    ).scalars().first()
                    if proj and proj.is_deleted == 0:
                        proj.state = "paused"
                        proj.current_section_uid = None
                        await db.commit()
                return

            async with AsyncSessionLocal() as db:
                proj = (
                    await db.execute(
                        select(WorkshopProject).where(
                            WorkshopProject.project_uid == project_uid,
                            WorkshopProject.is_deleted == 0,
                        )
                    )
                ).scalars().first()
                if not proj:
                    return
                sections = await _load_project_sections(db, project_uid)
                next_sec = next((s for s in sections if s.state in {"pending", "failed"}), None)
                if next_sec is None:
                    break

                now = shanghai_now(naive=True)
                proj.state = "running"
                proj.current_section_uid = next_sec.section_uid
                next_sec.state = "running"
                next_sec.started_at = now
                next_sec.error_message = None
                await db.commit()

                try:
                    content_md = await _write_single_section_core(
                        proj,
                        sections,
                        next_sec,
                        agent_obj=agent_obj,
                        model_code=model_code,
                        provider_cfg=provider_cfg,
                        db=db,
                    )
                    next_sec.content_markdown = content_md
                    next_sec.word_count = count_effective_words(content_md)
                    next_sec.rolling_summary = build_extractive_section_summary(next_sec.title, content_md)
                    next_sec.state = "completed"
                    next_sec.finished_at = shanghai_now(naive=True)
                    next_sec.error_message = None
                    _sync_project_aggregates(proj, sections)
                    await db.commit()
                except asyncio.CancelledError:
                    next_sec.state = "pending"
                    proj.state = "paused"
                    proj.current_section_uid = None
                    await db.commit()
                    return
                except Exception as exc:
                    err_str = f"{type(exc).__name__}: {str(exc)}"[:600]
                    next_sec.state = "failed"
                    next_sec.retry_count = int(next_sec.retry_count or 0) + 1
                    next_sec.error_message = err_str
                    next_sec.finished_at = shanghai_now(naive=True)
                    _sync_project_aggregates(proj, sections)
                    proj.state = "failed"
                    proj.current_section_uid = None
                    proj.error_message = f"小节《{next_sec.title}》生成失败：{err_str}"
                    await db.commit()
                    await _record_workshop_alert_run(project_uid, proj.error_message)
                    return

        # 全部待撰写小节已完成 -> 自动合稿导出 Markdown + Word (.docx) 并入驻收件箱
        async with AsyncSessionLocal() as db:
            await export_project_deliverables(db, project_uid=project_uid, actor=None, mark_completed=True)
    except asyncio.CancelledError:
        async with AsyncSessionLocal() as db:
            proj = (
                await db.execute(select(WorkshopProject).where(WorkshopProject.project_uid == project_uid))
            ).scalars().first()
            if proj and proj.is_deleted == 0 and proj.state == "running":
                proj.state = "paused"
                proj.current_section_uid = None
                await db.commit()
    except Exception as exc:
        logger.exception(f"长文工坊流水线未捕获异常: project_uid={project_uid}, err={exc}")
        async with AsyncSessionLocal() as db:
            proj = (
                await db.execute(select(WorkshopProject).where(WorkshopProject.project_uid == project_uid))
            ).scalars().first()
            if proj and proj.is_deleted == 0:
                proj.state = "failed"
                proj.current_section_uid = None
                proj.error_message = f"流水线执行异常：{str(exc)[:500]}"
                await db.commit()


async def start_or_resume_project(
    db: AsyncSession,
    *,
    project_uid: str,
    actor: Admin,
) -> dict[str, Any]:
    """启动或从上次断点（首个 pending / failed 小节）续跑长文撰写流水线。"""
    proj = await _get_project_with_access(db, project_uid, actor)
    sections = await _load_project_sections(db, proj.project_uid)
    if not sections:
        raise CustomException(status_code=400, detail="请先规划或添加至少一个小节大纲后再启动撰写", custom_code=400)
    if _has_active_task(project_uid):
        return _serialize_project(proj, sections=sections, artifacts=await _load_project_artifacts(db, proj))

    has_remaining = any(s.state in {"pending", "failed"} for s in sections)
    if not has_remaining:
        return await export_project_deliverables(db, project_uid=project_uid, actor=actor, mark_completed=True)

    _clear_pause_flag(project_uid)
    proj.state = "running"
    proj.error_message = None
    if not proj.started_at:
        proj.started_at = shanghai_now(naive=True)
    await db.commit()

    _register_background_task(project_uid, _execute_project_pipeline(project_uid))
    return _serialize_project(proj, sections=sections, artifacts=await _load_project_artifacts(db, proj))


async def pause_project(
    db: AsyncSession,
    *,
    project_uid: str,
    actor: Admin,
) -> dict[str, Any]:
    """请求安全暂停正在运行的长文工程（保护已完成小节，支持随时断点续跑）。"""
    proj = await _get_project_with_access(db, project_uid, actor)
    _request_pause_flag(project_uid)
    task = _active_tasks.get(project_uid)
    if task is not None and not task.done():
        task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(asyncio.shield(task), timeout=2.0)

    await db.refresh(proj)
    if proj.state in {"running", "generating_outline"}:
        proj.state = "paused" if proj.total_sections > 0 else "draft"
        proj.current_section_uid = None
        await db.execute(
            update(WorkshopSection)
            .where(WorkshopSection.project_uid == project_uid, WorkshopSection.state == "running")
            .values(state="pending")
        )
        await db.commit()

    sections = await _load_project_sections(db, project_uid)
    return _serialize_project(proj, sections=sections, artifacts=await _load_project_artifacts(db, proj))


async def update_section(
    db: AsyncSession,
    *,
    project_uid: str,
    section_uid: str,
    payload: WorkshopSectionUpdateIn,
    actor: Admin,
) -> dict[str, Any]:
    """手动编辑单个小节的提纲要点、目标字数或正文 Markdown，并同步刷新累计字数与滚动摘要。"""
    proj = await _get_project_with_access(db, project_uid, actor)
    sections = await _load_project_sections(db, project_uid)
    target = next((s for s in sections if s.section_uid == section_uid), None)
    if not target:
        raise CustomException(status_code=404, detail=f"未找到小节 {section_uid}", custom_code=404)
    if target.state == "running":
        raise CustomException(status_code=409, detail="该小节正在撰写中，请稍候或先暂停工程", custom_code=409)

    if payload.chapter_index is not None:
        target.chapter_index = int(payload.chapter_index)
    if payload.chapter_title is not None:
        target.chapter_title = payload.chapter_title.strip()
    if payload.title is not None:
        target.title = payload.title.strip()
    if payload.outline_points is not None:
        target.outline_points_json = [str(p).strip() for p in payload.outline_points if str(p).strip()]
    if payload.target_words is not None:
        target.target_words = int(payload.target_words)
    if payload.content_markdown is not None:
        clean_md = payload.content_markdown.strip()
        target.content_markdown = clean_md or None
        target.word_count = count_effective_words(clean_md)
        target.rolling_summary = build_extractive_section_summary(target.title, clean_md) if clean_md else None
        if clean_md:
            target.state = "completed"
            target.finished_at = shanghai_now(naive=True)
            target.error_message = None
        else:
            target.state = "pending"
    if payload.state is not None:
        target.state = payload.state

    _sync_project_aggregates(proj, sections)
    await db.commit()
    await db.refresh(proj)
    return _serialize_project(proj, sections=sections, artifacts=await _load_project_artifacts(db, proj))


async def regenerate_section(
    db: AsyncSession,
    *,
    project_uid: str,
    section_uid: str,
    actor: Admin,
) -> dict[str, Any]:
    """按最新提纲与前序滚动记忆单独重写指定小节。"""
    proj = await _get_project_with_access(db, project_uid, actor)
    if _has_active_task(project_uid) or proj.state in {"running", "generating_outline"}:
        raise CustomException(status_code=409, detail="请先暂停正在运行的流水线后再单节重写", custom_code=409)

    sections = await _load_project_sections(db, project_uid)
    target = next((s for s in sections if s.section_uid == section_uid), None)
    if not target:
        raise CustomException(status_code=404, detail=f"未找到小节 {section_uid}", custom_code=404)

    agent_obj, model_code, provider_cfg = await _resolve_model_and_agent_context(db, proj)
    target.state = "running"
    target.started_at = shanghai_now(naive=True)
    target.error_message = None
    await db.commit()

    try:
        content_md = await _write_single_section_core(
            proj,
            sections,
            target,
            agent_obj=agent_obj,
            model_code=model_code,
            provider_cfg=provider_cfg,
            db=db,
        )
        target.content_markdown = content_md
        target.word_count = count_effective_words(content_md)
        target.rolling_summary = build_extractive_section_summary(target.title, content_md)
        target.state = "completed"
        target.finished_at = shanghai_now(naive=True)
        target.error_message = None
        _sync_project_aggregates(proj, sections)
        await db.commit()
    except Exception as exc:
        target.state = "failed"
        target.retry_count = int(target.retry_count or 0) + 1
        target.error_message = str(exc)[:600]
        _sync_project_aggregates(proj, sections)
        await db.commit()
        raise CustomException(status_code=500, detail=f"单节重写失败：{exc}", custom_code=500) from exc

    await db.refresh(proj)
    return _serialize_project(proj, sections=sections, artifacts=await _load_project_artifacts(db, proj))
