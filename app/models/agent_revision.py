# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 17:22:57
# @Author  : yangyuexiong
# @File    : agent_revision.py

"""记录 Agent 每次配置写入的完整快照。"""

from datetime import datetime

from sqlalchemy import JSON, Integer
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime, shanghai_now


class AgentRevision(CustomBaseModel):
    __table_name__ = "agent_revision"
    __table_args__ = (
        {
            "comment": "智能体配置历史",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    agent_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="智能体 ID")
    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="配置版本")
    editor_id: Mapped[int | None] = mapped_column(Integer, comment="修改者，迁移基线为空")
    restored_from: Mapped[int | None] = mapped_column(Integer, comment="回滚时采用的历史配置版本")
    config: Mapped[dict] = mapped_column(JSON, comment="配置与固定资源版本")
    saved_at: Mapped[datetime] = mapped_column(ShanghaiDateTime(), default=shanghai_now, comment="保存时间")
