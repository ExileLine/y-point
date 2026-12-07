# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 14:35:41
# @Author  : yangyuexiong
# @File    : retrieval_settings.py

"""供知识检索、索引和个人记忆向量任务使用的设置。"""

from dataclasses import dataclass

from app.core.config import BaseConfig, get_config
from app.core.enums import KnowledgeVectorBackend


@dataclass(frozen=True)
class RetrievalSettings:
    """固定本次请求或 Worker 使用的向量后端、阈值和模型选择。"""

    vector_backend: KnowledgeVectorBackend
    keyword_min_coverage: float
    search_timeout: int
    embedding_timeout: int
    rerank_model_id: int | None
    memory_embedding_model_id: int | None

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "RetrievalSettings":
        """从入口配置提取设置，兼容直接调用时省略设置。"""
        source = config if config is not None else get_config()
        return cls(
            vector_backend=source.KNOWLEDGE_VECTOR_BACKEND,
            keyword_min_coverage=source.KNOWLEDGE_KEYWORD_MIN_COVERAGE,
            search_timeout=source.KNOWLEDGE_SEARCH_TIMEOUT_SECONDS,
            embedding_timeout=source.KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS,
            rerank_model_id=source.KNOWLEDGE_RERANK_MODEL_ID,
            memory_embedding_model_id=source.MEMORY_EMBEDDING_MODEL_ID,
        )
