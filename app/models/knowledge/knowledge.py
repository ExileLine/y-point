# -*- coding: utf-8 -*-
# @Time    : 2026-11-03 11:45:44
# @Author  : yangyuexiong
# @File    : knowledge.py

"""知识库、不可变文档与索引代、处理任务及运行检索引用。"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Integer, JSON, Numeric, String, Text, UniqueConstraint, event
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import KnowledgeJobState, KnowledgeIndexState, KnowledgeSearchMode, KnowledgeProcessingMode
from app.models.base import CustomBaseModel, ShanghaiDateTime


class KnowledgeBase(CustomBaseModel):
    """知识库由创建者管理，活动索引仅在完整构建后原子切换。"""

    __table_name__ = "knowledge_base"
    __table_args__ = (
        {
            "comment": "私有知识库与索引配置",
        },
    )

    owner_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="知识库所有者 ID")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="知识库名称")
    description: Mapped[str | None] = mapped_column(String(1024), nullable=True, comment="知识库说明")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="最新配置及文档清单版本")
    active_index_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="完整发布的活动索引代 ID")
    search_mode: Mapped[str] = mapped_column(String(16), nullable=False, default=KnowledgeSearchMode.KEYWORD, comment="关键词或混合检索")
    embedding_model_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="实际验证的嵌入模型 ID")
    chunk_size: Mapped[int] = mapped_column(Integer, nullable=False, default=800, comment="规范提取文本的分块字符上限")
    chunk_overlap: Mapped[int] = mapped_column(Integer, nullable=False, default=100, comment="相邻片段重叠字符数")
    embedding_token_budget: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="单次构建的嵌入输入预算，空值不限制累计 Token")
    embedding_cost_budget: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True, comment="单次构建的嵌入估算费用上限")

    processing_mode: Mapped[str] = mapped_column(String(16), nullable=False, default=KnowledgeProcessingMode.AUTO, comment="原文或增强加工策略")
    processing_model_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="独立配置的文档加工模型 ID")
    processing_token_budget: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="单次构建跨重试的加工预留 Token 上限，空值不限制累计 Token")
    processing_cost_budget: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True, comment="单次构建加工估算费用上限，按模型币种")


class KnowledgeShare(CustomBaseModel):
    """指定用户只读授权，与 Agent 共享分别管理。"""

    __table_name__ = "knowledge_share"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "user_id", name="uq_yp_knowledge_share"),
        {
            "comment": "知识库指定只读共享",
        },
    )

    knowledge_base_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="知识库 ID")
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="获得只读授权的用户 ID")


class KnowledgeDocument(CustomBaseModel):
    """文档标识保持稳定，更新生成新上传版本，删除立即阻断旧代检索。"""

    __table_name__ = "knowledge_document"
    __table_args__ = (
        {
            "comment": "知识库文档与当前上传版本",
        },
    )

    knowledge_base_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="知识库 ID")
    filename: Mapped[str] = mapped_column(String(255), nullable=False, comment="展示用文件名")
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="当前上传版本号")

    processing_options: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, comment="文档处理覆盖配置，索引任务固定快照")


class KnowledgeDocumentVersion(CustomBaseModel):
    """保存私有文件引用及规范提取原文，引用位置对应此不可变版本。"""

    __table_name__ = "knowledge_document_version"
    __table_args__ = (
        UniqueConstraint("document_id", "version", name="uq_yp_knowledge_document_version"),
        {
            "comment": "知识文档上传与提取版本",
        },
    )

    document_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="文档 ID")
    version: Mapped[int] = mapped_column(Integer, nullable=False, comment="上传版本号")
    artifact_id: Mapped[str] = mapped_column(String(36), nullable=False, comment="私有原始文件 ID")
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, comment="原始文件摘要")
    filename: Mapped[str] = mapped_column(String(255), nullable=False, comment="该上传版本的原始文件名")
    media_type: Mapped[str] = mapped_column(String(128), nullable=False, comment="校验后的原始文件类型")
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False, comment="原始文件字节数")
    extracted_text: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True, comment="规范提取原文，片段位置以此为准")
    blocks: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="提取块的页码标题及原文偏移")

    parser_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="解析器及文档选择配置的缓存摘要")
    processing_metadata: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, comment="文档解析摘要及 PDF 逐页分类、OCR 质量与布局提示")


class KnowledgeIndex(CustomBaseModel):
    """一代完整索引绑定文档清单及嵌入身份，发布失败保留旧代。"""

    __table_name__ = "knowledge_index"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "revision", name="uq_yp_knowledge_index_revision"),
        {
            "comment": "知识库不可变索引代",
        },
    )

    knowledge_base_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="知识库 ID")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, comment="调度时知识库配置版本")
    state: Mapped[str] = mapped_column(String(24), nullable=False, default=KnowledgeIndexState.BUILDING, comment="索引构建及发布状态")
    configuration: Mapped[dict] = mapped_column(JSON, nullable=False, comment="固定的检索分块及模型维度配置")
    document_versions: Mapped[list] = mapped_column(JSON, nullable=False, comment="此代固定的文档版本 ID 清单")
    processing_metadata: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, comment="按文档版本 ID 固定的已发布解析摘要")
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="已发布片段数量")


class KnowledgeChunk(CustomBaseModel):
    """片段与原文位置及向量一起发布，关键词采用数据库原生全文检索。"""

    __table_name__ = "knowledge_chunk"
    __table_args__ = (
        UniqueConstraint("index_id", "document_version_id", "position", name="uq_yp_knowledge_chunk_position"),
        {
            "comment": "知识索引片段与向量",
        },
    )

    index_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="固定索引代 ID")
    document_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="文档 ID")
    document_version_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="原文上传版本 ID")
    position: Mapped[int] = mapped_column(Integer, nullable=False, comment="版本内片段序号")
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="与规范提取原文偏移完全一致的片段")
    search_terms: Mapped[str] = mapped_column(Text, nullable=False, comment="跨数据库一致的中文二元及拉丁词项")
    start_offset: Mapped[int] = mapped_column(Integer, nullable=False, comment="规范提取原文起始字符位置")
    end_offset: Mapped[int] = mapped_column(Integer, nullable=False, comment="规范提取原文结束字符位置")
    page: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="PDF 实际页号，其他格式为空")
    heading: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="所属章节标题")
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="固定模型和维度的单位长度向量")

    source_locator: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="原文或表格工作表及单元格范围")
    knowledge_notes: Mapped[str | None] = mapped_column(Text, nullable=True, comment="模型对本片段的解释，仅辅助检索，原文独立保留")
    retrieval_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="含来源上下文及模型解释的检索文本")


class KnowledgeEnrichmentCache(CustomBaseModel):
    """按文档、证据及模型配置隔离已验证加工结果，重试不重复成功调用。"""

    __table_name__ = "knowledge_enrichment_cache"
    __table_args__ = (
        UniqueConstraint("document_version_id", "fingerprint", name="uq_yp_knowledge_enrichment_version_key"),
        {
            "comment": "知识文档加工结果缓存",
        },
    )

    document_version_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="不可变原始文档版本 ID")
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, comment="证据批次、解析与模型身份及提示版本摘要")
    notes: Mapped[dict] = mapped_column(JSON, nullable=False, comment="已校验的片段位置到解释文本映射")


class KnowledgeJob(CustomBaseModel):
    """任务租约及阶段持久化，取消、超时和重试都不能发布过期代。"""

    __table_name__ = "knowledge_job"
    __table_args__ = (
        {
            "comment": "知识索引异步处理任务",
        },
    )

    index_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True, comment="目标索引代 ID")
    owner_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="任务所属用户 ID")
    state: Mapped[str] = mapped_column(String(24), nullable=False, default=KnowledgeJobState.UPLOADED, index=True, comment="处理阶段及终态")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="已领取尝试次数")
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True, comment="当前领取租约令牌")
    lease_expires_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="租约到期时间")
    retry_at: Mapped[datetime | None] = mapped_column(
        ShanghaiDateTime().with_variant(DATETIME(fsp=6), "mysql"),
        nullable=True,
        comment="自动重试最早领取时间",
    )
    retry_deadline_at: Mapped[datetime | None] = mapped_column(
        ShanghaiDateTime().with_variant(DATETIME(fsp=6), "mysql"),
        nullable=True,
        comment="自动恢复窗口截止时间",
    )
    failure_code: Mapped[str | None] = mapped_column(String(48), nullable=True, comment="脱敏失败类别")
    progress: Mapped[list] = mapped_column(JSON, nullable=False, default=list, comment="阶段履历及明确跳过原因")
    reserved_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="跨重试保守预留的嵌入输入用量")
    embedding_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="上游已报告嵌入输入用量")
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True, comment="已报告输入用量对应的估算费用")

    processing_reserved_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="跨重试加工输入和输出保守预留用量")
    processing_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="加工模型累计已报告 Token，未报告为空")
    processing_call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="已发起文档加工模型调用数，含失败请求")
    processing_estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True, comment="加工模型累计已报告用量的估算费用")
    processing_usage: Mapped[list] = mapped_column(JSON, nullable=False, default=list, comment="加工模型逐次用量、币种和耗时，不保存提示与响应")


class AgentKnowledgeBase(CustomBaseModel):
    """Agent 保存可选知识库，实际用户的授权在每轮重新核对。"""

    __table_name__ = "agent_knowledge_base"
    __table_args__ = (
        UniqueConstraint("agent_id", "knowledge_base_id", name="uq_yp_agent_knowledge_base"),
        {
            "comment": "智能体关联知识库",
        },
    )

    agent_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="智能体 ID")
    knowledge_base_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="关联知识库 ID")


class RunKnowledgeBase(CustomBaseModel):
    """运行固定实际可访问的索引代，后续发布不改变此轮检索。"""

    __table_name__ = "run_knowledge_base"
    __table_args__ = (
        UniqueConstraint("run_id", "knowledge_base_id", name="uq_yp_run_knowledge_base"),
        {
            "comment": "运行知识库索引快照",
        },
    )

    run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True, comment="运行 ID")
    knowledge_base_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="知识库 ID")
    index_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="提交时发布的索引代，未就绪时为空")


class KnowledgeRetrieval(CustomBaseModel):
    """保存检索审计与固定引用，事件中不保存文档或查询正文。"""

    __table_name__ = "knowledge_retrieval"
    __table_args__ = (
        {
            "comment": "运行知识检索脱敏审计",
        },
    )

    run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True, comment="运行 ID")
    owner_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="实际检索用户 ID")
    query_hash: Mapped[str] = mapped_column(String(64), nullable=False, comment="查询正文 SHA256")
    references: Mapped[list] = mapped_column(JSON, nullable=False, comment="实际返回的索引及片段引用，不含正文")
    embedding_usage: Mapped[list] = mapped_column(JSON, nullable=False, default=list, comment="本次各模型嵌入用量及估算费用")
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, comment="实际返回命中数")
    byte_count: Mapped[int] = mapped_column(Integer, nullable=False, comment="实际交付片段字节数")
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, comment="检索耗时毫秒数")


@event.listens_for(KnowledgeChunk.__table__, "after_create")
def _create_knowledge_keyword_index(_target, connection, **_kwargs) -> None:
    """创建对应方言的全文设施，向量扩展不影响数据库初始化。"""
    dialect = connection.dialect.name
    if dialect == "sqlite":
        connection.exec_driver_sql("CREATE VIRTUAL TABLE IF NOT EXISTS yp_knowledge_fts USING fts5(terms, index_id UNINDEXED, chunk_id UNINDEXED)")
    elif dialect == "postgresql":
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_yp_knowledge_native_terms ON yp_knowledge_chunk USING gin (to_tsvector('simple', search_terms))",
        )
    elif dialect == "mysql":
        connection.exec_driver_sql("CREATE FULLTEXT INDEX ix_yp_knowledge_native_terms ON yp_knowledge_chunk (search_terms)")



@event.listens_for(KnowledgeChunk.__table__, "before_drop")
def _drop_knowledge_keyword_index(_target, connection, **_kwargs) -> None:
    """SQLite 删除片段表时先删除虚拟表及其内部辅助表。"""
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("DROP TABLE IF EXISTS yp_knowledge_fts")
