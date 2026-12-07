# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 08:18:25
# @Author  : yangyuexiong
# @File    : evaluate_workspace_routing.py

"""用标注样本评估工作区语义派发，输出准确率与模型调用次数。"""

import argparse
import asyncio
import json
from pathlib import Path
from time import perf_counter
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, TypeAdapter
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import WorkspaceExecution, WorkspaceMode
from app.models.identity.admin import Admin
from app.services.workspace.workspace_dispatch import workspace_route_candidates
from app.services.workspace.workspace_routing import plan_workspace_tasks, workspace_text_models


class RoutingSample(BaseModel):
    """一条带预期成员和可选执行顺序的语义派发样本。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    label: str = Field(min_length=1, description="用于匹配报告的样本名称", examples=["销售月报"])
    message: str = Field(min_length=1, description="交给语义路由的原始问题", examples=["请生成销售月报"])
    expected_agent_ids: list[PositiveInt] = Field(description="当前环境中预期派发的成员 ID", examples=[[23], []])
    sequential: bool = Field(default=False, description="是否要求按给定 ID 列表依序执行", examples=[True, False])


async def evaluate(owner_id: int, model_id: int | None, samples: list[RoutingSample], *, batched: bool = False) -> dict:
    """使用正式目录和模型执行样本，记录精确匹配、误派、漏派和顺序。"""
    config = get_config()
    engine = create_async_engine(config.database_url, echo=False)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    results = []
    try:
        async with sessions() as db:
            owner = await db.get(Admin, owner_id)
            if owner is None or owner.status != 1 or owner.is_deleted:
                raise ValueError("指定账号不可用")
            if model_id is not None and not await workspace_text_models(db, model_id):
                raise ValueError("指定文本模型当前不可用")
            candidates, versions = await workspace_route_candidates(db, owner_id)
        for sample in samples:
            if set(sample.expected_agent_ids) - versions.keys():
                raise ValueError(f"{sample.label} 的预期成员不在当前账号的可路由目录")
        for sample in samples:
            started = perf_counter()
            expected = set(sample.expected_agent_ids)
            async with sessions() as db:
                try:
                    decision = await plan_workspace_tasks(
                        db,
                        WorkspaceMode.AUTO,
                        sample.message,
                        candidates,
                        [],
                        actor_id=owner_id,
                        preferred_model_id=model_id,
                        enable_recall=not batched,
                    )
                except CustomException as exc:
                    results.append(dict(label=sample.label, failed=True, status_code=exc.status_code, catalog_size=len(candidates)))
                    continue
            ids = [assignment.agent_id for assignment in decision.assignments]
            actual = set(ids)
            recall = decision.recall or {}
            order_correct = not sample.sequential or (decision.execution == WorkspaceExecution.SEQUENTIAL and ids == sample.expected_agent_ids)
            results.append(dict(
                label=sample.label,
                catalog_size=len(candidates),
                assigned=ids,
                exact=actual == expected and order_correct,
                misrouted=bool(actual - expected),
                missed=bool(expected - actual),
                clarification=bool(decision.question),
                order_correct=order_correct,
                hybrid=bool(recall.get("hybrid")),
                strategy=recall.get("strategy", "single_batch"),
                all_targets_recalled=expected <= set(recall.get("shortlist_ids", [])) if expected and recall.get("hybrid") else None,
                text_calls=recall.get("model_calls", 0),
                embedding_calls=recall.get("embedding_calls", 0),
                elapsed_ms=round((perf_counter() - started) * 1000),
            ))
    finally:
        await engine.dispose()
    successful = [result for result in results if not result.get("failed")]
    exact = sum(result["exact"] for result in successful)
    misrouted = sum(result["misrouted"] for result in successful)
    missed = sum(result["missed"] for result in successful)
    hybrid_targets = [result for result in successful if result["all_targets_recalled"] is not None]
    text_calls = sum(result["text_calls"] for result in successful)
    embedding_calls = sum(result["embedding_calls"] for result in successful)
    return dict(
        catalog_size=len(candidates),
        routing_requested="batched" if batched else ("hybrid" if config.WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID is not None else "keyword"),
        requested_text_model_id=model_id,
        configured_embedding_model_id=None if batched else config.WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID,
        configured_top_k=None if batched else config.WORKSPACE_CHAT_ROUTING_TOP_K,
        keyword_samples=sum(result["strategy"] == "keyword" for result in successful),
        hybrid_samples=sum(result["hybrid"] for result in successful),
        samples=len(results),
        failed=len(results) - len(successful),
        exact=exact,
        exact_rate=round(exact / len(results), 4),
        misrouted=misrouted,
        misroute_rate=round(misrouted / len(successful), 4) if successful else None,
        missed=missed,
        miss_rate=round(missed / len(successful), 4) if successful else None,
        hybrid_target_samples=len(hybrid_targets),
        hybrid_incomplete_shortlist=sum(not result["all_targets_recalled"] for result in hybrid_targets),
        hybrid_missed_with_all_targets_recalled=sum(result["all_targets_recalled"] and result["missed"] for result in hybrid_targets),
        text_calls=text_calls,
        embedding_calls=embedding_calls,
        mean_calls_per_success=round((text_calls + embedding_calls) / len(successful), 2) if successful else None,
        results=results,
    )


def main() -> None:
    """读取标注文件并输出 JSON，返回非零状态表示有样本执行失败。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-id", required=True, type=int, help="拥有或共享目标目录的活跃账号 ID")
    parser.add_argument("--model-id", type=int, help="优先使用的文本模型 ID")
    parser.add_argument("--samples", required=True, type=Path, help="包含 label、message、expected_agent_ids 的 JSON 数组")
    parser.add_argument("--batched", action="store_true", help="跳过候选召回，直接使用原分批路由基线")
    args = parser.parse_args()
    try:
        adapter = TypeAdapter(Annotated[list[RoutingSample], Field(min_length=1)])
        samples = adapter.validate_json(args.samples.read_bytes())
        report = asyncio.run(evaluate(args.owner_id, args.model_id, samples, batched=args.batched))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
