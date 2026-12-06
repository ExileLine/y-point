# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 19:19:21
# @Author  : yangyuexiong
# @File    : 094_workspace_reconciliation_legacy.py

"""把历史六列交付另存为结构化记录，原答及其引用坐标保持原样。"""

import re

import sqlalchemy as sa
from alembic import op

revision = "094"
down_revision = "093"
branch_labels = None
depends_on = None

FIELDS = ("metric", "period", "unit", "scope", "value")


def legacy_records(answer: str) -> list[dict]:
    """只转换符合旧交付标记的六列数据，保留行号供缺项定位。"""
    records = []
    for line_number, line in enumerate(answer.splitlines(), 1):
        parts = [part.strip() for part in line.strip().strip("|").split("|")]
        if len(parts) != 6 or line.lstrip().startswith("{"):
            continue
        label, *fields = parts
        metric, period = fields[:2]
        old_label = rf"{re.escape(period)}\s+{re.escape(metric)}\s*[（(][^）()]{{1,60}}原值[）)]"
        if label in ("对账项", metric) or re.fullmatch(old_label, label):
            records.append(dict(zip(FIELDS, fields, strict=True), line=line_number))
    return records


def upgrade() -> None:
    """分批读取历史工作区原答并写入兼容的 JSON 快照。"""
    json_type = sa.JSON(none_as_null=True)
    op.add_column("yp_agent_run", sa.Column("workspace_legacy_reconciliation", json_type, nullable=True, comment="从历史六列原答迁移的对账记录"))
    bind = op.get_bind()
    save = sa.text("UPDATE yp_agent_run SET workspace_legacy_reconciliation = :records WHERE id = :run_id").bindparams(
        sa.bindparam("records", type_=json_type),
    )
    batch = sa.text("""
        SELECT m.id, m.run_id, m.content
        FROM yp_agent_run_message m
        JOIN yp_agent_run r ON r.id = m.run_id AND r.owner_id = m.owner_id
        JOIN yp_agent_session s ON s.id = r.session_id AND s.owner_id = r.owner_id
        WHERE m.id > :after AND m.role = 'assistant' AND s.workspace_thread_id IS NOT NULL
          AND r.state = 'completed' AND r.is_deleted = 0 AND m.is_deleted = 0 AND m.content LIKE '%|%'
        ORDER BY m.id
        LIMIT 250
    """)
    after = 0
    while rows := bind.execute(batch, {"after": after}).all():
        converted = [dict(run_id=row.run_id, records=records) for row in rows if (records := legacy_records(row.content))]
        if converted:
            bind.execute(save, converted)
        after = rows[-1].id


def downgrade() -> None:
    """删除转换快照，历史原答仍可由旧版本读取。"""
    op.drop_column("yp_agent_run", "workspace_legacy_reconciliation")
