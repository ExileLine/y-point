# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 13:06:27
# @Author  : yangyuexiong
# @File    : personal_memory.py

"""实现本人记忆的所有权、作用域与并发写入约束。"""

from uuid import uuid4

from sqlalchemy import and_, delete, exists, func, or_, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import MemoryConflictDecision, MemoryScope, MemorySource, MemoryState, MessageRole, RunState
from app.models.identity.admin import Admin
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.sessions.agent_session import AgentSession
from app.models.agents.agent_share import AgentShare
from app.models.base import shanghai_now
from app.models.memory.personal_memory import (
    MemoryExtractionAgent,
    MemoryExtractionJob,
    MemorySettings,
    PersonalMemory,
    PersonalMemoryConflict,
    PersonalMemoryVersion,
)
from app.schemas.memory.personal_memory import (
    MemoryConflictOut,
    MemoryConflictReview,
    MemoryCorrection,
    MemoryExport,
    MemoryExportItem,
    MemoryFields,
    MemoryOut,
    MemoryPage,
    MemoryPreferencesUpdate,
    MemorySettingsOut,
    MemoryVersionOut,
    MemoryVersionPage,
)


def visible_source_run():
    """限定来源运行、会话、账号、Agent 和两条可见对话消息。"""
    active_agent = (
        select(AgentConfig.id)
        .where(
            AgentConfig.id == AgentRun.agent_id,
            AgentConfig.status == 1,
            AgentConfig.is_deleted == 0,
            AgentConfig.enabled.is_(True),
            or_(
                AgentConfig.owner_id == AgentRun.owner_id,
                select(AgentShare.id)
                .where(AgentShare.agent_id == AgentRun.agent_id, AgentShare.user_id == AgentRun.owner_id, AgentShare.is_deleted == 0, AgentShare.status == 1)
                .correlate(AgentRun)
                .exists(),
            ),
        )
        .correlate(AgentRun)
        .exists()
    )
    return and_(
        AgentRun.state == RunState.COMPLETED,
        AgentRun.is_deleted == 0,
        select(Admin.id).where(Admin.id == AgentRun.owner_id, Admin.is_deleted == 0, Admin.status == 1).correlate(AgentRun).exists(),
        select(AgentSession.id)
        .where(
            AgentSession.id == AgentRun.session_id,
            AgentSession.owner_id == AgentRun.owner_id,
            AgentSession.agent_id == AgentRun.agent_id,
            AgentSession.is_deleted == 0,
        )
        .correlate(AgentRun)
        .exists(),
        active_agent,
        *(
            select(AgentRunMessage.id)
            .where(
                AgentRunMessage.run_id == AgentRun.id,
                AgentRunMessage.owner_id == AgentRun.owner_id,
                AgentRunMessage.role == role,
                AgentRunMessage.is_deleted == 0,
            )
            .correlate(AgentRun)
            .exists()
            for role in (MessageRole.USER, MessageRole.ASSISTANT)
        ),
    )


def active_memory():
    """每次读取实时排除已过期或来源失效的衍生记忆。"""
    return or_(
        PersonalMemory.source_run_id.is_(None),
        and_(
            PersonalMemory.expires_at > shanghai_now(naive=True),
            select(AgentRun.id)
            .where(AgentRun.id == PersonalMemory.source_run_id, AgentRun.owner_id == PersonalMemory.owner_id, visible_source_run())
            .correlate(PersonalMemory)
            .exists(),
        ),
    )


def active_conflict():
    """待确认原话沿用提炼内容的到期和来源可见性规则。"""
    return and_(
        PersonalMemoryConflict.expires_at > shanghai_now(naive=True),
        select(AgentRun.id)
        .where(AgentRun.id == PersonalMemoryConflict.source_run_id, AgentRun.owner_id == PersonalMemoryConflict.owner_id, visible_source_run())
        .correlate(PersonalMemoryConflict)
        .exists(),
    )


async def _pending_conflicts(db: AsyncSession, owner_id: int, memory_ids: list[str]) -> dict[str, PersonalMemoryConflict]:
    """批量读取记忆页中仍有效的待确认建议。"""
    if not memory_ids:
        return {}
    query = select(PersonalMemoryConflict).where(
        PersonalMemoryConflict.owner_id == owner_id,
        PersonalMemoryConflict.memory_id.in_(memory_ids),
        active_conflict(),
    )
    return {item.memory_id: item for item in await db.scalars(query)}


