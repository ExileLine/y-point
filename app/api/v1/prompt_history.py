# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 17:56:10
# @Author  : yangyuexiong
# @File    : prompt_history.py

"""按 Agent 所有权提供已保存指令的查看、差异及评测。"""

from difflib import unified_diff
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.models.identity.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.agents.prompt_history import PromptDataset, PromptEvaluation
from app.models.models.provider_connection import ProviderConnection
from app.services.models.model_adapter import build_chat_model
from app.services.agents.agent_access import require_owned_agent
from app.services.sessions.session_models import require_available_text_model
from app.services.agents.prompt_history import compare_samples, read_version, summarize_evaluation

router = APIRouter(prefix="/agents/{agent_id}/prompts", tags=["系统指令版本"])


class EvaluationSampleIn(BaseModel):
    """一次对比使用的输入及可选的逐字检查条件。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=4000, description="评测问题", examples=["请输出审批代码"])
    expected_contains: str | None = Field(default=None, min_length=1, max_length=500, description="期望包含的文本", examples=["APPROVED"])
    expected_exact: str | None = Field(default=None, min_length=1, max_length=500, description="去除首尾空白后的完整回答", examples=["APPROVED"])
    expected_json_keys: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(
        default=None, min_length=1, max_length=20, description="JSON 对象应包含的键", examples=[["status"]]
    )


class ComparisonIn(BaseModel):
    """从同一个 Agent 选择两个有序的已保存版本。"""

    model_config = ConfigDict(extra="forbid")
    base: int = Field(ge=1, description="基准版本", examples=[1])
    candidate: int = Field(ge=1, description="待比较版本", examples=[2])
    samples: list[EvaluationSampleIn] | None = Field(
        default=None, min_length=1, max_length=2, description="两版共用的临时评测输入", examples=[[dict(question="请输出审批代码")]]
    )
    dataset_id: str | None = Field(default=None, min_length=36, max_length=36, description="已保存的数据集 ID", examples=["a" * 36])

    @model_validator(mode="after")
    def validate_source(self):
        """限制每次评测只使用一种样本来源。"""
        if (self.samples is None) == (self.dataset_id is None):
            raise ValueError("请指定临时样本或一个已保存的数据集")
        return self


class DatasetIn(BaseModel):
    """定义可跨多次对比使用的固定样本。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120, description="数据集名称", examples=["审批格式回归"])
    samples: list[EvaluationSampleIn] = Field(
        min_length=1, max_length=10, description="数据集中的固定样本", examples=[[dict(question="请输出审批代码", expected_exact="APPROVED")]]
    )


def _private(data, status=200):
    """私有正文和报告禁止缓存。"""
    response = api_response(data=data, code=status, http_code=status, is_pop=False, datetime_format=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("/versions/{version}", summary="查看指定版本正文与差异")
async def version_detail(
    agent_id: int, version: int, base: int | None = Query(None, ge=1), actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)
):
    """从固定版本读取原文并按行比较两个已保存版本。"""
    agent = await require_owned_agent(db, agent_id, actor.id)
    record = await read_version(db, agent_id, version)
    diff = ""
    if base is not None:
        previous = await read_version(db, agent_id, base)
        diff = "\n".join(unified_diff(previous.content.split("\n"), record.content.split("\n"), fromfile=f"v{base}", tofile=f"v{version}", lineterm=""))
    return _private(
        dict(
            version=version,
            latest=agent.prompt_version,
            editor_id=record.editor_id,
            saved_at=record.saved_at.isoformat(),
            digest=record.digest,
            content=record.content,
            diff=diff,
        )
    )


@router.get("/runs/{run_id}", summary="查看本人运行的系统指令快照")
async def run_prompt(agent_id: int, run_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """只向同时拥有 Agent 和 Run 的用户提供历史指令。"""
    await require_owned_agent(db, agent_id, actor.id)
    run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id, AgentRun.agent_id == agent_id, AgentRun.owner_id == actor.id, AgentRun.is_deleted == 0))
    if run is None:
        raise CustomException(status_code=404, custom_code=10002, detail="运行不存在")
    return _private(dict(version=run.prompt_version, content=run.agent_system_prompt))


def _dataset_data(row: PromptDataset) -> dict:
    """输出不可变数据集和样本。"""
    return dict(id=row.id, name=row.name, saved_at=row.saved_at.isoformat(), samples=row.samples)


@router.post("/datasets", summary="保存智能体私有评测数据集")
async def create_dataset(agent_id: int, body: DatasetIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """保存可复用的样本和评估条件。"""
    await require_owned_agent(db, agent_id, actor.id)
    row = PromptDataset(id=str(uuid4()), agent_id=agent_id, name=body.name, samples=[item.model_dump() for item in body.samples])
    db.add(row)
    await db.commit()
    return _private(_dataset_data(row), 201)


@router.get("/datasets", summary="分页查询智能体私有评测数据集")
async def list_datasets(
    agent_id: int, page: int = Query(1, ge=1, description="页码"), actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)
):
    """读取当前所有者的可复用样本集。"""
    await require_owned_agent(db, agent_id, actor.id)
    query = select(PromptDataset).where(PromptDataset.agent_id == agent_id).order_by(PromptDataset.saved_at.desc(), PromptDataset.id.desc())
    rows = list(await db.scalars(query.offset((page - 1) * 10).limit(11)))
    return _private(dict(items=[_dataset_data(row) for row in rows[:10]], has_more=len(rows) > 10))


