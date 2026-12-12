# @Time    : 2026-12-10 15:50:00
# @Author  : yangyuexiong
# @File    : artifact.py

from enum import StrEnum


class ArtifactKind(StrEnum):
    """产物内容类型枚举。"""

    TEXT = "text"
    MARKDOWN = "markdown"
    CODE = "code"
    JSON = "json"
    HTML = "html"
    TABLE = "table"
    FILE = "file"
    IMAGE = "image"


class ArtifactStorageType(StrEnum):
    """产物存储介质枚举。"""

    INLINE_DB = "inline_db"
    LOCAL_FS = "local_fs"
    OBJECT_STORAGE = "object_storage"


class ArtifactState(StrEnum):
    """产物生命周期状态枚举。"""

    READY = "ready"
    DELETED = "deleted"
