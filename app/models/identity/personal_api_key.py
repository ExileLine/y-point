# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 16:55:55
# @Author  : yangyuexiong
# @File    : personal_api_key.py

from datetime import datetime

from sqlalchemy import Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime, shanghai_now


class PersonalApiKey(CustomBaseModel):
    """保存机器访问凭据的摘要及吊销状态。"""

    __table_name__ = "personal_api_key"
    __table_args__ = (
        Index("uq_yp_personal_api_key_digest", "digest", unique=True),
        Index("ix_yp_personal_api_key_owner", "owner_id"),
        {
            "comment": "个人 API Key",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="公开的 Key ID")
    owner_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="所属账号 ID")
    name: Mapped[str] = mapped_column(String(80), nullable=False, comment="用途名称")
    digest: Mapped[str] = mapped_column(String(64), nullable=False, comment="Key 的 SHA-256 摘要")
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, comment="签发时账号的凭据版本")
    expires_at: Mapped[datetime] = mapped_column(ShanghaiDateTime(), nullable=False, comment="有效期截止时间")
    revoked_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), comment="吊销时间")
    create_time: Mapped[datetime] = mapped_column(ShanghaiDateTime(), default=lambda: shanghai_now(naive=True), comment="创建时间")
