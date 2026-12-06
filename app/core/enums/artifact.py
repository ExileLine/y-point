# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:23:08
# @Author  : yangyuexiong
# @File    : artifact.py

"""产物状态、来源和预览类型。"""

from enum import StrEnum


class ArtifactState(StrEnum):
    """附件和生成文件的生命周期。"""

    PENDING = "pending"
    READY = "ready"
    DELETED = "deleted"


class ArtifactCleanupResult(StrEnum):
    """开发文件清理的逐项物理删除结果。"""

    DELETED = "deleted"
    ALREADY_MISSING = "already_missing"
    FAILED = "failed"


class ArtifactPreviewKind(StrEnum):
    """私有文件内容预览的展示方式。"""

    TEXT = "text"
    MARKDOWN = "markdown"
    HTML = "html"
    SHEETS = "sheets"


class ArtifactOrigin(StrEnum):
    """文件进入平台的来源。"""

    UPLOAD = "upload"
    SKILL_RESOURCE = "skill_resource"
    GENERATED = "generated"