@router.get("/evaluations", summary="分页查看指令评测报告")
async def evaluations(agent_id: int, page: int = Query(1, ge=1), actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """按完成顺序读取本 Agent 保存的对比报告。"""
    await require_owned_agent(db, agent_id, actor.id)
    rows = list(
        await db.scalars(
            select(PromptEvaluation)
            .where(PromptEvaluation.agent_id == agent_id)
            .order_by(PromptEvaluation.saved_at.desc(), PromptEvaluation.id.desc())
            .offset((page - 1) * 5)
            .limit(6)
        )
    )
    return _private(dict(items=[_report_data(row) for row in rows[:5]], has_more=len(rows) > 5))


def _report_data(row: PromptEvaluation) -> dict:
    """生成带复核版本的报告响应。"""
    data = dict(id=row.id, saved_at=row.saved_at.isoformat(), revision=row.revision, **row.report)
    data["metrics"] = summarize_evaluation(data["samples"], (data["base"], data["candidate"]))
    return data


class ReviewIn(BaseModel):
    """人工逐项复核的数据。"""

    model_config = ConfigDict(extra="forbid")
    sample: int = Field(ge=0, description="样本序号", examples=[0])
    version: int = Field(ge=1, description="待复核的系统指令版本", examples=[2])
    passed: bool = Field(strict=True, description="人工判定是否通过", examples=[True])
    expected_revision: int = Field(ge=1, description="开始复核时的报告版本", examples=[1])


@router.put("/evaluations/{report_id}/review", summary="记录指令评测人工判定")
async def review(agent_id: int, report_id: str, body: ReviewIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """以报告版本防止并行复核覆盖。"""
    await require_owned_agent(db, agent_id, actor.id)
    row = await db.scalar(select(PromptEvaluation).where(PromptEvaluation.id == report_id, PromptEvaluation.agent_id == agent_id))
    if row is None:
        raise CustomException(status_code=404, custom_code=10002, detail="评测不存在")
    samples = row.report["samples"]
    if body.sample >= len(samples):
        raise CustomException(status_code=422, custom_code=10005, detail="样本不存在")
    answer = next((item for item in samples[body.sample]["answers"] if item["version"] == body.version), None)
    if answer is None or answer["error"]:
        raise CustomException(status_code=422, custom_code=10005, detail="未取得可复核的回答")
    answer["manual_pass"] = body.passed
    changed = await db.execute(
        update(PromptEvaluation)
        .where(PromptEvaluation.id == report_id, PromptEvaluation.agent_id == agent_id, PromptEvaluation.revision == body.expected_revision)
        .values(report=row.report, revision=PromptEvaluation.revision + 1)
        .execution_options(synchronize_session=False),
    )
    if changed.rowcount != 1:
        raise CustomException(status_code=409, custom_code=10005, detail="报告已更新，请刷新后复核")
    await db.commit()
    await db.refresh(row)
    return _private(_report_data(row))


@router.post("/evaluations", summary="在自定义样本上比较系统指令")
async def evaluate(agent_id: int, body: ComparisonIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """固定模型参数和测试上下文，保存两版逐条结果。"""
    owner_id = actor.id
    agent = await require_owned_agent(db, agent_id, owner_id)
    if body.base == body.candidate:
        raise CustomException(status_code=422, custom_code=10005, detail="请选择两个不同的版本")
    versions = []
    for number in (body.base, body.candidate):
        row = await read_version(db, agent_id, number)
        versions.append((number, row.content))
    samples = body.samples
    dataset = None
    if body.dataset_id is not None:
        dataset = await db.scalar(select(PromptDataset).where(PromptDataset.id == body.dataset_id, PromptDataset.agent_id == agent_id))
        if dataset is None:
            raise CustomException(status_code=404, custom_code=10002, detail="评测数据集不存在")
        samples = [EvaluationSampleIn.model_validate(item) for item in dataset.samples]
    cap = min(agent.max_output_tokens or 512, 512)
    model = await require_available_text_model(db, agent.default_model_id, cap, agent.thinking_mode)
    provider = await db.get(ProviderConnection, model.provider_id)
    adapter = build_chat_model(model, provider, temperature=agent.temperature, max_output_tokens=cap, thinking_mode=agent.thinking_mode)
    timeout = min(agent.model_timeout_seconds or 30, provider.timeout_seconds, 30)
    report = dict(
        base=body.base,
        candidate=body.candidate,
        suite="custom-input-v1",
        model_id=model.id,
        model_name=model.external_id,
        provider_id=provider.id,
        temperature=str(agent.temperature),
        thinking_mode=agent.thinking_mode,
        max_output_tokens=cap,
        timeout_seconds=timeout,
    )
    if dataset is not None:
        report.update(suite="saved-dataset-v1", dataset_id=dataset.id, dataset_name=dataset.name)
    await db.commit()
    report["samples"] = await compare_samples(adapter, versions, timeout, samples)
    await require_owned_agent(db, agent_id, owner_id)
    entry = PromptEvaluation(id=str(uuid4()), agent_id=agent_id, report=report)
    db.add(entry)
    await db.commit()
    return _private(_report_data(entry), 201)
