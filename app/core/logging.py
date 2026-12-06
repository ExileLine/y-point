# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:01:33
# @Author  : yangyuexiong
# @File    : logging.py

"""应用日志格式配置。"""

import sys
from contextvars import ContextVar
from typing import Literal

from loguru import logger

current_request_id: ContextVar[str | None] = ContextVar("current_request_id", default=None)
current_client_ip: ContextVar[str | None] = ContextVar("current_client_ip", default=None)


def configure_application_logging(log_format: Literal["text", "json"], service: str) -> None:
    """为文字和 JSON 日志保留请求关联字段。"""
    text_format = "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function}:{line} | rid={extra[request_id]} | {message}"
    logger.configure(
        handlers=[dict(sink=sys.stderr, format=text_format, serialize=log_format == "json", backtrace=False, diagnose=False)],
        extra={
            "service": service,
            "request_id": None,
        },
    )
