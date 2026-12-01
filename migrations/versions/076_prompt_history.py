# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 17:53:02
# @Author  : yangyuexiong
# @File    : 076_prompt_history.py

"""建立当前系统指令基线和评测历史，保留历史 Run 快照。"""

from datetime import datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op

revision = "076"
down_revision = "075"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """将迁移时的指令登记为每个 Agent 的首个可追踪版本。"""
    op.add_column("yp_agent_config", sa.Column("prompt_version", sa.Integer(), nullable=False, server_default="1", comment="当前系统指令版本"))
    op.add_column("yp_agent_run", sa.Column("prompt_version", sa.Integer(), nullable=True, comment="提交时系统指令版本"))
    versions = op.create_table(
        "yp_prompt_version",
        sa.Column("agent_id", sa.Integer(), primary_key=True, autoincrement=False, comment="智能体 ID"),
        sa.Column("version", sa.Integer(), primary_key=True, autoincrement=False, comment="系统指令版本"),
        sa.Column("content", sa.Text(), nullable=False, comment="保存时的指令全文"),
        sa.Column("digest", sa.String(64), nullable=False, comment="指令全文 SHA-256"),
        sa.Column("editor_id", sa.Integer(), comment="修改人，迁移基线为空"),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False, comment="版本记录时间"),
        comment="智能体系统指令不可变版本",
    )
    op.create_table(
        "yp_prompt_evaluation",
        sa.Column("id", sa.String(36), primary_key=True, comment="评测报告 ID"),
        sa.Column("agent_id", sa.Integer(), nullable=False, comment="智能体 ID"),
        sa.Column("report", sa.JSON(), nullable=False, comment="版本、模型参数、固定样本与逐项结果"),
        sa.Column("revision", sa.Integer(), nullable=False, comment="人工复核版本"),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False, comment="报告保存时间"),
        comment="智能体私有提示词对比报告",
    )
    op.create_index("ix_yp_prompt_evaluation_agent_id", "yp_prompt_evaluation", ["agent_id"])
    db = op.get_bind()
    agents = sa.table("yp_agent_config", sa.column("id"), sa.column("system_prompt"))
    saved_at = datetime.now(ZoneInfo("Asia/Shanghai"))
    for batch in db.execute(sa.select(agents.c.id, agents.c.system_prompt)).partitions(100):
        db.execute(versions.insert(), [dict(agent_id=i, version=1, content=p, digest=sha256(p.encode()).hexdigest(), saved_at=saved_at) for i, p in batch])


def downgrade() -> None:
    """回退空报告和基线；已有历史资产时要求先迁出。"""
    db = op.get_bind()
    if (
        db.execute(sa.text("SELECT 1 FROM yp_prompt_evaluation LIMIT 1")).first()
        or db.execute(sa.text("SELECT 1 FROM yp_prompt_version WHERE version > 1 LIMIT 1")).first()
        or db.execute(sa.text("SELECT 1 FROM yp_agent_run WHERE prompt_version IS NOT NULL LIMIT 1")).first()
    ):
        raise RuntimeError("请先备份并迁出系统指令版本关联与评测报告")
    op.drop_table("yp_prompt_evaluation")
    op.drop_table("yp_prompt_version")
    op.drop_column("yp_agent_run", "prompt_version")
    op.drop_column("yp_agent_config", "prompt_version")
