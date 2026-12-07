# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:25:15
# @Author  : yangyuexiong
# @File    : run_policies.py

"""定义 Run 生命周期接入点并装配默认业务规则。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import partial

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import BaseConfig
from app.core.enums import RunState
from app.core.workspace_settings import SharedModelLimits
from app.models.runs.agent_run import AgentRun
from app.services.workspace.workspace_run_policy import (
    cancel_workspace_successors,
    guard_workspace_model_call,
    reserve_workspace_slot,
    workspace_dispatch_eligible,
)

type ModelCallSettlement = Callable[[AsyncSession, int | None, int | None, int | None], Awaitable[None]]
type ModelCallGuard = Callable[[AsyncSession, AgentRun, int | None], Awaitable[ModelCallSettlement | str | None]]
type CancelDependentRun = Callable[[AgentRun, str], Awaitable[None]]
type RunTerminalListener = Callable[[AsyncSession, AgentRun, CancelDependentRun], Awaitable[None]]
type RunSlotReservation = Callable[[AsyncSession, AgentRun], Awaitable[str | None]]
type QueueFilter = Callable[[], ColumnElement[bool]]


@dataclass(frozen=True)
class RunPolicies:
    """按注册顺序执行事务内守卫和监听器，调度器组合各规则声明的筛选条件。"""

    model_call_guards: tuple[ModelCallGuard, ...] = ()
    terminal_listeners: tuple[RunTerminalListener, ...] = ()
    slot_reservations: tuple[RunSlotReservation, ...] = ()
    queue_filters: tuple[QueueFilter, ...] = ()


DEFAULT_RUN_POLICIES = RunPolicies(
    model_call_guards=(guard_workspace_model_call,),
    terminal_listeners=(cancel_workspace_successors,),
    slot_reservations=(reserve_workspace_slot,),
    queue_filters=(workspace_dispatch_eligible,),
)


def configure_run_policies(config: BaseConfig) -> RunPolicies:
    """为 Worker 与独立执行入口绑定共享额度和工作区并发限制。"""
    return replace(
        DEFAULT_RUN_POLICIES,
        model_call_guards=(partial(guard_workspace_model_call, limits=SharedModelLimits.capture(config)),),
        slot_reservations=(partial(reserve_workspace_slot, parallel_limit=config.WORKSPACE_CHAT_PARALLEL_LIMIT),),
        queue_filters=(partial(workspace_dispatch_eligible, parallel_limit=config.WORKSPACE_CHAT_PARALLEL_LIMIT),),
    )


def run_dependencies_completed() -> ColumnElement[bool]:
    """前置任务必须属于同一所有者并已完成，普通 Run 可直接领取。"""
    predecessor = aliased(AgentRun)
    completed = select(predecessor.id).where(
        predecessor.id == AgentRun.workspace_predecessor_id,
        predecessor.owner_id == AgentRun.owner_id,
        predecessor.state == RunState.COMPLETED,
    ).exists()
    return AgentRun.workspace_predecessor_id.is_(None) | completed