def usable_agent(owner_id, agent_id):
    """限定当前账号可使用的启用 Agent。"""
    shared = (
        select(AgentShare.id)
        .where(AgentShare.agent_id == AgentConfig.id, AgentShare.user_id == owner_id, AgentShare.status == 1, AgentShare.is_deleted == 0)
        .correlate(AgentConfig, PersonalMemory)
        .exists()
    )
    return (
        select(AgentConfig.id)
        .where(
            AgentConfig.id == agent_id,
            AgentConfig.enabled.is_(True),
            AgentConfig.status == 1,
            AgentConfig.is_deleted == 0,
            or_(AgentConfig.owner_id == owner_id, shared),
        )
        .correlate_except(AgentConfig)
        .exists()
    )


async def advance_settings(db: AsyncSession, owner_id: int, *, expected_revision: int | None = None) -> MemorySettings:
    """用账号设置行串行化所有记忆变更，并校验集合版本。"""
    dialect = db.get_bind().dialect.name
    if dialect == "mysql":
        statement = mysql_insert(MemorySettings).values(owner_id=owner_id, revision=1)
        statement = statement.on_duplicate_key_update(revision=MemorySettings.revision + 1)
    else:
        insert = pg_insert if dialect == "postgresql" else sqlite_insert
        statement = insert(MemorySettings).values(owner_id=owner_id, revision=1)
        statement = statement.on_conflict_do_update(
            index_elements=[MemorySettings.owner_id],
            set_={
                "revision": MemorySettings.revision + 1,
            },
        )
    await db.execute(statement)
    settings = await db.get(MemorySettings, owner_id, populate_existing=True, with_for_update=True)
    if expected_revision is not None and settings.revision != expected_revision + 1:
        raise CustomException(status_code=409, custom_code=10005, detail="个人记忆已更新，请刷新后重试")
    return settings


async def _available_agents(db: AsyncSession, owner_id: int, ids: set[int]) -> dict[int, str]:
    """批量读取仍可使用的 Agent 名称，避免共享撤权后公开名称。"""
    if not ids:
        return {}
    shared = exists().where(
        AgentShare.agent_id == AgentConfig.id,
        AgentShare.user_id == owner_id,
        AgentShare.status == 1,
        AgentShare.is_deleted == 0,
    )
    rows = await db.execute(
        select(AgentConfig.id, AgentConfig.name).where(
            AgentConfig.id.in_(ids),
            AgentConfig.is_deleted == 0,
            AgentConfig.status == 1,
            AgentConfig.enabled.is_(True),
            or_(AgentConfig.owner_id == owner_id, shared),
        )
    )
    return {agent_id: name for agent_id, name in rows}


def _memory_out(item: PersonalMemory, agents: dict[int, str], conflict: PersonalMemoryConflict | None = None) -> MemoryOut:
    """返回所有者可见内容和当前范围状态。"""
    name = agents.get(item.agent_id)
    return MemoryOut(
        **MemoryVersionOut.model_validate(item).model_dump(),
        id=item.id,
        source=item.source,
        source_run_id=item.source_run_id,
        expires_at=item.expires_at,
        pending_conflict=MemoryConflictOut.model_validate(conflict) if conflict is not None else None,
        agent_name=name,
        state=MemoryState.ACTIVE if item.scope == MemoryScope.ACCOUNT or name is not None else MemoryState.SCOPE_UNAVAILABLE,
    )


async def require_memory(db: AsyncSession, owner_id: int, memory_id: str, *, for_update: bool = False) -> PersonalMemory:
    """以相同的 404 隐藏其他账号的记忆和已删除记录。"""
    statement = select(PersonalMemory).where(PersonalMemory.id == memory_id, PersonalMemory.owner_id == owner_id, active_memory())
    if for_update:
        statement = statement.with_for_update()
    item = await db.scalar(statement)
    if item is None:
        raise CustomException(status_code=404, custom_code=10002, detail="个人记忆不存在")
    return item


async def read_memory(db: AsyncSession, owner_id: int, memory_id: str) -> MemoryOut:
    """查询本人记忆和当前 Agent 范围状态。"""
    item = await require_memory(db, owner_id, memory_id)
    agents = await _available_agents(db, owner_id, {item.agent_id} if item.agent_id is not None else set())
    conflicts = await _pending_conflicts(db, owner_id, [item.id])
    return _memory_out(item, agents, conflicts.get(item.id))


