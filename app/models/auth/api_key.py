# @Time    : 2026-12-11 14:10:00
# @Author  : yangyuexiong
# @File    : api_key.py

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class ApiKey(CustomBaseModel):
    """程序调用 API Key 凭据模型（数据库仅保存 SHA-256 哈希与脱敏前缀，不保存明文）。"""

    __table_name__ = "api_key"
    __table_args__ = (
        Index("uq_yp_api_key_uid", "key_uid", unique=True),
        Index("uq_yp_api_key_hash", "key_hash", unique=True),
        Index("idx_yp_api_key_owner", "owner_id", "is_enabled", "is_deleted"),
        {
            "comment": "程序调用 API Key 凭据表（仅存哈希）",
        },
    )

    key_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="API Key 业务唯一标识")
    owner_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="所属管理员用户 ID")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="密钥用途名称")
    key_prefix: Mapped[str] = mapped_column(String(32), nullable=False, comment="脱敏展示前缀")
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, comment="SHA-256 十六进制哈希值")
    scopes_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, comment="允许访问的作用域列表")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="过期时间（为空表示不过期）")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近一次调用时间")
