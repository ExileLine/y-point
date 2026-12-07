# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 17:22:00
# @Author  : yangyuexiong
# @File    : run_event_cursor.py

"""在事件所属事务内分配连续序号，并同步模型增量写入权限。"""

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import shanghai_now
from app.models.runs.run_event_cursor import RunEventCursor


async def reserve_event_sequences(db: AsyncSession, run_id: str, size: int = 1) -> int:
    """为已完成业务条件校验的事件分配序号并返回批次末尾。"""
    statement = (
        update(RunEventCursor)
        .where(RunEventCursor.run_id == run_id)
        .values(sequence=RunEventCursor.sequence + size)
        .execution_options(synchronize_session=False)
    )
    if (await db.execute(statement)).rowcount != 1:
        raise RuntimeError("运行事件游标缺失")
    return await db.scalar(select(RunEventCursor.sequence).where(RunEventCursor.run_id == run_id))


async def reserve_stream_sequences(db: AsyncSession, run_id: str, lease_token: str, size: int) -> int | None:
    """只锁定游标行并为持有流式租约的模型增量分配序号。"""
    statement = (
        update(RunEventCursor)
        .where(
            RunEventCursor.run_id == run_id,
            RunEventCursor.stream_lease_token == lease_token,
            RunEventCursor.stream_lease_expires_at > shanghai_now(naive=True),
        )
        .values(sequence=RunEventCursor.sequence + size)
        .execution_options(synchronize_session=False)
    )
    if (await db.execute(statement)).rowcount != 1:
        return None
    return await db.scalar(select(RunEventCursor.sequence).where(RunEventCursor.run_id == run_id))


async def set_stream_lease(db: AsyncSession, run_id: str, token: str | None, expires_at: datetime | None) -> None:
    """在已锁定 Run 主行的同一事务更新模型增量写入租约。"""
    await db.execute(
        update(RunEventCursor)
        .where(RunEventCursor.run_id == run_id)
        .values(stream_lease_token=token, stream_lease_expires_at=expires_at)
        .execution_options(synchronize_session=False),
    )