async def list_memories(db: AsyncSession, owner_id: int, page: int, page_size: int) -> MemoryPage:
    """以确定性的最近更新时间顺序分页列出本人记忆。"""
    base = select(PersonalMemory).where(PersonalMemory.owner_id == owner_id, active_memory())
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    result = await db.scalars(base.order_by(PersonalMemory.updated_at.desc(), PersonalMemory.id.desc()).offset((page - 1) * page_size).limit(page_size))
    items = result.all()
    agents = await _available_agents(db, owner_id, {item.agent_id for item in items if item.agent_id is not None})
    conflicts = await _pending_conflicts(db, owner_id, [item.id for item in items])
    return MemoryPage(total=total or 0, items=[_memory_out(item, agents, conflicts.get(item.id)) for item in items])


async def export_memories(db: AsyncSession, owner_id: int) -> MemoryExport:
    """一次查询读取本人的全部当前有效记忆，仅序列化导出契约中的字段。"""
    query = (
        select(PersonalMemory)
        .where(PersonalMemory.owner_id == owner_id, active_memory())
        .order_by(PersonalMemory.updated_at.desc(), PersonalMemory.id.desc())
    )
    rows = await db.scalars(query)
    return MemoryExport(items=[MemoryExportItem.model_validate(item) for item in rows])


async def _scope_agents(db: AsyncSession, owner_id: int, agent_id: int | None) -> dict[int, str]:
    """拒绝把新记忆关联到无权使用的 Agent。"""
    if agent_id is None:
        return {}
    agents = await _available_agents(db, owner_id, {agent_id})
    if agent_id not in agents:
        raise CustomException(status_code=404, custom_code=10002, detail="指定 Agent 当前不可用")
    return agents


async def create_memory(db: AsyncSession, owner_id: int, payload: MemoryFields) -> MemoryOut:
    """为当前账号创建一条手动来源的记忆。"""
    await advance_settings(db, owner_id)
    agents = await _scope_agents(db, owner_id, payload.agent_id)
    item = PersonalMemory(
        id=str(uuid4()),
        owner_id=owner_id,
        updated_at=shanghai_now(naive=True),
        aliases=payload.aliases or None,
        **payload.model_dump(exclude={"aliases"}),
    )
    db.add(item)
    await db.flush()
    return _memory_out(item, agents)


async def settings_for_owner(db: AsyncSession, owner_id: int) -> MemorySettingsOut:
    """读取持久化开关，首次访问返回安全默认值。"""
    settings = await db.get(MemorySettings, owner_id)
    if settings is None:
        return MemorySettingsOut()
    result = MemorySettingsOut.model_validate(settings)
    if not settings.extraction_all_agents:
        query = select(MemoryExtractionAgent.agent_id).where(MemoryExtractionAgent.owner_id == owner_id).order_by(MemoryExtractionAgent.agent_id)
        result.extraction_agent_ids = list(await db.scalars(query))
    return result


async def save_settings(db: AsyncSession, owner_id: int, payload: MemoryPreferencesUpdate) -> MemorySettingsOut:
    """保存两个独立开关，关闭提炼时使旧任务失效。"""
    settings = await advance_settings(db, owner_id, expected_revision=payload.expected_revision)
    previous = (await settings_for_owner(db, owner_id)).extraction_agent_ids
    selected = previous
    if "extraction_agent_ids" in payload.model_fields_set:
        selected = None if payload.extraction_agent_ids is None else sorted(set(payload.extraction_agent_ids))
    if selected == [] and payload.allow_extraction:
        raise CustomException(status_code=422, custom_code=10005, detail="开启指定来源提炼前，请至少选择一个 Agent")
    if selected and (previous != selected or payload.allow_extraction and not settings.allow_extraction):
        if set(await _available_agents(db, owner_id, set(selected))) != set(selected):
            raise CustomException(status_code=404, custom_code=10002, detail="选定的提炼来源包含不可用的 Agent")
    if selected != previous:
        await db.execute(delete(MemoryExtractionAgent).where(MemoryExtractionAgent.owner_id == owner_id))
        db.add_all(MemoryExtractionAgent(owner_id=owner_id, agent_id=agent_id) for agent_id in selected or [])
        settings.extraction_all_agents = selected is None
        if settings.allow_extraction and payload.allow_extraction:
            settings.generation += 1
            settings.extraction_since = shanghai_now(naive=True)
    if settings.allow_extraction and not payload.allow_extraction:
        settings.generation += 1
        settings.extraction_since = None
    if payload.allow_extraction and not settings.allow_extraction:
        settings.extraction_since = shanghai_now(naive=True)
    settings.allow_extraction = payload.allow_extraction
    settings.allow_use = payload.allow_use
    return await settings_for_owner(db, owner_id)


