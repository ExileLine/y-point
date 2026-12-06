# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 17:22:00
# @Author  : yangyuexiong
# @File    : 092_run_event_cursor.py

"""独立分配 Run 事件序号，减轻模型增量写入对调度主行的竞争。"""

import sqlalchemy as sa
from alembic import op

revision = "092"
down_revision = "091"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """保留每个 Run 的游标和运行中租约，再移除旧序号列。"""
    op.create_table(
        "yp_run_event_cursor",
        sa.Column("run_id", sa.String(36), primary_key=True, comment="运行 ID"),
        sa.Column("sequence", sa.Integer(), nullable=False, comment="已分配的最新事件序号"),
        sa.Column("stream_lease_token", sa.String(36), comment="允许运行中追加模型增量的租约令牌"),
        sa.Column("stream_lease_expires_at", sa.DateTime(timezone=True), comment="模型增量写入租约到期时间"),
        comment="运行事件游标表",
    )
    op.execute("""
        INSERT INTO yp_run_event_cursor (run_id, sequence, stream_lease_token, stream_lease_expires_at)
        SELECT id, event_seq,
            CASE WHEN state = 'running' THEN lease_token ELSE NULL END,
            CASE WHEN state = 'running' THEN lease_expires_at ELSE NULL END
        FROM yp_agent_run
    """)
    op.drop_column("yp_agent_run", "event_seq")


def downgrade() -> None:
    """将最新游标复制回旧序号列，保留已提交的事件与重连游标。"""
    op.add_column("yp_agent_run", sa.Column("event_seq", sa.Integer(), nullable=False, server_default="0", comment="最新事件序号"))
    op.execute("""
        UPDATE yp_agent_run SET event_seq = COALESCE(
            (SELECT sequence FROM yp_run_event_cursor WHERE run_id = yp_agent_run.id), 0
        )
    """)
    with op.batch_alter_table("yp_agent_run") as batch:
        batch.alter_column("event_seq", existing_type=sa.Integer(), existing_nullable=False, server_default=None, existing_comment="最新事件序号")
    op.drop_table("yp_run_event_cursor")
