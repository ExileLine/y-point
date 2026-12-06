# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:23:08
# @Author  : yangyuexiong
# @File    : identity.py

"""用户身份和资源可见性。"""

from enum import Enum, StrEnum


class UserStatus(str, Enum):
    normal = "正常"
    disable = "禁用"


class Visibility(StrEnum):
    """用户资源的可见范围。"""

    PRIVATE = "private"
    PUBLIC = "public"


class UserRole(StrEnum):
    """平台用户的访问角色。"""

    ADMIN = "admin"
    USER = "user"


class AuditResourceType(StrEnum):
    """审计事件关联的业务资源。"""

    APPROVAL = "approval"
    AUTH_SESSION = "auth_session"
    WORKFLOW = "workflow"
    WORKSPACE_TURN = "workspace_turn"
