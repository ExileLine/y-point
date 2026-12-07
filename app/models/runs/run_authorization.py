# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 07:57:15
# @Author  : yangyuexiong
# @File    : run_authorization.py

"""持久化运行工具和 Skill 授权的事务代次。"""

from sqlalchemy import BigInteger, Integer
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class RunAuthorizationRevision(CustomBaseModel):
    """Tool、Skill 和 MCP 共用的授权变化计数。"""

    __table_name__ = "run_authorization_revision"
    __table_args__ = (
        {
            "comment": "运行资源授权代次",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="全局代次记录 ID，固定为 1")
    revision: Mapped[int] = mapped_column(BigInteger, comment="已提交的授权变化代次")
