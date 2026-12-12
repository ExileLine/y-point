# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : tasks.py

from loguru import logger


async def test_async_task(*args, **kwargs):
    """执行示例异步任务并记录调度结果。"""
    logger.info("执行示例异步任务")


def test_sync_task(*args, **kwargs):
    """执行示例同步任务并记录调度结果。"""
    logger.info("执行示例同步任务")
