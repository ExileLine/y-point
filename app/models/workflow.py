# -*- coding: utf-8 -*-
# @Time    : 2026-12-04 15:15:13
# @Author  : yangyuexiong
# @File    : workflow.py

"""用户私有的顺序 Workflow 草稿和当前发布版本。"""

from datetime import datetime

from sqlalchemy import JSON, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import WorkspaceDeliveryContract
from app.models.base import CustomBaseModel, ShanghaiDateTime, shanghai_now


class Workflow(CustomBaseModel):
    __table_name__ = "workflow"
    __table_args__ = (
        Index("ix_yp_workflow_owner_id", "owner_id", "id"),
        {
            "comment": "用户私有工作流定义表",
        },
    )

    __enable_audit_columns__ = False

    owner_id: Mapped[int] = mapped_column(Integer, comment="工作流所有者用户 ID")
    name: Mapped[str] = mapped_column(String(128), comment="工作流草稿名称")
    steps: Mapped[list[dict]] = mapped_column(JSON, comment="按执行顺序保存的草稿步骤")
    delivery_contract: Mapped[str] = mapped_column(
        String(20),
        default=WorkspaceDeliveryContract.GENERAL,
        server_default=WorkspaceDeliveryContract.GENERAL,
        comment="工作流草稿的交付契约",
    )
    version: Mapped[int] = mapped_column(Integer, default=1, comment="草稿版本，用于并发更新校验")
    published: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="当前发布版本的工作流快照，未发布时为空")
    updated_at: Mapped[datetime] = mapped_column(ShanghaiDateTime(), default=shanghai_now, onupdate=shanghai_now, comment="最后更新时间")
