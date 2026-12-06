# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 11:32:38
# @Author  : yangyuexiong
# @File    : run_errors.py

"""运行租约和预算的领域异常。"""


class RunConflictError(Exception):
    """表示运行状态已变化或执行器不再持有有效租约。"""


class TokenBudgetExceeded(Exception):
    """表示运行余额不足以预留模型请求，或实报 Token 已达到上限。"""
