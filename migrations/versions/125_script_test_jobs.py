# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 20:15:18
# @Author  : yangyuexiong
# @File    : 125_script_test_jobs.py

"""新增脚本试运行任务、结果缓存声明和版本退役时间。"""

import sqlalchemy as sa
from alembic import op

revision = "125"
down_revision = "124"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """保留已有版本默认行为并创建持久化队列。"""
    op.add_column("yp_user_tool_version", sa.Column("cache_ttl_seconds", sa.Integer(), comment="显式启用结果缓存的秒数"))
    op.add_column("yp_user_tool_version", sa.Column("retired_at", sa.BigInteger(), comment="执行资源退役 Unix 时间戳"))
    op.add_column("yp_agent_config", sa.Column("artifact_tools", sa.JSON(), comment="启用的内置文件生成工具，空值启用全部"))
    op.create_table(
        "yp_script_test_job",
        sa.Column("id", sa.String(36), primary_key=True, comment="沙箱任务 ID"),
        sa.Column("owner_id", sa.Integer(), nullable=False, comment="任务提交者 ID"),
        sa.Column("tool_id", sa.Integer(), nullable=False, comment="待验证的 Tool ID，发现任务填 0"),
        sa.Column("tool_version", sa.Integer(), nullable=False, comment="固定 Tool 版本，发现任务填 0"),
        sa.Column("draft_revision", sa.Integer(), comment="Skill 草稿修订号"),
        sa.Column("package_hash", sa.String(64), comment="完整 Skill 草稿包摘要"),
        sa.Column("path", sa.String(255), comment="Skill 包内脚本路径"),
        sa.Column("state", sa.String(16), nullable=False, comment="沙箱任务状态"),
        sa.Column("expires_at", sa.BigInteger(), nullable=False, comment="任务或结果到期 Unix 时间戳"),
        sa.Column("payload", sa.Text(), comment="加密参数或执行结果"),
        sa.Column("error", sa.String(256), comment="脱敏失败说明"),
        comment="Worker 沙箱任务表",
    )
    for field in ("owner_id", "state"):
        op.create_index(f"ix_yp_script_test_job_{field}", "yp_script_test_job", [field])


def downgrade() -> None:
    """移除队列和新增版本字段。"""
    op.drop_table("yp_script_test_job")
    op.drop_column("yp_agent_config", "artifact_tools")
    op.drop_column("yp_user_tool_version", "retired_at")
    op.drop_column("yp_user_tool_version", "cache_ttl_seconds")
