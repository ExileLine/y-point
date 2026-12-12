# @Time    : 2026-12-12 16:45:00
# @Author  : yangyuexiong
# @File    : sandbox_audit.py

from sqlalchemy import BigInteger, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class SandboxAudit(CustomBaseModel):
    """脚本沙箱执行与治理拦截持久化审计表。"""

    __table_name__ = "sandbox_audit"
    __table_args__ = (
        Index("uq_yp_sandbox_audit_uid", "audit_uid", unique=True),
        Index("idx_yp_sandbox_audit_state_time", "state", "create_time"),
        Index("idx_yp_sandbox_audit_owner", "owner_id"),
        {
            "comment": "脚本沙箱执行与治理拦截审计日志表",
        },
    )

    audit_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="审计记录唯一标识")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="触发用户 ID")
    source_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="custom_tool",
        comment="触发来源（custom_tool / skill_script / tool_test / warmup）",
    )
    target_name: Mapped[str] = mapped_column(String(160), nullable=False, default="", comment="工具编码、技能编码或镜像名称")
    script_path: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="技能包内脚本相对路径")
    sandbox_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="subprocess", comment="沙箱引擎模式")
    sandbox_image: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="OpenSandbox 容器镜像")
    state: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="ok",
        comment="执行状态（ok / failed / timed_out / rejected）",
    )
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="脚本退出码")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="执行耗时（毫秒）")
    reject_reason: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="治理拦截原因代码")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, comment="错误或拦截摘要")
