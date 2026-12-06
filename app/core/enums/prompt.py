# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:23:08
# @Author  : yangyuexiong
# @File    : prompt.py

"""提示词资料来源及上下文预算范围。"""

from enum import StrEnum


class ContextBudgetScope(StrEnum):
    """区分已构造的完整请求与提前拒绝时仅有的当前输入下限。"""

    COMPLETE_REQUEST = "complete_request"
    SUBMISSION_PREFLIGHT = "submission_preflight"
    CURRENT_INPUT_LOWER_BOUND = "current_input_lower_bound"


class PromptDataSource(StrEnum):
    """模型可见资料的来源类型。"""

    WORKSPACE_DELIVERY = "workspace_delivery"
    WORKSPACE_ASSIGNMENT = "workspace_assignment"
    WORKSPACE_EVIDENCE = "workspace_evidence"
    ATTACHMENT = "attachment"
    TOOL_RESULT = "tool_result"
    MCP_RESULT = "mcp_result"
    SCRIPT_RESULT = "script_result"
    KNOWLEDGE = "knowledge"
    KNOWLEDGE_SCOPE = "knowledge_scope"
    SKILL_CATALOG = "skill_catalog"
    MEMORY = "memory"
    CONVERSATION_HISTORY = "conversation_history"
