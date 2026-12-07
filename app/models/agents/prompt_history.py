# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 17:53:02
# @Author  : yangyuexiong
# @File    : prompt_history.py

"""Agent 系统指令的不可变版本和固定样本评测报告。"""

from datetime import datetime

from sqlalchemy import JSON, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime, shanghai_now


class PromptVersion(CustomBaseModel):
    __table_name__ = "prompt_version"
    __table_args__ = (
        {
            "comment": "智能体系统指令不可变版本",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    agent_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="智能体 ID")
    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, comment="系统指令版本")
    content: Mapped[str] = mapped_column(Text, comment="保存时的指令全文")
    digest: Mapped[str] = mapped_column(String(64), comment="指令全文 SHA-256")
    editor_id: Mapped[int | None] = mapped_column(Integer, comment="修改人，迁移基线为空")
    saved_at: Mapped[datetime] = mapped_column(ShanghaiDateTime(), default=shanghai_now, comment="版本记录时间")


class PromptEvaluation(CustomBaseModel):
    __table_name__ = "prompt_evaluation"
    __table_args__ = (
        {
            "comment": "智能体私有提示词对比报告",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="评测报告 ID")
    agent_id: Mapped[int] = mapped_column(Integer, index=True, comment="智能体 ID")
    report: Mapped[dict] = mapped_column(JSON, comment="版本、模型参数、固定样本与逐项结果")
    revision: Mapped[int] = mapped_column(Integer, default=1, comment="人工复核版本")
    saved_at: Mapped[datetime] = mapped_column(ShanghaiDateTime(), default=shanghai_now, comment="报告保存时间")


class PromptDataset(CustomBaseModel):
    __table_name__ = "prompt_dataset"
    __table_args__ = (
        {
            "comment": "智能体私有指令评测数据集",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="评测数据集 ID")
    agent_id: Mapped[int] = mapped_column(Integer, index=True, comment="智能体 ID")
    name: Mapped[str] = mapped_column(String(120), comment="数据集名称")
    samples: Mapped[list] = mapped_column(JSON, comment="样本及评估器参数")
    saved_at: Mapped[datetime] = mapped_column(ShanghaiDateTime(), default=shanghai_now, comment="数据集保存时间")
