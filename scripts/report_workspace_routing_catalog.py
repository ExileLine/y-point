# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 07:51:07
# @Author  : yangyuexiong
# @File    : report_workspace_routing_catalog.py

"""输出当前数据库中活跃用户的工作区路由目录规模分布。"""

import asyncio
import json
from collections import Counter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_config
from app.core.enums import ModelCapability
from app.models.identity.admin import Admin
from app.models.models.model_catalog import ModelCatalog
from app.services.workspace.workspace_dispatch import workspace_route_candidate_query


async def main() -> None:
    """按正式派发条件统计候选数量，并仅输出聚合结果。"""
    engine = create_async_engine(get_config().database_url)
    sessions = async_sessionmaker(engine)
    try:
        async with sessions() as db:
            owners = list(await db.scalars(select(Admin.id).where(Admin.status == 1, Admin.is_deleted == 0)))
            distribution: Counter[int] = Counter()
            for owner_id in owners:
                statement = workspace_route_candidate_query(owner_id).with_only_columns(
                    ModelCatalog.verified_capabilities,
                    maintain_column_froms=True,
                )
                capabilities = await db.scalars(statement)
                count = sum(ModelCapability.TEXT in (values or []) for values in capabilities)
                distribution[count] += 1
        report = {
            "active_users": len(owners),
            "users_by_candidate_count": dict(sorted(distribution.items())),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
