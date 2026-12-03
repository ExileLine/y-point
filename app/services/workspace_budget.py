# -*- coding: utf-8 -*-
# @Time    : 2026-12-03 14:18:00
# @Author  : yangyuexiong
# @File    : workspace_budget.py

"""为路由、成员运行和汇总提供统一的持久化模型额度。"""

from decimal import Decimal, ROUND_UP

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.models.model_catalog import ModelCatalog
from app.models.workspace_thread import WorkspaceThread, WorkspaceTurnBudget


class WorkspaceBudgetExceeded(Exception):
    """整轮额度已耗尽，或当前模型缺少计算限额所需的配置。"""


async def initialize_workspace_budget(db: AsyncSession, thread_id: str, turn: int, *, before_claim: bool = False) -> bool:
    """持有主对话写锁时初始化预算，路由阶段先校验当前版本再锁定。"""
    if before_claim:
        locked = await db.execute(
            update(WorkspaceThread)
            .where(WorkspaceThread.id == thread_id, WorkspaceThread.version == turn, WorkspaceThread.is_deleted == 0, WorkspaceThread.archived.is_(False))
            .values(updated_at=WorkspaceThread.updated_at)
            .execution_options(synchronize_session=False),
        )
        if not locked.rowcount:
            return False
    if await db.get(WorkspaceTurnBudget, (thread_id, turn)) is None:
        config = get_config()
        db.add(WorkspaceTurnBudget(
            thread_id=thread_id,
            turn=turn,
            max_calls=config.WORKSPACE_CHAT_MAX_MODEL_CALLS,
            max_tokens=config.WORKSPACE_CHAT_MAX_RESERVED_TOKENS,
            max_cost=config.WORKSPACE_CHAT_MAX_RESERVED_COST,
            currency=config.WORKSPACE_CHAT_BUDGET_CURRENCY,
        ))
        await db.flush()
    return True


async def reserve_workspace_model(db: AsyncSession, identity: tuple[str, int], model: ModelCatalog | None, *, routing: bool = False) -> None:
    """先预留再发请求，失败和进程退出后的不确定请求也保留额度。"""
    budget = await db.get(WorkspaceTurnBudget, identity)
    if budget is None:
        if routing:
            raise WorkspaceBudgetExceeded("工作区路由额度不可用")
        return
    tokens = model.context_window if model is not None else None
    # 输入与输出分别按窗口保守预留，避免依赖供应商是否将输出计入窗口。
    if not tokens and (budget.max_tokens is not None or budget.max_cost is not None):
        raise WorkspaceBudgetExceeded("模型缺少可用于整轮预算的上下文窗口")
    cost = Decimal(0)
    if model is not None and tokens and model.price_currency == budget.currency and model.input_price is not None and model.output_price is not None:
        cost = (Decimal(tokens) * (model.input_price + model.output_price) / 1_000_000).quantize(Decimal("0.000000000001"), rounding=ROUND_UP)
    elif budget.max_cost is not None:
        raise WorkspaceBudgetExceeded("模型缺少可用于整轮预算的同币种价格")
    tokens = 2 * (tokens or 0)
    reserved_cost = WorkspaceTurnBudget.reserved_cost + cost
    if db.bind.dialect.name == "sqlite":
        # SQLite 以浮点存储 Numeric，按列精度归整后再比较，避免边界额度被浮点余量提前拒绝。
        reserved_cost = func.round(reserved_cost, 12)
    conditions = [
        WorkspaceTurnBudget.thread_id == identity[0],
        WorkspaceTurnBudget.turn == identity[1],
        WorkspaceTurnBudget.calls < WorkspaceTurnBudget.max_calls,
        or_(WorkspaceTurnBudget.max_tokens.is_(None), WorkspaceTurnBudget.reserved_tokens + tokens <= WorkspaceTurnBudget.max_tokens),
        or_(WorkspaceTurnBudget.max_cost.is_(None), reserved_cost <= WorkspaceTurnBudget.max_cost),
    ]
    if routing:
        conditions.append(
            select(WorkspaceThread.id)
            .where(
                WorkspaceThread.id == identity[0],
                WorkspaceThread.version == identity[1],
                WorkspaceThread.is_deleted == 0,
                WorkspaceThread.archived.is_(False),
            )
            .exists(),
        )
    reserved = await db.execute(
        update(WorkspaceTurnBudget).where(*conditions)
        .values(
            calls=WorkspaceTurnBudget.calls + 1,
            reserved_tokens=WorkspaceTurnBudget.reserved_tokens + tokens,
            reserved_cost=reserved_cost,
        )
        .execution_options(synchronize_session=False),
    )
    if not reserved.rowcount:
        raise WorkspaceBudgetExceeded("工作区整轮模型额度已用完或轮次已更新")
