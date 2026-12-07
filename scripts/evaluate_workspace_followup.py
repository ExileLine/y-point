# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 19:14:00
# @Author  : yangyuexiong
# @File    : evaluate_workspace_followup.py

"""从工作区首轮真实运行计算补证前后的结论差异和调用开销。"""

import argparse
import asyncio
import json
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_config
from app.core.enums import RunState, WorkspaceCoordination, WorkspaceFollowup, WorkspaceSummaryStatus
from app.models.workspace.workspace_thread import WorkspaceDispatch, WorkspaceThread
from app.services.workspace.workspace_coordination import workspace_runs


class FollowupPair(BaseModel):
    """预先标注结论口径，记录两份交付的人工判读值。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    label: str = Field(min_length=1, description="不含业务正文的样本标识", examples=["refund-01"])
    off_thread_id: UUID = Field(description="关闭补证的首轮对话 ID", examples=["f2bf34ca-e8cc-4ce2-b2ad-750761504a90"])
    on_thread_id: UUID = Field(description="开启补证的首轮对话 ID", examples=["f2bf34ca-e8cc-4ce2-b2ad-750761504a91"])
    expected: str = Field(min_length=1, description="根据原始证据预先确定的结论代码", examples=["no_gap"])
    off: str | None = Field(min_length=1, description="关闭组最终交付的结论代码，无法判断时填 null", examples=["gap"])
    on: str | None = Field(min_length=1, description="开启组最终交付的结论代码，无法判断时填 null", examples=["no_gap"])


def _rate(values: list[bool | None]) -> float | None:
    """按可判读的结果计算比例，无可判读结果时返回空值。"""
    judged = [value for value in values if value is not None]
    return sum(judged) / len(judged) if judged else None


async def evaluate(owner_id: int, samples: list[FollowupPair]) -> dict:
    """核对对照有效性并计算结论变化、准确度、实际补证率和成本。"""
    if not samples:
        raise ValueError("至少需要一条对照")
    labels = {sample.label for sample in samples}
    thread_ids = {thread_id for sample in samples for thread_id in (sample.off_thread_id, sample.on_thread_id)}
    if len(labels) != len(samples) or len(thread_ids) != 2 * len(samples):
        raise ValueError("样本标识和两组会话应各自唯一")
    engine = create_async_engine(get_config().database_url, hide_parameters=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    results = []
    try:
        async with sessions() as db:
            for sample in samples:
                arms = []
                for enabled, thread_id, label in ((False, sample.off_thread_id, sample.off), (True, sample.on_thread_id, sample.on)):
                    thread = await db.get(WorkspaceThread, str(thread_id))
                    dispatch = await db.get(WorkspaceDispatch, (str(thread_id), 1))
                    if thread is None or thread.owner_id != owner_id or thread.is_deleted or dispatch is None:
                        raise ValueError(f"{sample.label} 的会话不可读或缺少首轮")
                    if dispatch.allow_followup != enabled or dispatch.coordination != WorkspaceCoordination.COMPLETED or not dispatch.summary:
                        raise ValueError(f"{sample.label} 的补证开关或交付终态不符合分组")
                    summary_status = dispatch.summary.get("summary_status")
                    if summary_status != WorkspaceSummaryStatus.COMPLETED and label is not None:
                        raise ValueError(f"{sample.label} 的汇总未成功，标注应为 null")
                    runs = await workspace_runs(db, thread.id, owner_id, 1)
                    if any(run.state != RunState.COMPLETED for run in runs):
                        raise ValueError(f"{sample.label} 的成员交付未全部完成")
                    followup = dispatch.followup or {}
                    extra_ids = {followup.get("review_run_id"), followup.get("evidence_run_id")}
                    primary = sorted((run.agent_id, run.model_id, run.agent_config_version) for run in runs if run.id not in extra_ids)
                    if len(primary) != 2:
                        raise ValueError(f"{sample.label} 缺少可比的两位首批成员")
                    routing = dispatch.routing or {}
                    controls = (
                        dispatch.mode,
                        dispatch.message,
                        thread.model_id,
                        primary,
                        routing.get("assignments"),
                        routing.get("delivery_contract"),
                    )
                    if routing.get("source_run_ids"):
                        raise ValueError(f"{sample.label} 含历史交付，需使用独立的首轮对照")
                    arms.append((controls, runs, followup.get("state") == WorkspaceFollowup.DISPATCHED, summary_status))
                if arms[0][0] != arms[1][0]:
                    raise ValueError(f"{sample.label} 的原问题、分工、模型或配置版本不一致")
                results.append(
                    {
                        "label": sample.label,
                        "changed": sample.off != sample.on if sample.off is not None and sample.on is not None else None,
                        "correct_off": sample.off == sample.expected if sample.off is not None else None,
                        "correct_on": sample.on == sample.expected if sample.on is not None else None,
                        "followup_dispatched": arms[1][2],
                        "summary_status": [arm[3] for arm in arms],
                        "member_model_calls": [sum(run.model_call_count for run in arm[1]) for arm in arms],
                        "member_reported_tokens": [sum(run.reported_total_tokens or 0 for run in arm[1]) for arm in arms],
                    }
                )
    finally:
        await engine.dispose()
    total = len(results)
    return dict(
        pairs=total,
        comparable_pairs=sum(item["changed"] is not None for item in results),
        judged_off=sum(item["correct_off"] is not None for item in results),
        judged_on=sum(item["correct_on"] is not None for item in results),
        changed_rate=_rate([item["changed"] for item in results]),
        correct_rate_off=_rate([item["correct_off"] for item in results]),
        correct_rate_on=_rate([item["correct_on"] for item in results]),
        followup_rate=sum(item["followup_dispatched"] for item in results) / total,
        samples=results,
    )


def main() -> None:
    """读取运营方保存的标注，输出不含问题和模型原文的 JSON 报告。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-id", type=int, required=True, help="两组会话归属的账号")
    parser.add_argument("--pairs", type=Path, required=True, help="包含首轮会话 ID 和人工判读代码的 JSON 文件")
    args = parser.parse_args()
    try:
        samples = TypeAdapter(list[FollowupPair]).validate_json(args.pairs.read_bytes())
        report = asyncio.run(evaluate(args.owner_id, samples))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
