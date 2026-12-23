# -*- coding: utf-8 -*-
# @Time    : 2026-12-23 09:40:00
# @Author  : yangyuexiong
# @File    : f3a9c5d1e802.py

"""add_workshop_tables"""

from alembic import op
import sqlalchemy as sa


revision = "f3a9c5d1e802"
down_revision = "d8e4a2b7c901"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建长文工坊工程主表与章节小节断点持久化表。"""
    op.create_table(
        "yp_workshop_project",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="主键 ID"),
        sa.Column("project_uid", sa.String(length=64), nullable=False, comment="工程唯一标识"),
        sa.Column("owner_id", sa.BigInteger(), nullable=False, comment="归属用户 ID"),
        sa.Column("title", sa.String(length=255), nullable=False, comment="书名或长文档标题"),
        sa.Column("topic_prompt", sa.Text(), nullable=False, comment="创作主题与核心内容要求"),
        sa.Column("doc_type", sa.String(length=32), nullable=False, comment="文档类型（book / whitepaper / handbook / batch_report）"),
        sa.Column("style_guide", sa.Text(), nullable=False, comment="统一文风、受众与写作约束"),
        sa.Column("glossary_json", sa.JSON(), nullable=False, comment="全局核心术语与约定映射"),
        sa.Column("target_total_words", sa.Integer(), nullable=False, comment="目标总字数"),
        sa.Column("agent_uid", sa.String(length=64), nullable=True, comment="绑定主笔 Agent UID"),
        sa.Column("model_uid", sa.String(length=64), nullable=True, comment="指定执行模型 UID"),
        sa.Column("kb_uids_json", sa.JSON(), nullable=False, comment="关联参考知识库 UID 列表"),
        sa.Column("enable_web_search", sa.Boolean(), server_default=sa.false(), nullable=False, comment="是否开启联网补充检索"),
        sa.Column("state", sa.String(length=32), nullable=False, comment="工程生命周期状态"),
        sa.Column("total_sections", sa.Integer(), nullable=False, comment="总小节数"),
        sa.Column("completed_sections", sa.Integer(), nullable=False, comment="已完成小节数"),
        sa.Column("failed_sections", sa.Integer(), nullable=False, comment="失败小节数"),
        sa.Column("actual_word_count", sa.Integer(), nullable=False, comment="已产出累计字数"),
        sa.Column("current_section_uid", sa.String(length=64), nullable=True, comment="当前正在撰写的小节 UID"),
        sa.Column("session_uid", sa.String(length=64), nullable=True, comment="归档交付会话 UID"),
        sa.Column("last_run_uid", sa.String(length=64), nullable=True, comment="最新交付或告警关联 Run UID"),
        sa.Column("markdown_artifact_uid", sa.String(length=64), nullable=True, comment="最新合稿 Markdown 产物 UID"),
        sa.Column("docx_artifact_uid", sa.String(length=64), nullable=True, comment="最新合稿 Word (.docx) 产物 UID"),
        sa.Column("error_message", sa.Text(), nullable=True, comment="最近错误摘要"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True, comment="开始撰写时间"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True, comment="完成交付时间"),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False, comment="创建时间"),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False, comment="更新时间"),
        sa.Column("create_timestamp", sa.BigInteger(), nullable=False, comment="创建时间戳"),
        sa.Column("update_timestamp", sa.BigInteger(), nullable=False, comment="更新时间戳"),
        sa.Column("is_deleted", sa.BigInteger(), nullable=True, comment="逻辑删除标识"),
        sa.Column("status", sa.BigInteger(), nullable=True, comment="状态(通用字段)"),
        sa.PrimaryKeyConstraint("id"),
        comment="长程作业与超长文档工坊工程主表",
    )
    op.create_index("uq_yp_workshop_project_uid", "yp_workshop_project", ["project_uid"], unique=True)
    op.create_index("idx_yp_workshop_proj_owner_state", "yp_workshop_project", ["owner_id", "state"], unique=False)

    op.create_table(
        "yp_workshop_section",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="主键 ID"),
        sa.Column("section_uid", sa.String(length=64), nullable=False, comment="小节唯一标识"),
        sa.Column("project_uid", sa.String(length=64), nullable=False, comment="所属工程 UID"),
        sa.Column("chapter_index", sa.Integer(), nullable=False, comment="所属章序号（从 1 开始）"),
        sa.Column("chapter_title", sa.String(length=255), nullable=False, comment="所属章标题"),
        sa.Column("section_index", sa.Integer(), nullable=False, comment="全局顺序序号（从 1 开始）"),
        sa.Column("title", sa.String(length=255), nullable=False, comment="小节标题"),
        sa.Column("outline_points_json", sa.JSON(), nullable=False, comment="本节提纲要点列表"),
        sa.Column("target_words", sa.Integer(), nullable=False, comment="本节目标字数"),
        sa.Column("state", sa.String(length=32), nullable=False, comment="小节状态"),
        sa.Column("content_markdown", sa.Text(), nullable=True, comment="本节完整正文 Markdown"),
        sa.Column("rolling_summary", sa.Text(), nullable=True, comment="本节承上启下滚动记忆摘要"),
        sa.Column("word_count", sa.Integer(), nullable=False, comment="本节实际字数"),
        sa.Column("retry_count", sa.Integer(), nullable=False, comment="重试次数"),
        sa.Column("error_message", sa.Text(), nullable=True, comment="失败错误信息"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True, comment="开始撰写时间"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True, comment="完成撰写时间"),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False, comment="创建时间"),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False, comment="更新时间"),
        sa.Column("create_timestamp", sa.BigInteger(), nullable=False, comment="创建时间戳"),
        sa.Column("update_timestamp", sa.BigInteger(), nullable=False, comment="更新时间戳"),
        sa.Column("is_deleted", sa.BigInteger(), nullable=True, comment="逻辑删除标识"),
        sa.Column("status", sa.BigInteger(), nullable=True, comment="状态(通用字段)"),
        sa.PrimaryKeyConstraint("id"),
        comment="长文工坊章节小节持久化与滚动摘要表",
    )
    op.create_index("uq_yp_workshop_section_uid", "yp_workshop_section", ["section_uid"], unique=True)
    op.create_index("idx_yp_workshop_sec_proj_order", "yp_workshop_section", ["project_uid", "section_index"], unique=False)


def downgrade() -> None:
    """回退删除长文工坊相关数据表。"""
    op.drop_index("idx_yp_workshop_sec_proj_order", table_name="yp_workshop_section")
    op.drop_index("uq_yp_workshop_section_uid", table_name="yp_workshop_section")
    op.drop_table("yp_workshop_section")

    op.drop_index("idx_yp_workshop_proj_owner_state", table_name="yp_workshop_project")
    op.drop_index("uq_yp_workshop_project_uid", table_name="yp_workshop_project")
    op.drop_table("yp_workshop_project")
