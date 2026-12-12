# @Time    : 2026-12-12 18:26:00
# @Author  : yangyuexiong
# @File    : observability_service.py

"""平台内置零依赖运行分析与质量评测聚合服务（成本/Token/延迟/工具健康/差评复盘）。"""

from collections import defaultdict
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import MessageRole, RunKind, RunState, ToolInvocationState
from app.core.telemetry import get_telemetry_status
from app.models.base import shanghai_now
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage


def _percentile(values: list[int], pct: float) -> int:
    """计算整数列表的百分位数（如 P95）。"""
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * pct))))
    return ordered[idx]


def _run_duration_ms(run: AgentRun) -> int:
    """优先取 usage_json.duration_ms，否则用 started_at/finished_at 差值计算。"""
    usage = run.usage_json if isinstance(run.usage_json, dict) else {}
    raw = usage.get("duration_ms")
    if isinstance(raw, (int, float)) and raw >= 0:
        return int(raw)
    if run.started_at and run.finished_at:
        delta = (run.finished_at - run.started_at).total_seconds()
        return max(0, int(delta * 1000))
    return 0


async def get_runs_analytics(
    db: AsyncSession,
    user_id: int,
    *,
    days: int = 7,
) -> dict[str, Any]:
    """聚合当前用户最近 N 天的运行统计、Token 用量、延迟分布、工具健康度与差评复盘列表。"""
    safe_days = max(1, min(int(days or 7), 90))
    now_dt = shanghai_now(naive=True)
    since = now_dt - timedelta(days=safe_days)

    sess_uids = [
        str(r[0])
        for r in (
            await db.execute(
                select(AgentSession.session_uid).where(
                    AgentSession.user_id == user_id,
                    AgentSession.is_deleted == 0,
                )
            )
        ).all()
    ]

    if not sess_uids:
        return {
            "days": safe_days,
            "overview": {
                "total_runs": 0,
                "completed_runs": 0,
                "failed_runs": 0,
                "success_rate": 100.0,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "avg_duration_ms": 0,
                "p95_duration_ms": 0,
                "avg_ttft_ms": 0,
                "tool_calls_total": 0,
                "tool_success_rate": 100.0,
                "likes": 0,
                "dislikes": 0,
                "positive_rate": 100.0,
            },
            "daily_trend": [],
            "by_agent": [],
            "by_model": [],
            "by_tool": [],
            "recent_dislikes": [],
            "telemetry": get_telemetry_status(),
        }

    # 1. 查询时间窗内的顶层根 Run
    root_runs = (
        await db.execute(
            select(AgentRun)
            .where(
                AgentRun.session_uid.in_(sess_uids),
                AgentRun.run_kind == RunKind.ROOT,
                AgentRun.is_deleted == 0,
                AgentRun.create_time >= since,
            )
            .order_by(AgentRun.create_time.asc())
        )
    ).scalars().all()

    total_runs = len(root_runs)
    completed_runs = 0
    failed_runs = 0
    total_input_tokens = 0
    total_output_tokens = 0
    total_tokens = 0
    durations: list[int] = []
    ttfts: list[int] = []

    daily_map: dict[str, dict[str, int]] = defaultdict(lambda: {"runs": 0, "failed": 0, "total_tokens": 0})
    agent_map: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"agent_name": "", "runs": 0, "completed": 0, "failed": 0, "total_tokens": 0, "duration_sum": 0, "duration_cnt": 0}
    )
    model_map: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "model_code": "",
            "display_name": "",
            "runs": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "duration_sum": 0,
            "duration_cnt": 0,
            "ttft_sum": 0,
            "ttft_cnt": 0,
        }
    )

    for run in root_runs:
        usage = run.usage_json if isinstance(run.usage_json, dict) else {}
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
        dur = _run_duration_ms(run)
        ttft = int(usage.get("ttft_ms") or 0)

        is_ok = run.state == RunState.COMPLETED
        is_fail = run.state == RunState.FAILED
        if is_ok:
            completed_runs += 1
        elif is_fail:
            failed_runs += 1

        total_input_tokens += in_tok
        total_output_tokens += out_tok
        total_tokens += tot_tok
        if dur > 0:
            durations.append(dur)
        if ttft > 0:
            ttfts.append(ttft)

        day_key = run.create_time.strftime("%Y-%m-%d") if run.create_time else now_dt.strftime("%Y-%m-%d")
        daily_map[day_key]["runs"] += 1
        if is_fail:
            daily_map[day_key]["failed"] += 1
        daily_map[day_key]["total_tokens"] += tot_tok

        ag_name = str(run.agent_name or run.agent_uid or "未知 Agent")
        ag_stat = agent_map[ag_name]
        ag_stat["agent_name"] = ag_name
        ag_stat["runs"] += 1
        if is_ok:
            ag_stat["completed"] += 1
        elif is_fail:
            ag_stat["failed"] += 1
        ag_stat["total_tokens"] += tot_tok
        if dur > 0:
            ag_stat["duration_sum"] += dur
            ag_stat["duration_cnt"] += 1

        snap_model = (run.agent_config_snapshot_json or {}).get("model") if isinstance(run.agent_config_snapshot_json, dict) else {}
        m_code = str(usage.get("model_code") or (snap_model or {}).get("model_code") or "unknown")
        m_name = str(usage.get("model_display_name") or (snap_model or {}).get("display_name") or m_code)
        m_stat = model_map[m_code]
        m_stat["model_code"] = m_code
        m_stat["display_name"] = m_name
        m_stat["runs"] += 1
        m_stat["input_tokens"] += in_tok
        m_stat["output_tokens"] += out_tok
        m_stat["total_tokens"] += tot_tok
        if dur > 0:
            m_stat["duration_sum"] += dur
            m_stat["duration_cnt"] += 1
        if ttft > 0:
            m_stat["ttft_sum"] += ttft
            m_stat["ttft_cnt"] += 1

    # 2. 聚合工具调用健康度
    inv_rows = (
        await db.execute(
            select(RunToolInvocation).where(
                RunToolInvocation.session_uid.in_(sess_uids),
                RunToolInvocation.is_deleted == 0,
                RunToolInvocation.create_time >= since,
            )
        )
    ).scalars().all()

    tool_calls_total = len(inv_rows)
    tool_calls_ok = 0
    tool_map: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"tool_name": "", "tool_source": "", "calls": 0, "ok": 0, "duration_sum": 0, "duration_cnt": 0}
    )
    for inv in inv_rows:
        is_t_ok = inv.state == ToolInvocationState.COMPLETED
        if is_t_ok:
            tool_calls_ok += 1
        key = (str(inv.tool_name or ""), str(inv.tool_source or ""))
        st = tool_map[key]
        st["tool_name"] = key[0]
        st["tool_source"] = key[1]
        st["calls"] += 1
        if is_t_ok:
            st["ok"] += 1
        if inv.duration_ms is not None and inv.duration_ms >= 0:
            st["duration_sum"] += int(inv.duration_ms)
            st["duration_cnt"] += 1

    # 3. 聚合助手消息点赞 / 点踩反馈
    fb_msgs = (
        await db.execute(
            select(SessionMessage)
            .where(
                SessionMessage.session_uid.in_(sess_uids),
                SessionMessage.role == MessageRole.ASSISTANT,
                SessionMessage.is_deleted == 0,
                SessionMessage.feedback_json.is_not(None),
                SessionMessage.create_time >= since,
            )
            .order_by(SessionMessage.create_time.desc())
        )
    ).scalars().all()

    likes = 0
    dislikes = 0
    recent_dislikes: list[dict[str, Any]] = []
    for msg in fb_msgs:
        fb = msg.feedback_json if isinstance(msg.feedback_json, dict) else {}
        rating = str(fb.get("rating") or "")
        if rating == "like":
            likes += 1
        elif rating == "dislike":
            dislikes += 1
            if len(recent_dislikes) < 20:
                raw_content = (msg.content_text or "").strip()
                recent_dislikes.append(
                    {
                        "message_uid": msg.message_uid,
                        "session_uid": msg.session_uid,
                        "run_uid": msg.root_run_uid or msg.run_uid,
                        "tags": list(fb.get("tags") or []),
                        "reason": fb.get("reason"),
                        "content_preview": raw_content[:140] + ("..." if len(raw_content) > 140 else ""),
                        "create_time": fb.get("updated_at")
                        or (msg.create_time.strftime("%Y-%m-%d %H:%M:%S") if msg.create_time else None),
                    }
                )

    terminal_runs = completed_runs + failed_runs
    success_rate = round((completed_runs / terminal_runs) * 100, 1) if terminal_runs > 0 else 100.0
    tool_success_rate = round((tool_calls_ok / tool_calls_total) * 100, 1) if tool_calls_total > 0 else 100.0
    fb_total = likes + dislikes
    positive_rate = round((likes / fb_total) * 100, 1) if fb_total > 0 else 100.0

    daily_trend = [
        {"date": d, "runs": v["runs"], "failed": v["failed"], "total_tokens": v["total_tokens"]}
        for d, v in sorted(daily_map.items())
    ]
    by_agent = sorted(
        [
            {
                "agent_name": v["agent_name"],
                "runs": v["runs"],
                "success_rate": round((v["completed"] / (v["completed"] + v["failed"])) * 100, 1)
                if (v["completed"] + v["failed"]) > 0
                else 100.0,
                "total_tokens": v["total_tokens"],
                "avg_duration_ms": int(round(v["duration_sum"] / v["duration_cnt"])) if v["duration_cnt"] > 0 else 0,
            }
            for v in agent_map.values()
        ],
        key=lambda x: (-x["runs"], -x["total_tokens"]),
    )
    by_model = sorted(
        [
            {
                "model_code": v["model_code"],
                "display_name": v["display_name"],
                "runs": v["runs"],
                "input_tokens": v["input_tokens"],
                "output_tokens": v["output_tokens"],
                "total_tokens": v["total_tokens"],
                "avg_ttft_ms": int(round(v["ttft_sum"] / v["ttft_cnt"])) if v["ttft_cnt"] > 0 else 0,
                "avg_duration_ms": int(round(v["duration_sum"] / v["duration_cnt"])) if v["duration_cnt"] > 0 else 0,
            }
            for v in model_map.values()
        ],
        key=lambda x: (-x["total_tokens"], -x["runs"]),
    )
    by_tool = sorted(
        [
            {
                "tool_name": v["tool_name"],
                "tool_source": v["tool_source"],
                "calls": v["calls"],
                "success_rate": round((v["ok"] / v["calls"]) * 100, 1) if v["calls"] > 0 else 100.0,
                "avg_duration_ms": int(round(v["duration_sum"] / v["duration_cnt"])) if v["duration_cnt"] > 0 else 0,
            }
            for v in tool_map.values()
        ],
        key=lambda x: -x["calls"],
    )[:15]

    return {
        "days": safe_days,
        "overview": {
            "total_runs": total_runs,
            "completed_runs": completed_runs,
            "failed_runs": failed_runs,
            "success_rate": success_rate,
            "input_tokens": total_input_tokens,
            "output_tokens": total_output_tokens,
            "total_tokens": total_tokens,
            "avg_duration_ms": int(round(sum(durations) / len(durations))) if durations else 0,
            "p95_duration_ms": _percentile(durations, 0.95),
            "avg_ttft_ms": int(round(sum(ttfts) / len(ttfts))) if ttfts else 0,
            "tool_calls_total": tool_calls_total,
            "tool_success_rate": tool_success_rate,
            "likes": likes,
            "dislikes": dislikes,
            "positive_rate": positive_rate,
        },
        "daily_trend": daily_trend,
        "by_agent": by_agent,
        "by_model": by_model,
        "by_tool": by_tool,
        "recent_dislikes": recent_dislikes,
        "telemetry": get_telemetry_status(),
    }