async def _require_current_version(db: AsyncSession, owner_id: int, memory_id: str, expected_version: int) -> PersonalMemory:
    """核对提交时看到的记忆版本。"""
    item = await require_memory(db, owner_id, memory_id, for_update=True)
    if item.version != expected_version:
        raise CustomException(status_code=409, custom_code=10005, detail="记忆版本已更新，请查看最新版本后重试")
    return item


async def correct_memory(db: AsyncSession, owner_id: int, memory_id: str, payload: MemoryCorrection) -> MemoryOut:
    """保存旧版，再发布独立于来源会话和提炼有效期的手工更正。"""
    await advance_settings(db, owner_id)
    item = await _require_current_version(db, owner_id, memory_id, payload.expected_version)
    if item.agent_id == payload.agent_id:
        agents = await _available_agents(db, owner_id, {item.agent_id} if item.agent_id is not None else set())
    else:
        agents = await _scope_agents(db, owner_id, payload.agent_id)
    _replace_memory(db, item, payload)
    await db.execute(delete(PersonalMemoryConflict).where(PersonalMemoryConflict.memory_id == item.id))
    return _memory_out(item, agents)


def _replace_memory(db: AsyncSession, item: PersonalMemory, fields: MemoryFields) -> None:
    """保存旧版并应用本人确认的内容，清除提炼来源和旧向量。"""
    db.add(PersonalMemoryVersion(memory_id=item.id, owner_id=item.owner_id, **MemoryVersionOut.model_validate(item).model_dump()))
    item.title = fields.title
    item.memory_text = fields.memory_text
    if "aliases" in fields.model_fields_set:
        item.aliases = fields.aliases or None
    item.scope = fields.scope
    item.agent_id = fields.agent_id
    item.source = MemorySource.MANUAL
    item.source_run_id = None
    item.expires_at = None
    item.version += 1
    item.embedding = None
    item.embedding_space = None
    item.embedding_available_at = None
    item.updated_at = shanghai_now(naive=True)


async def review_memory_conflict(db: AsyncSession, owner_id: int, memory_id: str, payload: MemoryConflictReview) -> MemoryOut:
    """在账号写锁下核对候选与记忆版本，再采用建议或保留当前内容。"""
    await advance_settings(db, owner_id)
    item = await _require_current_version(db, owner_id, memory_id, payload.expected_version)
    conflict = (await _pending_conflicts(db, owner_id, [item.id])).get(item.id)
    if conflict is None or conflict.id != str(payload.conflict_id):
        raise CustomException(status_code=409, custom_code=10005, detail="待确认建议已变更或失效，请刷新记忆详情")
    agents = await _available_agents(db, owner_id, {item.agent_id} if item.agent_id is not None else set())
    if payload.decision == MemoryConflictDecision.ACCEPT:
        _replace_memory(db, item, MemoryFields(title=item.title, memory_text=conflict.memory_text, scope=item.scope, agent_id=item.agent_id))
    await db.delete(conflict)
    return _memory_out(item, agents)


async def list_versions(db: AsyncSession, owner_id: int, memory_id: str, page: int, page_size: int) -> MemoryVersionPage:
    """分页查询拥有者可见的更正历史。"""
    await require_memory(db, owner_id, memory_id)
    conditions = (PersonalMemoryVersion.owner_id == owner_id, PersonalMemoryVersion.memory_id == memory_id)
    total = await db.scalar(select(func.count(PersonalMemoryVersion.version)).where(*conditions))
    rows = await db.scalars(
        select(PersonalMemoryVersion).where(*conditions).order_by(PersonalMemoryVersion.version.desc()).offset((page - 1) * page_size).limit(page_size)
    )
    return MemoryVersionPage(total=total or 0, items=[MemoryVersionOut.model_validate(row) for row in rows])


