# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 17:54:20
# @Author  : yangyuexiong
# @File    : prompt_history.py

"""使用所有者提供的评测输入比较两个不可变指令版本。"""

import asyncio
from hashlib import sha256
from time import monotonic

from langchain_core.messages import HumanMessage, SystemMessage
from loguru import logger

from app.core.custom_exception import CustomException
from app.models.prompt_history import PromptVersion

def prompt_record(agent_id: int, version: int, content: str, editor_id: int) -> PromptVersion:
    """固定原文的字节指纹，包括换行和空白。"""
    return PromptVersion(agent_id=agent_id, version=version, content=content, digest=sha256(content.encode()).hexdigest(), editor_id=editor_id)


async def read_version(db, agent_id: int, version: int) -> PromptVersion:
    """在已授权的 Agent 下读取指定版本。"""
    row = await db.get(PromptVersion, (agent_id, version))
    if row is None:
        raise CustomException(status_code=404, custom_code=10002, detail="系统指令版本不存在")
    return row


async def compare_samples(model, versions, timeout: float, samples) -> list[dict]:
    """两版使用同一输入，预期文本仅供调用结束后核对。"""
    results = []
    for index, sample in enumerate(samples, start=1):
        question = HumanMessage(content=sample.question)
        answers = []
        for version, content in versions:
            started = monotonic()
            result = dict(version=version, answer="", total_tokens=None, automatic_pass=None, error=None)
            try:
                async with asyncio.timeout(timeout):
                    response = await model.ainvoke([SystemMessage(content=content), question])
                answer = str(response.text)
                result.update(answer=answer, total_tokens=(response.usage_metadata or {}).get("total_tokens"))
                if not answer.strip():
                    result["error"] = "模型未返回正文"
                elif sample.expected_contains is not None:
                    result["automatic_pass"] = sample.expected_contains in answer
            except Exception as exc:
                logger.warning("指令评测调用失败 error_type={}", type(exc).__name__)
                result["error"] = "模型调用超时" if isinstance(exc, TimeoutError) else "模型调用失败"
            result["elapsed_ms"] = round((monotonic() - started) * 1000)
            answers.append(result)
        expected = f"回答包含「{sample.expected_contains}」" if sample.expected_contains is not None else "人工判读"
        results.append(dict(label=f"样本 {index}", question=sample.question, expected_contains=sample.expected_contains, expected=expected, answers=answers))
    return results
