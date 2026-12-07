# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 02:19:12
# @Author  : yangyuexiong
# @File    : workspace_recall.py

"""在已授权的工作区目录内执行关键词与向量混合召回。"""

import json
import math
import re
import unicodedata
from array import array
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import Visibility
from app.models.skills.skill import AgentSkill, Skill
from app.models.tools.tool import AgentTool, UserTool
from app.services.models.embedding_adapter import EMBEDDING_BATCH_SIZE

ROUTING_VECTOR_CACHE_SIZE = 4096
ROUTING_MAX_COLD_VECTORS = 128
ROUTING_KEYWORD_CATALOGS = 8
ROUTING_KEYWORD_CATALOG_SIZE = 1500
ROUTING_KEYWORD_CATALOG_CHARACTERS = 128 * 1024
_vectors: OrderedDict[tuple[str, bytes], array] = OrderedDict()


def _terms(text: str) -> frozenset[str]:
    """统一大小写和全半角，提取英文词及中文二、三字组合。"""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    terms = set(re.findall(r"[a-z]+\d*", normalized))
    for section in re.findall(r"[\u3400-\u9fff]+", normalized):
        for size in (2, 3):
            terms.update(section[index:index + size] for index in range(len(section) - size + 1))
    return frozenset(terms)


_document_terms = lru_cache(maxsize=4096)(_terms)


def _capability_text(member: dict) -> str:
    """从已授权目录提取有界名称、别名、描述和能力摘要。"""
    fields = [member["name"], member.get("description", ""), *member.get("aliases", []), *member.get("capability_notes", [])]
    return " ".join(fields)[:2000]


async def workspace_capability_notes(db: AsyncSession, actor_id: int, agent_ids: list[int]) -> dict[int, list[str]]:
    """批量收集当前用户可查看的技能和自有工具用途，供候选索引使用。"""
    skills = (
        select(AgentSkill.agent_id, Skill.name.label("name"), Skill.description.label("description"))
        .join(Skill, Skill.id == AgentSkill.skill_id)
        .where(
            Skill.is_deleted == 0,
            Skill.enabled.is_(True),
            (Skill.owner_id == actor_id) | (Skill.visibility == Visibility.PUBLIC),
        )
    )
    tools = (
        select(AgentTool.agent_id, func.coalesce(UserTool.display_name, UserTool.name), UserTool.description)
        .join(UserTool, UserTool.id == AgentTool.tool_id)
        .where(
            UserTool.owner_id == actor_id,
            UserTool.is_deleted == 0,
            UserTool.enabled.is_(True),
        )
    )
    notes = defaultdict(list)
    # Both sides of the union bind the IDs, including on SQLite installations
    # with a low bind parameter limit.
    for start in range(0, len(agent_ids), 400):
        batch = agent_ids[start:start + 400]
        rows = await db.execute(
            skills.where(AgentSkill.agent_id.in_(batch)).union(
                tools.where(AgentTool.agent_id.in_(batch)),
            ).order_by("agent_id", "name", "description"),
        )
        for agent_id, name, description in rows:
            if len(notes[agent_id]) < 8:
                notes[agent_id].append(f"{name} {(description or '')[:120]}")
    return dict(notes)


@dataclass
class _KeywordCatalog:
    """保存单个用户当前可路由目录的名称和能力词倒排。"""

    documents: dict[int, str] = field(default_factory=dict)
    postings: dict[str, set[int]] = field(default_factory=dict)

    def reconcile(self, documents: dict[int, str]) -> None:
        """只更新被新增、改写或从授权目录移除的成员。"""
        if documents == self.documents:
            return
        for agent_id, previous in self.documents.items():
            if documents.get(agent_id) == previous:
                continue
            for term in _document_terms(previous):
                ids = self.postings[term]
                ids.remove(agent_id)
                if not ids:
                    del self.postings[term]
        for agent_id, current in documents.items():
            if self.documents.get(agent_id) == current:
                continue
            for term in _document_terms(current):
                self.postings.setdefault(term, set()).add(agent_id)
        self.documents = documents


