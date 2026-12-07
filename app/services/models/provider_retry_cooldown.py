# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 10:24:55
# @Author  : yangyuexiong
# @File    : provider_retry_cooldown.py

"""在供应商连接与操作范围内中止短暂故障的请求放大。"""

from datetime import datetime, timedelta

from sqlalchemy import case, delete, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import UpstreamRetryOperation
from app.models.base import shanghai_now
from app.models.models.provider_retry_cooldown import ProviderRetryCooldown

COOLDOWN_LIMIT_SECONDS = 120
RECOVERY_PROBE_SECONDS = 30


class UpstreamCoolingDown(Exception):
    """公开脱敏故障状态，调用方可区分上游响应与本地拒绝。"""

    def __init__(self, status_code: int, retry_after: float) -> None:
        """保留 HTTP 类别和冷却剩余时间，不包含上游正文。"""
        super().__init__("供应商操作正在冷却")
        self.status_code = status_code
        self.retry_after = retry_after


async def claim_recovery_probe(db: AsyncSession, provider_id: int, operation: UpstreamRetryOperation) -> datetime | None:
    """正常时直接放行，冷却到期时按 CAS 放行一个恢复探测。"""
    row = await db.get(ProviderRetryCooldown, (provider_id, operation))
    if row is None:
        return None
    now = shanghai_now(naive=True)
    remaining = (row.blocked_until - now).total_seconds()
    if remaining > 0:
        raise UpstreamCoolingDown(row.upstream_status, remaining)
    until = now + timedelta(seconds=RECOVERY_PROBE_SECONDS)
    changed = await db.execute(
        update(ProviderRetryCooldown)
        .where(
            ProviderRetryCooldown.provider_id == provider_id,
            ProviderRetryCooldown.operation == operation,
            ProviderRetryCooldown.blocked_until <= now,
        )
        .values(blocked_until=until)
        .execution_options(synchronize_session=False),
    )
    if changed.rowcount != 1:
        raise UpstreamCoolingDown(row.upstream_status, RECOVERY_PROBE_SECONDS)
    return until


async def finish_recovery_probe(db: AsyncSession, provider_id: int, operation: UpstreamRetryOperation, probe: datetime) -> None:
    """只释放本次探测持有的窗口，其他请求延长的冷却保持有效。"""
    await db.execute(
        delete(ProviderRetryCooldown).where(
            ProviderRetryCooldown.provider_id == provider_id,
            ProviderRetryCooldown.operation == operation,
            ProviderRetryCooldown.blocked_until == probe,
        ),
    )


async def open_cooldown(
    db: AsyncSession,
    provider_id: int,
    operation: UpstreamRetryOperation,
    status: int,
    delay: float,
    *,
    now: datetime | None = None,
) -> None:
    """并发记录冷却时保留较晚的截止时间，最长两分钟。"""
    until = (now or shanghai_now(naive=True)) + timedelta(seconds=min(COOLDOWN_LIMIT_SECONDS, delay))
    table = ProviderRetryCooldown.__table__
    values = {
        "provider_id": provider_id,
        "operation": operation,
        "upstream_status": status,
        "blocked_until": until,
    }
    if db.bind.dialect.name == "mysql":
        statement = mysql_insert(table).values(**values)
        statement = statement.on_duplicate_key_update(
            [
                ("upstream_status", case((table.c.blocked_until < until, status), else_=table.c.upstream_status)),
                ("blocked_until", case((table.c.blocked_until < until, until), else_=table.c.blocked_until)),
            ],
        )
    else:
        insert = postgres_insert if db.bind.dialect.name == "postgresql" else sqlite_insert
        statement = (
            insert(table)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[table.c.provider_id, table.c.operation],
                set_={
                    "upstream_status": status,
                    "blocked_until": until,
                },
                where=table.c.blocked_until < until,
            )
        )
    await db.execute(statement)
