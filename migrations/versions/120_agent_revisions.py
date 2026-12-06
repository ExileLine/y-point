# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 17:24:02
# @Author  : yangyuexiong
# @File    : 120_agent_revisions.py

"""创建 Agent 配置历史并回填当前快照。"""

from collections import defaultdict
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision = "120"
down_revision = "119"
branch_labels = None
depends_on = None

CONFIG_FIELDS = (
    "name", "description", "workspace_aliases", "workspace_ledger", "icon", "system_prompt", "prompt_version", "welcome_message",
    "default_model_id", "temperature", "max_output_tokens", "thinking_mode", "knowledge_mode", "model_timeout_seconds", "tool_timeout_seconds",
    "max_model_calls", "max_tool_calls", "max_total_tokens", "max_estimated_cost", "enabled",
)


def upgrade() -> None:
    """按实际配置版本回填已有 Agent，包括当前固定关联。"""
    history = op.create_table(
        "yp_agent_revision",
        sa.Column("agent_id", sa.Integer(), primary_key=True, autoincrement=False, comment="智能体 ID"),
        sa.Column("version", sa.Integer(), primary_key=True, autoincrement=False, comment="配置版本"),
        sa.Column("editor_id", sa.Integer(), comment="修改者，迁移基线为空"),
        sa.Column("restored_from", sa.Integer(), comment="回滚时采用的历史配置版本"),
        sa.Column("config", sa.JSON(), nullable=False, comment="配置与固定资源版本"),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False, comment="保存时间"),
        comment="智能体配置历史",
    )
    db = op.get_bind()
    metadata = sa.MetaData()
    agents = sa.Table("yp_agent_config", metadata, autoload_with=db)
    skill_rows = sa.Table("yp_agent_skill", metadata, autoload_with=db)
    tool_rows = sa.Table("yp_agent_tool", metadata, autoload_with=db)
    mcp_rows = sa.Table("yp_agent_mcp_tool", metadata, autoload_with=db)
    knowledge_rows = sa.Table("yp_agent_knowledge_base", metadata, autoload_with=db)

    skills, tools, connections, knowledge = defaultdict(dict), defaultdict(dict), defaultdict(lambda: defaultdict(list)), defaultdict(list)
    for row in db.execute(sa.select(skill_rows).order_by(skill_rows.c.id)):
        skills[row.agent_id][str(row.skill_id)] = row.skill_version
    for row in db.execute(sa.select(tool_rows).order_by(tool_rows.c.id)):
        tools[row.agent_id][str(row.tool_id)] = row.tool_version
    for row in db.execute(sa.select(mcp_rows).order_by(mcp_rows.c.id)):
        connections[row.agent_id][row.connection_id].append(dict(tool_id=row.tool_id, tool_version=row.tool_version))
    for row in db.execute(sa.select(knowledge_rows).order_by(knowledge_rows.c.id)):
        knowledge[row.agent_id].append(row.knowledge_base_id)

    for batch in db.execute(sa.select(agents).where(agents.c.is_deleted == 0)).mappings().partitions(500):
        rows = []
        for row in batch:
            config = {field: str(row[field]) if isinstance(row[field], Decimal) else row[field] for field in CONFIG_FIELDS}
            config.update(
                skill_ids=list(map(int, skills[row.id])),
                skill_versions=skills[row.id],
                tool_ids=list(map(int, tools[row.id])),
                tool_versions=tools[row.id],
                mcp_connections=[dict(connection_id=key, tools=value) for key, value in connections[row.id].items()],
                knowledge_base_ids=knowledge[row.id],
            )
            rows.append(dict(agent_id=row.id, version=row.version, saved_at=row.update_time, config=config))
        db.execute(history.insert(), rows)


def downgrade() -> None:
    """删除配置历史，保留当前 Agent 和 Run 快照。"""
    op.drop_table("yp_agent_revision")
