# @Time    : 2026-12-10 15:57:00
# @Author  : yangyuexiong
# @File    : run_plan_task.py

from datetime import datetime

from sqlalchemy import Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import PlanTaskState
from app.models.base import CustomBaseModel, ShanghaiDateTime


class RunPlanTask(CustomBaseModel):
    """运行任务拆解与进度模型（主/子 Agent 通用）。"""

    __table_name__ = "run_plan_task"
    __table_args__ = (
        Index("uq_yp_run_plan_task_uid", "task_uid", unique=True),
        Index("idx_yp_run_plan_task_root", "root_run_uid", "run_uid", "sort_order"),
        {
            "comment": "运行任务拆解与进度表",
        },
    )

    task_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="任务项业务唯一标识")
    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属会话 UID")
    root_run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属根 Run UID")
    run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="归属执行 Run UID")
    parent_task_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="父任务项 UID")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="同级展示顺序")
    title: Mapped[str] = mapped_column(String(255), nullable=False, comment="任务简短标题")
    description: Mapped[str | None] = mapped_column(Text, nullable=True, comment="任务执行说明")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=PlanTaskState.PENDING, comment="任务状态")
    progress_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="进度百分比")
    assigned_subagent_run_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="关联委派的子 Run UID")
    result_summary: Mapped[str | None] = mapped_column(Text, nullable=True, comment="任务完成或失败摘要")
    started_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="任务开始时间")
    finished_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="任务结束时间")
