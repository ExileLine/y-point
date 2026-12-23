# -*- coding: utf-8 -*-
# @Time    : 2026-12-23 14:36:00
# @Author  : yangyuexiong
# @File    : a9d4e7b2c103.py

"""add_published_app_table"""

from alembic import op
import sqlalchemy as sa


revision = "a9d4e7b2c103"
down_revision = "f3a9c5d1e802"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建业务轻应用发布门户配置表。"""
    op.create_table(
        "yp_published_app",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="主键 ID"),
        sa.Column("app_uid", sa.String(length=64), nullable=False, comment="轻应用唯一业务标识"),
        sa.Column("code", sa.String(length=64), nullable=False, comment="轻应用访问短码"),
        sa.Column("owner_id", sa.BigInteger(), nullable=False, comment="发布者用户 ID"),
        sa.Column("name", sa.String(length=128), nullable=False, comment="轻应用显示名称"),
        sa.Column("description", sa.String(length=512), nullable=False, comment="一句话业务说明"),
        sa.Column("category", sa.String(length=64), nullable=False, comment="业务分类"),
        sa.Column("icon", sa.String(length=64), nullable=False, comment="图标标识"),
        sa.Column("visibility", sa.String(length=32), nullable=False, comment="可见范围（private / workspace / public）"),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.true(), nullable=False, comment="是否启用上线"),
        sa.Column("target_type", sa.String(length=32), nullable=False, comment="底层目标类型（agent / team / skill）"),
        sa.Column("agent_uid", sa.String(length=64), nullable=True, comment="绑定主 Agent UID"),
        sa.Column("team_uid", sa.String(length=64), nullable=True, comment="绑定智能体团队 UID"),
        sa.Column("skill_uids_json", sa.JSON(), nullable=False, comment="固定挂载的技能 UID 列表"),
        sa.Column("kb_uids_json", sa.JSON(), nullable=False, comment="固定挂载的知识库 UID 列表"),
        sa.Column("model_uid", sa.String(length=64), nullable=True, comment="可选覆盖执行模型 UID"),
        sa.Column("enable_web_search", sa.Boolean(), server_default=sa.false(), nullable=False, comment="是否允许联网搜索"),
        sa.Column("enable_code_interpreter", sa.Boolean(), server_default=sa.true(), nullable=False, comment="是否允许代码解释器"),
        sa.Column("form_schema_json", sa.JSON(), nullable=False, comment="结构化输入表单字段 Schema"),
        sa.Column("allow_file_upload", sa.Boolean(), server_default=sa.true(), nullable=False, comment="是否允许上传文件"),
        sa.Column("require_file_upload", sa.Boolean(), server_default=sa.false(), nullable=False, comment="是否强制上传文件"),
        sa.Column("upload_hint", sa.String(length=255), nullable=False, comment="文件上传区提示文案"),
        sa.Column("allowed_extensions_json", sa.JSON(), nullable=False, comment="允许上传的文件后缀白名单"),
        sa.Column("prompt_template", sa.Text(), nullable=False, comment="后台指令渲染模板"),
        sa.Column("submit_button_text", sa.String(length=64), nullable=False, comment="提交按钮文案"),
        sa.Column("show_execution_steps", sa.Boolean(), server_default=sa.true(), nullable=False, comment="是否展示执行步骤"),
        sa.Column("run_count", sa.Integer(), nullable=False, comment="累计运行次数"),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False, comment="创建时间"),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False, comment="更新时间"),
        sa.Column("create_timestamp", sa.BigInteger(), nullable=False, comment="创建时间戳"),
        sa.Column("update_timestamp", sa.BigInteger(), nullable=False, comment="更新时间戳"),
        sa.Column("is_deleted", sa.BigInteger(), nullable=True, comment="逻辑删除标识"),
        sa.Column("status", sa.BigInteger(), nullable=True, comment="状态(通用字段)"),
        sa.PrimaryKeyConstraint("id"),
        comment="业务轻应用发布门户配置表",
    )
    op.create_index("uq_yp_published_app_uid", "yp_published_app", ["app_uid"], unique=True)
    op.create_index("uq_yp_published_app_code", "yp_published_app", ["code"], unique=True)
    op.create_index("idx_yp_published_app_vis", "yp_published_app", ["owner_id", "visibility", "is_enabled"], unique=False)


def downgrade() -> None:
    """回退删除业务轻应用发布门户配置表。"""
    op.drop_index("idx_yp_published_app_vis", table_name="yp_published_app")
    op.drop_index("uq_yp_published_app_code", table_name="yp_published_app")
    op.drop_index("uq_yp_published_app_uid", table_name="yp_published_app")
    op.drop_table("yp_published_app")
