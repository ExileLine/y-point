# @Time    : 2026-12-10 15:55:00
# @Author  : yangyuexiong
# @File    : model_provider.py

from typing import Any

from sqlalchemy import BigInteger, Boolean, Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class ModelProvider(CustomBaseModel):
    """模型供应商配置模型。"""

    __table_name__ = "model_provider"
    __table_args__ = (
        Index("uq_yp_model_provider_uid", "provider_uid", unique=True),
        Index("uq_yp_model_provider_code", "code", unique=True),
        Index("idx_yp_model_provider_enabled", "is_enabled", "is_deleted"),
        {
            "comment": "模型供应商配置表",
        },
    )

    provider_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="供应商业务唯一标识")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="供应商唯一编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="供应商展示名称")
    provider_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="供应商协议类型")
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="自定义 API 网关或兼容协议地址")
    api_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True, comment="加密后的 API Key")
    api_key_masked: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="脱敏 API Key 展示掩码")
    extra_headers_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="附加非敏感请求头配置")
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=120, comment="单次模型请求默认超时秒数")
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=2, comment="临时限流或网络重试次数")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否默认供应商")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人 ID")
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备注说明")
