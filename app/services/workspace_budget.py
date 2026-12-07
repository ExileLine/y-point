# -*- coding: utf-8 -*-
# @Time    : 2026-12-03 14:18:00
# @Author  : yangyuexiong
# @File    : workspace_budget.py

"""为路由、成员运行和汇总提供统一的持久化模型额度。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_UP
from uuid import uuid4

from sqlalchemy import Table, and_, func, or_, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_config
from app.core.enums import RunState
from app.models.agent_run import AgentRun
from app.models.base import shanghai_now
from app.models.model_catalog import ModelCatalog
from app.models.workspace_thread import (
    ModelOrganizationDailyBudget,
    ModelUserDailyBudget,
    ModelUserMonthlyBudget,
    WorkspaceModelReservation,
    WorkspaceThread,
    WorkspaceTurnBudget,
)
from app.services.run_errors import TokenBudgetExceeded


class WorkspaceBudgetExceeded(Exception):
    """模型请求额度已耗尽，或当前模型缺少计算限额所需的配置。"""


async def initialize_workspace_budget(db: AsyncSession, thread_id: str, turn: int, *, before_claim: bool = False, workflow: bool = False) -> bool:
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
            max_calls=(config.WORKFLOW_MAX_MODEL_CALLS if workflow else None) or config.WORKSPACE_CHAT_MAX_MODEL_CALLS,
            max_routing_calls=config.WORKSPACE_CHAT_MAX_ROUTING_CALLS,
            max_tokens=config.WORKSPACE_CHAT_MAX_RESERVED_TOKENS,
            max_cost=config.WORKSPACE_CHAT_MAX_RESERVED_COST,
            currency=config.WORKSPACE_CHAT_BUDGET_CURRENCY,
        ))
        await db.flush()
    return True


def _estimated_cost(input_tokens: int, output_tokens: int, input_price: Decimal, output_price: Decimal) -> Decimal:
    """统一按列精度向上取整，支持预留和结算使用同一算法。"""
    cost = (Decimal(input_tokens) * input_price + Decimal(output_tokens) * output_price) / 1_000_000
    return cost.quantize(Decimal("0.000000000001"), rounding=ROUND_UP)


async def _reserve_period_tokens(
    db: AsyncSession,
    table: Table,
    key: str,
    value: int | str,
    budget_date: date,
    tokens: int,
    maximum: int,
    exhausted: str,
) -> None:
    """并发创建额度行，并通过条件更新占用余额。"""
    values = {
        key: value,
        "budget_date": budget_date,
        "tokens": 0,
    }
    identity = [table.c[key], table.c.budget_date]
    dialect = db.get_bind().dialect.name
    if dialect == "mysql":
        insert_budget = mysql_insert(table).values(**values).on_duplicate_key_update(tokens=table.c.tokens)
    elif dialect == "postgresql":
        insert_budget = postgres_insert(table).values(**values).on_conflict_do_nothing(index_elements=identity)
    else:
        insert_budget = sqlite_insert(table).values(**values).on_conflict_do_nothing(index_elements=identity)
    await db.execute(insert_budget)
    reserved = await db.execute(
        update(table)
        .where(table.c[key] == value, table.c.budget_date == budget_date, table.c.tokens <= maximum - tokens)
        .values(tokens=table.c.tokens + tokens),
    )
    if not reserved.rowcount:
        raise WorkspaceBudgetExceeded(exhausted)


@dataclass(frozen=True)
class SharedTokenReservation:
    """保存各额度预留时的原始归属和记账周期。"""

    owner_day: date | None = None
    owner_month: date | None = None
    organization_id: str | None = None
    organization_day: date | None = None


async def _reserve_shared_tokens(
    db: AsyncSession,
    owner_id: int | None,
    input_tokens: int | None,
    output_tokens: int | None,
) -> SharedTokenReservation:
    """在同一事务依序占用用户日、用户月及组织日额度。"""
    config = get_config()
    user_maximum = config.MODEL_CALL_USER_DAILY_MAX_TOKENS
    organization = next(
        ((key, entry.daily_max_tokens) for key, entry in config.MODEL_CALL_BILLING_ORGANIZATIONS.items() if owner_id in entry.owner_ids),
        None,
    )
    monthly_maximum = config.MODEL_CALL_USER_MONTHLY_MAX_TOKENS.get(owner_id)
    if user_maximum is None and monthly_maximum is None and organization is None:
        return SharedTokenReservation()
    if owner_id is None or input_tokens is None or output_tokens is None:
        raise WorkspaceBudgetExceeded("模型请求缺少用户归属或可用于执行额度的 Token 估计")
    day = shanghai_now().date()
    month = day.replace(day=1)
    tokens = input_tokens + output_tokens
    if user_maximum is not None:
        await _reserve_period_tokens(db, ModelUserDailyBudget.__table__, "owner_id", owner_id, day, tokens, user_maximum, "用户当日模型 Token 额度不足")
    if monthly_maximum is not None:
        await _reserve_period_tokens(
            db,
            ModelUserMonthlyBudget.__table__,
            "owner_id",
            owner_id,
            month,
            tokens,
            monthly_maximum,
            "用户当月模型 Token 额度不足",
        )
    organization_id = None
    if organization is not None:
        organization_id, maximum = organization
        await _reserve_period_tokens(
            db,
            ModelOrganizationDailyBudget.__table__,
            "organization_id",
            organization_id,
            day,
            tokens,
            maximum,
            "组织当日模型 Token 额度不足",
        )
    return SharedTokenReservation(
        owner_day=day if user_maximum is not None else None,
        owner_month=month if monthly_maximum is not None else None,
        organization_id=organization_id,
        organization_day=day if organization_id is not None else None,
    )


def _has_shared_token_limit(owner_id: int | None) -> bool:
    """判断调用者是否受共享额度约束。归属未读取时判断是否有任意配置。"""
    config = get_config()
    return (
        config.MODEL_CALL_USER_DAILY_MAX_TOKENS is not None
        or (owner_id in config.MODEL_CALL_USER_MONTHLY_MAX_TOKENS if owner_id is not None else bool(config.MODEL_CALL_USER_MONTHLY_MAX_TOKENS))
        or any(owner_id is None or owner_id in entry.owner_ids for entry in config.MODEL_CALL_BILLING_ORGANIZATIONS.values())
    )


def _output_token_estimate(max_output: int | None, context_window: int | None) -> int | None:
    """优先采用显式上限，跟随供应商时按运行时使用的四分之一窗口估算。"""
    if max_output is not None:
        return max_output
    return max(1, context_window // 4) if context_window is not None else None


async def check_run_token_reservation(
    db: AsyncSession,
    run: AgentRun,
    model: ModelCatalog | None,
    estimated_input: int | None,
) -> None:
    """持有 Run 写锁时合并实报和待结算占用，拦截超过余额的下一笔请求。"""
    if run.max_total_tokens is None:
        return
    charge = WorkspaceModelReservation
    charges = (
        await db.execute(
            select(charge.tokens, charge.settled).where(charge.run_id == run.id).with_for_update(),
        )
    ).all()
    settled = sum(tokens for tokens, is_settled in charges if is_settled)
    pending = sum(tokens for tokens, is_settled in charges if not is_settled)
    # 历史运行可能只有累计实报，结果未知的旧租约仍占用额度。
    used = max(run.reported_total_tokens, settled) + pending
    if used >= run.max_total_tokens:
        raise TokenBudgetExceeded("总 Token 用量及预留已达上限")
    context_window = model.context_window if model is not None else None
    input_tokens = estimated_input if estimated_input is not None else context_window
    output_tokens = _output_token_estimate(run.agent_max_output_tokens, context_window)
    if input_tokens is None or output_tokens is None:
        if model is None:
            return
        raise TokenBudgetExceeded("模型缺少可用于运行预算的 Token 估计")
    if used + input_tokens + output_tokens > run.max_total_tokens:
        raise TokenBudgetExceeded("运行剩余 Token 额度不足以预留本次模型请求")


async def reserve_workspace_model(
    db: AsyncSession,
    identity: tuple[str, int],
    model: ModelCatalog | None,
    *,
    routing: bool = False,
    estimated_input: int | None = None,
    max_output: int | None = None,
    run: AgentRun | None = None,
) -> str | None:
    """先预留再发请求，失败和进程退出后的不确定请求也保留额度。"""
    budget = await db.get(WorkspaceTurnBudget, identity)
    if budget is None:
        thread = await db.get(WorkspaceThread, identity[0]) if not routing else None
        if thread is not None and identity[1] < thread.budget_from_turn:
            if run is not None:
                # 历史成员运行交给普通 Run 路径预留共享额度。
                return None
            window = model.context_window if model is not None else None
            input_tokens = estimated_input if estimated_input is not None else window
            output_tokens = _output_token_estimate(max_output, window)
            shared = await _reserve_shared_tokens(db, thread.owner_id, input_tokens, output_tokens)
            if shared == SharedTokenReservation():
                return None
            reservation_id = str(uuid4())
            tokens = input_tokens + output_tokens
            db.add(WorkspaceModelReservation(
                id=reservation_id,
                thread_id=thread.id,
                owner_id=thread.owner_id,
                owner_budget_date=shared.owner_day,
                owner_budget_month=shared.owner_month,
                billing_organization_id=shared.organization_id,
                organization_budget_date=shared.organization_day,
                tokens=tokens,
                cost=Decimal(0),
                estimated_tokens=tokens,
                expires_at=shanghai_now(naive=True) + timedelta(minutes=2),
            ))
            return reservation_id
        raise WorkspaceBudgetExceeded("工作区整轮模型额度不可用")
    owner_id = run.owner_id if run is not None else None
    if owner_id is None and _has_shared_token_limit(None):
        owner_id = await db.scalar(select(WorkspaceThread.owner_id).where(WorkspaceThread.id == identity[0]))
    track_usage = (
        budget.max_tokens is not None
        or budget.max_cost is not None
        or (run is not None and (run.max_total_tokens is not None or run.max_estimated_cost is not None))
        or (owner_id is not None and _has_shared_token_limit(owner_id))
    )
    window = model.context_window if model is not None else None
    input_tokens = estimated_input if estimated_input is not None else window
    output_tokens = _output_token_estimate(max_output, window)
    if (input_tokens is None or output_tokens is None) and (budget.max_tokens is not None or budget.max_cost is not None):
        raise WorkspaceBudgetExceeded("模型缺少可用于整轮预算的 Token 估计")
    input_price = output_price = None
    cost = Decimal(0)
    if (
        track_usage
        and model is not None
        and model.price_currency == budget.currency
        and model.input_price is not None
        and (model.output_price is not None or max_output == 0)
    ):
        input_price, output_price = model.input_price, model.output_price if max_output != 0 else Decimal(0)
        cost = _estimated_cost(input_tokens or 0, output_tokens or 0, input_price, output_price)
    elif budget.max_cost is not None:
        raise WorkspaceBudgetExceeded("模型缺少可用于整轮预算的同币种价格")
    tokens = (input_tokens or 0) + (output_tokens or 0) if track_usage else 0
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
    changes = {
        "calls": WorkspaceTurnBudget.calls + 1,
    }
    if track_usage:
        changes.update(reserved_tokens=WorkspaceTurnBudget.reserved_tokens + tokens, reserved_cost=reserved_cost)
    if routing:
        conditions.append(or_(WorkspaceTurnBudget.max_routing_calls.is_(None), WorkspaceTurnBudget.routing_calls < WorkspaceTurnBudget.max_routing_calls))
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
        changes["routing_calls"] = WorkspaceTurnBudget.routing_calls + 1
    reserved = await db.execute(
        update(WorkspaceTurnBudget).where(*conditions)
        .values(**changes)
        .execution_options(synchronize_session=False),
    )
    if not reserved.rowcount:
        if routing:
            raise WorkspaceBudgetExceeded("工作区路由或整轮模型额度已用完，或轮次已更新")
        raise WorkspaceBudgetExceeded("工作区整轮模型额度已用完或轮次已更新")
    if not track_usage:
        return None
    if owner_id is None:
        owner_id = await db.scalar(select(WorkspaceThread.owner_id).where(WorkspaceThread.id == identity[0]))
    reservation_id = str(uuid4())
    shared = await _reserve_shared_tokens(db, owner_id, input_tokens, output_tokens)
    db.add(WorkspaceModelReservation(
        id=reservation_id,
        thread_id=identity[0],
        turn=identity[1],
        owner_id=owner_id,
        owner_budget_date=shared.owner_day,
        owner_budget_month=shared.owner_month,
        billing_organization_id=shared.organization_id,
        organization_budget_date=shared.organization_day,
        currency=budget.currency,
        tokens=tokens,
        cost=cost,
        estimated_tokens=tokens,
        estimated_cost=cost,
        input_price=input_price,
        output_price=output_price,
        run_id=run.id if run is not None else None,
        lease_token=run.lease_token if run is not None else None,
        expires_at=None if run is not None else shanghai_now(naive=True) + timedelta(minutes=2),
    ))
    return reservation_id


async def reserve_run_model(db: AsyncSession, run: AgentRun, estimated_input: int | None, *, model: ModelCatalog | None = None) -> str | None:
    """将无工作区预算的运行请求写入同一账本，由运行租约关联回收。"""
    if run.max_total_tokens is None and run.max_estimated_cost is None and not _has_shared_token_limit(run.owner_id):
        return None
    context_window = model.context_window if model is not None else None
    input_tokens = estimated_input if estimated_input is not None else context_window
    output_tokens = _output_token_estimate(run.agent_max_output_tokens, context_window)
    input_price, output_price = run.cost_input_price, run.cost_output_price
    currency = run.cost_currency
    if currency is None and model is not None:
        input_price, output_price, currency = model.input_price, model.output_price, model.price_currency
    tokens = (input_tokens or 0) + (output_tokens or 0)
    has_price = input_price is not None and output_price is not None
    cost = _estimated_cost(input_tokens or 0, output_tokens or 0, input_price, output_price) if has_price else Decimal(0)
    reservation_id = str(uuid4())
    shared = await _reserve_shared_tokens(db, run.owner_id, input_tokens, output_tokens)
    db.add(WorkspaceModelReservation(
        id=reservation_id,
        owner_id=run.owner_id,
        owner_budget_date=shared.owner_day,
        owner_budget_month=shared.owner_month,
        billing_organization_id=shared.organization_id,
        organization_budget_date=shared.organization_day,
        currency=currency,
        tokens=tokens,
        cost=cost,
        estimated_tokens=tokens if input_tokens is not None and output_tokens is not None else None,
        estimated_cost=cost if currency is not None and has_price else None,
        input_price=input_price,
        output_price=output_price,
        run_id=run.id,
        lease_token=run.lease_token,
    ))
    return reservation_id


async def settle_workspace_model(
    db: AsyncSession,
    total_tokens: int | None,
    input_tokens: int | None,
    output_tokens: int | None,
    *,
    reservation_id: str,
) -> None:
    """结算一次真实用量，无用量或进程中断时保留预留额度。"""
    valid_split = type(input_tokens) is int and input_tokens >= 0 and type(output_tokens) is int and output_tokens >= 0
    if type(total_tokens) is not int or total_tokens < 0:
        if not valid_split:
            return
        total_tokens = input_tokens + output_tokens
    charge = await db.get(WorkspaceModelReservation, reservation_id)
    if charge is None:
        return
    if charge.run_id is not None:
        await db.execute(
            update(AgentRun)
            .where(AgentRun.id == charge.run_id)
            .values(reported_total_tokens=AgentRun.reported_total_tokens)
            .execution_options(synchronize_session=False),
        )
    applied = await db.execute(
        update(WorkspaceModelReservation)
        .where(
            WorkspaceModelReservation.id == reservation_id,
            WorkspaceModelReservation.settled.is_(False),
            WorkspaceModelReservation.conservative.is_(False),
        )
        .values(settled=True)
        .execution_options(synchronize_session=False),
    )
    if not applied.rowcount:
        return
    charge = await db.get(WorkspaceModelReservation, reservation_id, populate_existing=True)
    actual_cost = charge.cost
    if valid_split and charge.input_price is not None and charge.output_price is not None:
        actual_cost = _estimated_cost(input_tokens, output_tokens, charge.input_price, charge.output_price)
    if charge.thread_id is not None and charge.turn is not None:
        adjusted_cost = WorkspaceTurnBudget.reserved_cost + (actual_cost - charge.cost)
        if db.bind.dialect.name == "sqlite":
            adjusted_cost = func.round(adjusted_cost, 12)
        await db.execute(
            update(WorkspaceTurnBudget)
            .where(WorkspaceTurnBudget.thread_id == charge.thread_id, WorkspaceTurnBudget.turn == charge.turn)
            .values(
                reserved_tokens=WorkspaceTurnBudget.reserved_tokens + (total_tokens - charge.tokens),
                reserved_cost=adjusted_cost,
            )
            .execution_options(synchronize_session=False),
        )
    if charge.owner_budget_date is not None:
        budget = ModelUserDailyBudget
        await db.execute(
            update(budget)
            .where(budget.owner_id == charge.owner_id, budget.budget_date == charge.owner_budget_date)
            .values(tokens=budget.tokens + (total_tokens - charge.tokens))
            .execution_options(synchronize_session=False),
        )
    if charge.owner_budget_month is not None:
        budget = ModelUserMonthlyBudget
        await db.execute(
            update(budget)
            .where(budget.owner_id == charge.owner_id, budget.budget_date == charge.owner_budget_month)
            .values(tokens=budget.tokens + (total_tokens - charge.tokens))
            .execution_options(synchronize_session=False),
        )
    if charge.organization_budget_date is not None:
        budget = ModelOrganizationDailyBudget
        await db.execute(
            update(budget)
            .where(budget.organization_id == charge.billing_organization_id, budget.budget_date == charge.organization_budget_date)
            .values(tokens=budget.tokens + (total_tokens - charge.tokens))
            .execution_options(synchronize_session=False),
        )
    charge.tokens, charge.cost = total_tokens, actual_cost


def workspace_reply_usage(reply) -> tuple[int | None, int | None, int | None]:
    """从单条供应商响应读取标准用量，保留未报告字段。"""
    usage = getattr(reply, "usage_metadata", None) or {}
    return usage.get("total_tokens"), usage.get("input_tokens"), usage.get("output_tokens")


async def call_with_workspace_budget[Result](
    sessions: async_sessionmaker[AsyncSession],
    identity: tuple[str, int] | None,
    model: ModelCatalog,
    invoke: Callable[[], Awaitable[Result]],
    *,
    input_tokens: int,
    output_tokens: int,
    usage: Callable[[Result], tuple[int | None, int | None, int | None]],
    routing: bool = False,
) -> Result:
    """用同一预留和结算路径约束脱离 Run 租约的工作区模型请求。"""
    reservation_id = None
    if identity is not None:
        async with sessions.begin() as db:
            reservation_id = await reserve_workspace_model(
                db,
                identity,
                model,
                estimated_input=input_tokens,
                max_output=output_tokens,
                routing=routing,
            )
    result = await invoke()
    if reservation_id is not None:
        async with sessions.begin() as db:
            await settle_workspace_model(db, *usage(result), reservation_id=reservation_id)
    return result


async def close_unknown_workspace_model_calls(db: AsyncSession, *, limit: int = 100) -> int:
    """失去运行租约或超出独立请求有效期后，按现有预留额结束记账。"""
    charge = WorkspaceModelReservation
    now = shanghai_now(naive=True)
    live_run_lease = select(AgentRun.id).where(
        AgentRun.id == charge.run_id,
        AgentRun.lease_token == charge.lease_token,
        AgentRun.lease_expires_at > now,
        AgentRun.state.in_((RunState.RUNNING, RunState.CANCEL_REQUESTED)),
    ).exists()
    expired = (
        charge.settled.is_(False),
        charge.conservative.is_(False),
        or_(charge.expires_at <= now, and_(charge.run_id.is_not(None), ~live_run_lease)),
    )
    candidates = list(await db.scalars(select(charge.id).where(*expired).order_by(charge.id).limit(limit)))
    if not candidates:
        return 0
    closed = await db.execute(
        update(charge)
        .where(charge.id.in_(candidates), *expired)
        .values(conservative=True)
        .execution_options(synchronize_session=False),
    )
    return closed.rowcount
