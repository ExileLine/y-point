# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 17:54:20
# @Author  : yangyuexiong
# @File    : prompt_history.py

"""使用所有者提供的评测输入比较两个不可变指令版本。"""

import asyncio
import json
from statistics import mean
from hashlib import sha256
from time import monotonic

from langchain_core.messages import HumanMessage, SystemMessage
from loguru import logger

from app.core.custom_exception import CustomException
from app.models.agents.prompt_history import PromptVersion

def prompt_record(agent_id: int, version: int, content: str, editor_id: int) -> PromptVersion:
    """固定原文的字节指纹，包括换行和空白。"""
    return PromptVersion(agent_id=agent_id, version=version, content=content, digest=sha256(content.encode()).hexdigest(), editor_id=editor_id)


async def read_version(db, agent_id: int, version: int) -> PromptVersion:
    """在已授权的 Agent 下读取指定版本。"""
    row = await db.get(PromptVersion, (agent_id, version))
    if row is None:
        raise CustomException(status_code=404, custom_code=10002, detail="系统指令版本不存在")
    return row


def evaluate_answer(answer: str, sample) -> dict[str, bool]:
    """以确定性规则检查子串、完整答案和 JSON 对象键。"""
    checks = {}
    if sample.expected_contains is not None:
        checks["contains"] = sample.expected_contains in answer
    if sample.expected_exact is not None:
        checks["exact"] = answer.strip() == sample.expected_exact
    if sample.expected_json_keys is not None:
        try:
            value = json.loads(answer)
        except (ValueError, RecursionError):
            value = None
        checks["json_keys"] = isinstance(value, dict) and all(key in value for key in sample.expected_json_keys)
    return checks


def summarize_evaluation(samples: list[dict], versions: tuple[int, int]) -> list[dict]:
    """逐版本汇总通过率、覆盖率、失败数、耗时和有上报的 Token。"""
    metrics = []
    for version in versions:
        answers = [answer for sample in samples for answer in sample["answers"] if answer["version"] == version]
        automatic = [answer["automatic_pass"] for answer in answers if answer.get("automatic_pass") is not None]
        manual = [answer["manual_pass"] for answer in answers if answer.get("manual_pass") is not None]
        tokens = [answer["total_tokens"] for answer in answers if answer.get("total_tokens") is not None]
        latencies = [answer["elapsed_ms"] for answer in answers if answer.get("elapsed_ms") is not None]
        metrics.append(
            dict(
                version=version,
                samples=len(answers),
                errors=sum(bool(answer.get("error")) for answer in answers),
                automatic_evaluated=len(automatic),
                automatic_pass_rate=sum(automatic) / len(automatic) if automatic else None,
                manual_reviewed=len(manual),
                manual_pass_rate=sum(manual) / len(manual) if manual else None,
                avg_elapsed_ms=round(mean(latencies), 1) if latencies else None,
                tokens_reported=len(tokens),
                total_tokens=sum(tokens) if tokens else None,
            )
        )
    return metrics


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
                else:
                    checks = evaluate_answer(answer, sample)
                    if checks:
                        result.update(checks=checks, automatic_pass=all(checks.values()))
            except Exception as exc:
                logger.warning("指令评测调用失败 error_type={}", type(exc).__name__)
                result["error"] = "模型调用超时" if isinstance(exc, TimeoutError) else "模型调用失败"
            result["elapsed_ms"] = round((monotonic() - started) * 1000)
            answers.append(result)
        expectations = []
        if sample.expected_contains is not None:
            expectations.append(f"回答包含「{sample.expected_contains}」")
        if sample.expected_exact is not None:
            expectations.append(f"完整回答为「{sample.expected_exact}」")
        if sample.expected_json_keys is not None:
            expectations.append("JSON 对象包含键 " + "、".join(sample.expected_json_keys))
        results.append(dict(label=f"样本 {index}", **sample.model_dump(), expected="，".join(expectations) or "人工判读", answers=answers))
    return results
