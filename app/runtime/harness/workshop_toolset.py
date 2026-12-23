# @Time    : 2026-12-23 10:24:00
# @Author  : yangyuexiong
# @File    : workshop_toolset.py

"""对话内置长文工坊工具（create_workshop_project / list_workshop_projects），支持从 /chat 一句话启动超长书稿流水线。"""

from typing import Any

from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.admin import Admin
from app.schemas.workshop.workshop import WorkshopProjectCreateIn
from app.services.workshop import workshop_service

_VALID_DOC_TYPES = {"book", "whitepaper", "handbook", "batch_report"}


async def _load_owner(db, owner_id: int | None) -> Admin | None:
    if owner_id is None:
        return None
    return (await db.execute(select(Admin).where(Admin.id == owner_id, Admin.is_deleted == 0))).scalars().first()


async def execute_create_workshop_project_tool(
    *,
    owner_id: int | None,
    title: str,
    topic_prompt: str,
    doc_type: str = "book",
    target_total_words: int = 30000,
    style_guide: str = "",
    auto_start: bool = True,
) -> dict[str, Any]:
    """在后台创建长文工坊工程并立即异步规划大纲与逐节撰写，返回工程 UID 与工作台入口。"""
    clean_title = str(title or "").strip()[:255]
    clean_topic = str(topic_prompt or "").strip()[:20000]
    if not clean_title or not clean_topic:
        return {"ok": False, "error": "书名/标题（title）与创作需求（topic_prompt）不能为空"}

    safe_doc_type = doc_type if doc_type in _VALID_DOC_TYPES else "book"
    safe_words = max(1500, min(int(target_total_words or 30000), 1000000))

    async with AsyncSessionLocal() as db:
        owner = await _load_owner(db, owner_id)
        if not owner:
            return {"ok": False, "error": "当前会话缺少有效操作用户，无法创建长文工程"}
        try:
            proj = await workshop_service.create_project(
                db,
                payload=WorkshopProjectCreateIn(
                    title=clean_title,
                    topic_prompt=clean_topic,
                    doc_type=safe_doc_type,
                    target_total_words=safe_words,
                    style_guide=str(style_guide or "").strip()[:8000],
                    auto_generate_outline=True,
                    auto_start=bool(auto_start),
                ),
                actor=owner,
            )
            uid = proj["project_uid"]
            return {
                "ok": True,
                "project_uid": uid,
                "title": proj["title"],
                "doc_type": proj["doc_type"],
                "target_total_words": proj["target_total_words"],
                "state": proj["state"],
                "workshop_path": f"/workshop?project={uid}",
                "message": (
                    f"已创建长文工坊工程《{proj['title']}》（目标约 {safe_words:,} 字），"
                    "后台正在自动规划多章结构大纲并按小节持久化撰写；完成后将自动合稿导出 .md 与 .docx 并推送到批阅收件箱。"
                ),
            }
        except Exception as exc:
            detail = getattr(exc, "detail", str(exc))
            return {"ok": False, "error": f"创建长文工程失败：{detail}"}


async def execute_list_workshop_projects_tool(
    *,
    owner_id: int | None,
    keyword: str | None = None,
) -> dict[str, Any]:
    """查询当前用户的长文工坊工程列表、撰写进度、累计字数及产物下载状态。"""
    async with AsyncSessionLocal() as db:
        owner = await _load_owner(db, owner_id)
        if not owner:
            return {"ok": False, "error": "当前会话缺少有效操作用户", "projects": []}
        page_res = await workshop_service.list_projects(
            db,
            actor=owner,
            q=(keyword or "").strip() or None,
            page=1,
            page_size=20,
        )
        items = [
            {
                "project_uid": p["project_uid"],
                "title": p["title"],
                "doc_type": p["doc_type"],
                "state": p["state"],
                "completed_sections": p["completed_sections"],
                "total_sections": p["total_sections"],
                "progress_percent": p["progress_percent"],
                "actual_word_count": p["actual_word_count"],
                "target_total_words": p["target_total_words"],
                "markdown_artifact_uid": p["markdown_artifact_uid"],
                "docx_artifact_uid": p["docx_artifact_uid"],
                "workshop_path": f"/workshop?project={p['project_uid']}",
            }
            for p in page_res.get("items", [])
        ]
        return {"ok": True, "total": page_res.get("total", len(items)), "projects": items}
