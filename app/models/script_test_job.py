# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 20:15:18
# @Author  : yangyuexiong
# @File    : script_test_job.py

"""由 Worker 执行的脚本试运行和受管 MCP 工具发现。"""

from sqlalchemy import BigInteger, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import SandboxJobKind
from app.models.base import CustomBaseModel


class ScriptTestJob(CustomBaseModel):
    """保存有期限的沙箱任务和加密参数或结果。"""

    __table_name__ = "script_test_job"
    __table_args__ = (
        {
            "comment": "Worker 沙箱任务表",
        },
    )

    __enable_auto_id__ = False
    __enable_audit_columns__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="沙箱任务 ID")
    owner_id: Mapped[int] = mapped_column(Integer, index=True, comment="任务提交者 ID")
    tool_id: Mapped[int] = mapped_column(Integer, comment="待验证的 Tool ID，发现任务填 0")
    tool_version: Mapped[int] = mapped_column(Integer, comment="固定 Tool 版本，发现任务填 0")
    draft_revision: Mapped[int | None] = mapped_column(Integer, comment="Skill 草稿修订号")
    package_hash: Mapped[str | None] = mapped_column(String(64), comment="完整 Skill 草稿包摘要")
    path: Mapped[str | None] = mapped_column(String(255), comment="Skill 包内脚本路径")
    kind: Mapped[str] = mapped_column(String(16), server_default=SandboxJobKind.SCRIPT, comment="沙箱操作类型")
    state: Mapped[str] = mapped_column(String(16), index=True, comment="沙箱任务状态")
    expires_at: Mapped[int] = mapped_column(BigInteger, comment="任务或结果到期 Unix 时间戳")
    payload: Mapped[str | None] = mapped_column(Text, comment="加密参数或执行结果")
    error: Mapped[str | None] = mapped_column(String(256), comment="脱敏失败说明")
