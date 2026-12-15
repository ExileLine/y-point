# @Time    : 2026-12-14 11:35:00
# @Author  : yangyuexiong
# @File    : conftest.py

"""Pytest 全局隔离配置：默认禁用外部 Redis 依赖，并在每条用例前后重置内存态限流窗口。"""

import os

# 在首次导入 app.core.config / app.main 前注入默认测试环境变量，使直接执行 pytest 即可零依赖通过
os.environ.setdefault("REDIS_ENABLED", "False")
os.environ.setdefault("SCHEDULER_ENABLED", "False")

import pytest  # noqa: E402

from app.services.auth.auth_service import reset_login_rate_limit_for_tests  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_auth_rate_limits():
    """在每条测试前后清空进程内登录限流计数器，避免跨用例触发 429 干扰。"""
    reset_login_rate_limit_for_tests()
    yield
    reset_login_rate_limit_for_tests()
