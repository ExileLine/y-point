# -*- coding: utf-8 -*-
# @Time    : 2026-12-06
# @Author  : yangyuexiong
# @File    : 123_memory_aliases.py

"""保存用户为个人记忆配置的别名及其历史版本。"""

import sqlalchemy as sa
from alembic import op

revision = "123"
down_revision = "122"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """为现有记忆及其历史增加可空别名列表。"""
    op.add_column("yp_personal_memory", sa.Column("aliases", sa.JSON(none_as_null=True), comment="本人设置的记忆检索别名"))
    op.add_column("yp_personal_memory_version", sa.Column("aliases", sa.JSON(none_as_null=True), comment="旧版记忆检索别名"))


def downgrade() -> None:
    """移除记忆别名字段。"""
    op.drop_column("yp_personal_memory_version", "aliases")
    op.drop_column("yp_personal_memory", "aliases")
