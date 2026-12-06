# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 11:31:31
# @Author  : yangyuexiong
# @File    : knowledge_content.py

"""知识解析器共用的规范原文、结构与失败类型。"""

import unicodedata
from dataclasses import dataclass, field

from app.core.enums import KnowledgeFailure

MAX_TEXT_CHARACTERS = 500000


class KnowledgeProcessingError(ValueError):
    """携带脱敏失败类别，原始文件和上游异常不写入日志。"""

    def __init__(self, code: KnowledgeFailure):
        """保存可持久化和安全对外展示的失败类别。"""
        self.code = code
        super().__init__(code.value)


@dataclass(frozen=True)
class ParsedKnowledge:
    """规范原文和可追溯页面标题块。"""

    text: str
    blocks: list[dict]
    metadata: dict = field(default_factory=dict)


def normalize_knowledge_text(text: str) -> str:
    """统一换行和 Unicode，保留可直接切片核对的规范原文。"""
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    return "\n".join((line.rstrip() for line in text.replace("\x00", "").splitlines())).strip()
