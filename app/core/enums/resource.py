# @Time    : 2026-12-10 15:50:00
# @Author  : yangyuexiong
# @File    : resource.py

from enum import StrEnum


class SkillLoadMode(StrEnum):
    """Skill 注入加载策略枚举。"""

    ON_DEMAND = "on_demand"
    ALWAYS_INJECT = "always_inject"


class SkillState(StrEnum):
    """Skill 生命周期状态枚举。"""

    DRAFT = "draft"
    ACTIVE = "active"
    DISABLED = "disabled"
    ARCHIVED = "archived"


class KnowledgeBaseState(StrEnum):
    """知识库索引就绪状态枚举。"""

    EMPTY = "empty"
    INDEXING = "indexing"
    READY = "ready"
    ERROR = "error"
    ARCHIVED = "archived"


class KnowledgeRetrievalMode(StrEnum):
    """知识库检索模式枚举。"""

    HYBRID = "hybrid"
    SEMANTIC = "semantic"
    KEYWORD = "keyword"
