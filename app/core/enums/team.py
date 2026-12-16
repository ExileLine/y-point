# @Time    : 2026-12-16 20:00:00
# @Author  : yangyuexiong
# @File    : team.py

from enum import Enum


class TeamCollaborationMode(str, Enum):
    """智能体团队协作模式。"""

    COORDINATOR = "coordinator"
    PIPELINE = "pipeline"
    PARALLEL_REVIEW = "parallel_review"


class TeamMemberRoleKind(str, Enum):
    """智能体团队成员岗位性质。"""

    SPECIALIST = "specialist"
    REVIEWER = "reviewer"