_keyword_catalogs: OrderedDict[int, _KeywordCatalog] = OrderedDict()


def _keyword_ranking(message: str, texts: list[str], members: list[dict], actor_id: int | None) -> list[int]:
    """在当前授权目录内按倒排词频评分，返回成员序号。"""
    by_id = {member["id"]: index for index, member in enumerate(members)}
    documents = {agent_id: texts[index] for agent_id, index in by_id.items()}
    if (
        actor_id is not None
        and len(documents) <= ROUTING_KEYWORD_CATALOG_SIZE
        and sum(map(len, documents.values())) <= ROUTING_KEYWORD_CATALOG_CHARACTERS
    ):
        catalog = _keyword_catalogs.setdefault(actor_id, _KeywordCatalog())
        _keyword_catalogs.move_to_end(actor_id)
        if len(_keyword_catalogs) > ROUTING_KEYWORD_CATALOGS:
            _keyword_catalogs.popitem(last=False)
    else:
        if actor_id is not None:
            _keyword_catalogs.pop(actor_id, None)
        catalog = _KeywordCatalog()
    catalog.reconcile(documents)
    lexical = defaultdict(float)
    for word in sorted(_terms(message)):
        ids = catalog.postings.get(word)
        if ids and len(ids) <= len(documents) * 0.75:
            weight = math.log((1 + len(members)) / (1 + len(ids)))
            if weight > 0:
                for agent_id in ids:
                    lexical[agent_id] += weight
    return [by_id[agent_id] for agent_id in sorted(lexical, key=lambda agent_id: (-lexical[agent_id], agent_id))]


async def recall_workspace_members(
    message: str,
    members: list[dict],
    embedding_identity: dict,
    embed: Callable[[list[str]], Awaitable[list[list[float]]]],
    *,
    actor_id: int | None,
    top_k: int,
) -> list[dict] | None:
    """复用未变的向量，按语义和词法各保留一部分入围成员。"""
    namespace = json.dumps(embedding_identity, ensure_ascii=False, sort_keys=True)
    texts = [_capability_text(member) for member in members]
    keys = [(namespace, sha256(text.encode()).digest()) for text in texts]
    keyword = _keyword_ranking(message, texts, members, actor_id)
    cached = {}
    missing = {}
    for key, text in zip(keys, texts, strict=True):
        value = _vectors.get(key)
        if value is not None:
            _vectors.move_to_end(key)
            cached[key] = value
        else:
            missing[key] = text
    if len(missing) > ROUTING_MAX_COLD_VECTORS:
        # 先固定词法范围再移除已缓存项，重复问题不会顺延到下一批候选。
        prioritized = dict.fromkeys(keys[index] for index in keyword)
        missing = {key: missing[key] for key in list(prioritized)[:ROUTING_MAX_COLD_VECTORS] if key in missing}
        if not missing and not cached:
            return None
    uncached = list(missing.items())
    for start in range(0, len(uncached), EMBEDDING_BATCH_SIZE):
        batch = uncached[start:start + EMBEDDING_BATCH_SIZE]
        vectors = await embed([text for _, text in batch])
        for (key, _), vector in zip(batch, vectors, strict=True):
            cached[key] = _vectors[key] = array("f", vector)
            _vectors.move_to_end(key)
            if len(_vectors) > ROUTING_VECTOR_CACHE_SIZE:
                _vectors.popitem(last=False)

    (query,) = await embed([message[:2000]])
    semantic = sorted(
        (index for index, key in enumerate(keys) if key in cached),
        key=lambda index: (-math.sumprod(query, cached[keys[index]]), members[index]["id"]),
    )[:top_k]
    indexes = list(dict.fromkeys([*semantic[:top_k - 2], *keyword[:2], *semantic]))[:top_k]
    return [members[index] for index in indexes]


def keyword_workspace_members(message: str, members: list[dict], *, actor_id: int | None, top_k: int) -> list[dict]:
    """从当前授权目录返回词法得分最高的候选。"""
    ranking = _keyword_ranking(message, [_capability_text(member) for member in members], members, actor_id)
    return [members[index] for index in ranking[:top_k]]
