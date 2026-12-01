# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 10:19:58
# @Author  : yangyuexiong
# @File    : retry_policy.py

"""安全模型操作共用的 HTTP 白名单、重试提示解析与有界退避。"""

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from random import uniform

RETRYABLE_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504, 529})


def retry_after_seconds(headers: Mapping[str, str]) -> float:
    """识别秒数、HTTP 日期和 SDK 使用的毫秒提示，忽略无效值。"""
    delays = [0.0]
    for name, multiplier in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        value = headers.get(name)
        if not value:
            continue
        try:
            delay = float(value) * multiplier
        except ValueError:
            if name != "retry-after":
                continue
            try:
                date = parsedate_to_datetime(value)
                delay = (date.replace(tzinfo=date.tzinfo or UTC) - datetime.now(UTC)).total_seconds()
            except (ValueError, OverflowError, TypeError):
                continue
        if math.isfinite(delay):
            delays.append(delay)
    return max(delays)


def retry_delay_seconds(attempt: int, base: float) -> float:
    """采用指数退避及等抖动，每次本地等待最多三十秒。"""
    ceiling = min(30.0, base * 2 ** (attempt - 1))
    return uniform(ceiling / 2, ceiling)
