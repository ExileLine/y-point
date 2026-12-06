# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:23:08
# @Author  : yangyuexiong
# @File    : skill.py

"""Skill 文件分类和执行阶段。"""

from enum import StrEnum


class SkillActivityPhase(StrEnum):
    """由固定技能资源和执行证据确认的公开阶段。"""

    INSTRUCTIONS = "instructions"
    RESOURCE = "resource"
    SCRIPT = "script"


class SkillFileKind(StrEnum):
    """Skill 文件包中用于界面和能力校验的资源类别。"""

    INSTRUCTION = "instruction"
    REFERENCE = "reference"
    SCRIPT = "script"
    TEMPLATE = "template"
    SCHEMA = "schema"
    ASSET = "asset"
    TEXT = "text"
