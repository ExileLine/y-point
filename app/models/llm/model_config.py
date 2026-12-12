# @Time    : 2026-12-10 15:55:00
# @Author  : yangyuexiong
# @File    : model_config.py

from typing import Any

from sqlalchemy import Boolean, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import ModelConfigState
from app.models.base import CustomBaseModel


class ModelConfig(CustomBaseModel):
    """模型目录与能力配置模型。"""

    __table_name__ = "model_config"
    __table_args__ = (
        Index("uq_yp_model_config_uid", "model_uid", unique=True),
        Index("uq_yp_model_config_provider_code", "provider_uid", "model_code", unique=True),
        Index("idx_yp_model_config_enabled", "is_enabled", "state"),
        {
            "comment": "模型目录与能力配置表",
        },
    )

    model_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="模型配置业务唯一标识")
    provider_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属供应商 UID")
    model_code: Mapped[str] = mapped_column(String(128), nullable=False, comment="上游 API 实际模型标识")
    display_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="前端展示名称")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=ModelConfigState.ACTIVE, comment="模型生命周期状态")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否允许启用选择")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否为系统默认模型")
    capabilities_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, comment="能力标签列表")
    supports_reasoning: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否支持原生思考流")
    supports_tools: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否支持工具调用")
    supports_vision: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否支持图像输入")
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=8192, comment="单次最大输出 Token 数")
    default_params_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="默认推理参数")
    pricing_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="参考单价配置")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="列表排序权重")