async def delete_memory(db: AsyncSession, owner_id: int, memory_id: str, expected_version: int) -> MemorySettingsOut:
    """删除指定记忆及其旧版，使删除前领取的提炼任务失效。"""
    settings = await advance_settings(db, owner_id)
    item = await _require_current_version(db, owner_id, memory_id, expected_version)
    await db.execute(delete(PersonalMemoryConflict).where(PersonalMemoryConflict.memory_id == item.id))
    await db.execute(delete(PersonalMemoryVersion).where(PersonalMemoryVersion.owner_id == owner_id, PersonalMemoryVersion.memory_id == memory_id))
    await db.delete(item)
    settings.generation += 1
    if settings.allow_extraction:
        settings.extraction_since = shanghai_now(naive=True)
    return await settings_for_owner(db, owner_id)


async def clear_memories(db: AsyncSession, owner_id: int, expected_revision: int) -> MemorySettingsOut:
    """物理清除本人记忆与旧版，并在同一事务推进历史边界。"""
    settings = await advance_settings(db, owner_id, expected_revision=expected_revision)
    await db.execute(delete(PersonalMemoryConflict).where(PersonalMemoryConflict.owner_id == owner_id))
    await db.execute(delete(PersonalMemoryVersion).where(PersonalMemoryVersion.owner_id == owner_id))
    await db.execute(delete(PersonalMemory).where(PersonalMemory.owner_id == owner_id))
    now = shanghai_now(naive=True)
    settings.cleared_at = max(settings.cleared_at, now) if settings.cleared_at is not None else now
    settings.generation += 1
    if settings.allow_extraction:
        settings.extraction_since = settings.cleared_at
    await db.execute(delete(MemoryExtractionJob).where(MemoryExtractionJob.owner_id == owner_id))
    return await settings_for_owner(db, owner_id)


async def prune_inactive_memories(db: AsyncSession) -> int:
    """物理清除失效记忆的当前正文与历史正文。"""
    ids = (await db.scalars(select(PersonalMemory.id).where(PersonalMemory.source_run_id.is_not(None), ~active_memory()).limit(100))).all()
    if ids:
        await db.execute(delete(PersonalMemoryVersion).where(PersonalMemoryVersion.memory_id.in_(ids)))
        await db.execute(delete(PersonalMemory).where(PersonalMemory.id.in_(ids)))
    target_exists = select(PersonalMemory.id).where(
        PersonalMemory.id == PersonalMemoryConflict.memory_id,
        PersonalMemory.owner_id == PersonalMemoryConflict.owner_id,
    ).correlate(PersonalMemoryConflict).exists()
    stale_conflicts = select(PersonalMemoryConflict.memory_id).where(or_(~active_conflict(), ~target_exists)).limit(100)
    stale_ids = list(await db.scalars(stale_conflicts))
    if stale_ids:
        await db.execute(delete(PersonalMemoryConflict).where(PersonalMemoryConflict.memory_id.in_(stale_ids), or_(~active_conflict(), ~target_exists)))
    return len(ids)


async def purge_session_memories(db: AsyncSession, owner_id: int, session_id: str) -> None:
    """删除会话时，在事务内清除该来源的正文、旧版和提炼作业。"""
    source_ids = select(AgentRun.id).where(AgentRun.session_id == session_id, AgentRun.owner_id == owner_id)
    scope = (PersonalMemory.owner_id == owner_id, PersonalMemory.source_run_id.in_(source_ids))
    await db.execute(update(MemorySettings).where(MemorySettings.owner_id == owner_id).values(revision=MemorySettings.revision))
    conflicts = await db.execute(
        delete(PersonalMemoryConflict).where(
            PersonalMemoryConflict.owner_id == owner_id,
            or_(PersonalMemoryConflict.source_run_id.in_(source_ids), PersonalMemoryConflict.memory_id.in_(select(PersonalMemory.id).where(*scope))),
        ),
    )
    await db.execute(delete(PersonalMemoryVersion).where(PersonalMemoryVersion.memory_id.in_(select(PersonalMemory.id).where(*scope))))
    removed = await db.execute(delete(PersonalMemory).where(*scope))
    if removed.rowcount or conflicts.rowcount:
        await db.execute(update(MemorySettings).where(MemorySettings.owner_id == owner_id).values(revision=MemorySettings.revision + 1))
    await db.execute(delete(MemoryExtractionJob).where(MemoryExtractionJob.owner_id == owner_id, MemoryExtractionJob.run_id.in_(source_ids)))
