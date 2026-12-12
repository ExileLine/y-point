# @Time    : 2026-12-10 15:50:00
# @Author  : yangyuexiong
# @File    : system.py

from enum import StrEnum


class UserStatus(StrEnum):
    """用户账户状态枚举。"""

    normal = "正常"
    disable = "禁用"


class Environment(StrEnum):
    """应用运行环境枚举。"""

    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class TriggerType(StrEnum):
    """定时任务触发器类型枚举。"""

    date = "date"
    interval = "interval"
    cron = "cron"


class LoginType(StrEnum):
    """用户登录并发策略枚举。"""

    single = "single"
    many = "many"
