# @Time    : 2026-12-11 20:00:00
# @Author  : yangyuexiong
# @File    : pagination.py

from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def build_page_result(items: list[Any], *, total: int, page: int, page_size: int) -> dict[str, Any]:
    """构建统一的分页返回信封。"""
    safe_page = max(1, int(page))
    safe_size = max(1, int(page_size))
    safe_total = max(0, int(total))
    return {
        "items": items,
        "total": safe_total,
        "page": safe_page,
        "page_size": safe_size,
        "has_more": (safe_page * safe_size) < safe_total,
    }


async def paginate_scalars(
    db: AsyncSession,
    stmt: Select,
    *,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_page_size: int = MAX_PAGE_SIZE,
) -> tuple[list[Any], int, int, int]:
    """对 SQLAlchemy Select 语句执行总数统计与页码分页查询，返回 (rows, total, page, page_size)。"""
    safe_page = max(1, int(page))
    safe_size = max(1, min(int(page_size), max(1, int(max_page_size))))

    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    total = int((await db.execute(count_stmt)).scalar() or 0)

    if total == 0:
        return [], 0, safe_page, safe_size

    rows = (await db.execute(stmt.offset((safe_page - 1) * safe_size).limit(safe_size))).scalars().all()
    return list(rows), total, safe_page, safe_size
