# @Time    : 2026-12-12 16:46:00
# @Author  : yangyuexiong
# @File    : sandbox_governance.py

"""脚本沙箱治理引擎：并发槽位与背压、镜像白名单、时间窗配额限流、OpenSandbox 探活与持久化审计。"""

import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import timedelta
from fnmatch import fnmatchcase
import time
from typing import Any, AsyncIterator

import httpx
from loguru import logger
import shortuuid
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.db.session import AsyncSessionLocal
from app.models.base import shanghai_now
from app.models.tools.sandbox_audit import SandboxAudit

_MEM_MINUTE_BUCKETS: dict[str, deque[float]] = defaultdict(deque)
_MEM_DAILY_COUNTS: dict[tuple[str, str], int] = defaultdict(int)


class SandboxConcurrencyError(Exception):
    """沙箱并发槽位已满且排队超时。"""


class SandboxSlotManager:
    """沙箱并发槽位治理器（支持按最新配置动态调整上限，并统计实时活跃并发数）。"""

    def __init__(self) -> None:
        self._active_count: int = 0
        self._cond: asyncio.Condition | None = None
        self._cond_loop: asyncio.AbstractEventLoop | None = None

    def _get_condition(self) -> asyncio.Condition:
        loop = asyncio.get_running_loop()
        if self._cond is None or self._cond_loop is not loop:
            self._cond = asyncio.Condition()
            self._cond_loop = loop
        return self._cond

    @property
    def active_count(self) -> int:
        return self._active_count

    @property
    def max_concurrency(self) -> int:
        return max(1, int(get_config().SANDBOX_MAX_CONCURRENCY or 4))

    def reset(self) -> None:
        self._active_count = 0
        self._cond = None
        self._cond_loop = None

    @asynccontextmanager
    async def acquire(self, timeout_seconds: float | None = None) -> AsyncIterator[None]:
        """获取一个沙箱并发槽位；若排队超限则抛出 SandboxConcurrencyError。"""
        conf = get_config()
        limit = max(1, int(conf.SANDBOX_MAX_CONCURRENCY or 4))
        wait_timeout = float(timeout_seconds if timeout_seconds is not None else (conf.SANDBOX_ACQUIRE_TIMEOUT_SECONDS or 15))
        wait_timeout = max(0.1, wait_timeout)

        cond = self._get_condition()
        deadline = time.monotonic() + wait_timeout
        async with cond:
            while self._active_count >= limit:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SandboxConcurrencyError(
                        f"沙箱并发已达上限（{self._active_count}/{limit}），等待 {wait_timeout:.1f}s 超时，请稍后重试"
                    )
                try:
                    await asyncio.wait_for(cond.wait(), timeout=remaining)
                except asyncio.TimeoutError as exc:
                    raise SandboxConcurrencyError(
                        f"沙箱并发已达上限（{self._active_count}/{limit}），等待 {wait_timeout:.1f}s 超时，请稍后重试"
                    ) from exc
            self._active_count += 1

        async def _release() -> None:
            async with cond:
                self._active_count = max(0, self._active_count - 1)
                cond.notify(1)

        try:
            yield
        finally:
            release_task = asyncio.ensure_future(_release())
            try:
                await asyncio.shield(release_task)
            except asyncio.CancelledError:
                await release_task
                raise


sandbox_slot_manager = SandboxSlotManager()

SANDBOX_IMAGE_PRESETS: list[dict[str, Any]] = [
    {
        "image": "python:3.12-slim",
        "name": "Python 3.12 标准极简镜像",
        "description": "官方轻量镜像，仅含 Python 标准库，适合零依赖脚本与最快冷启动。",
        "packages": ["stdlib"],
        "dockerfile_path": None,
        "build_command": None,
        "recommended": False,
    },
    {
        "image": "yp-sandbox-py:3.12",
        "name": "Y-Point 业务分析预制镜像（方案 1）",
        "description": "基于 python:3.12-slim 预装数据分析、Office 文档、HTTP 与绘图常用库，免去容器内现装包耗时与外网依赖。",
        "packages": [
            "pandas",
            "numpy",
            "openpyxl",
            "tabulate",
            "python-docx",
            "pypdf",
            "markdown",
            "httpx",
            "beautifulsoup4",
            "lxml",
            "pydantic",
            "matplotlib",
            "pillow",
            "python-dateutil",
            "pytz",
            "pyyaml",
            "docxtpl",
            "jsonschema",
        ],
        "dockerfile_path": "docker/sandbox-python/Dockerfile",
        "build_command": "bash scripts/build_sandbox_image.sh --mirror",
        "recommended": True,
    },
]


def reset_governance_state_for_tests() -> None:
    """仅供自动化测试重置内存配额窗口与并发槽位计数。"""
    _MEM_MINUTE_BUCKETS.clear()
    _MEM_DAILY_COUNTS.clear()
    sandbox_slot_manager.reset()


def get_allowed_sandbox_images() -> list[str]:
    """返回生效的 OpenSandbox 容器镜像白名单列表。"""
    conf = get_config()
    raw = list(conf.SANDBOX_ALLOWED_IMAGES or [])
    default_img = (conf.OPENSANDBOX_DEFAULT_IMAGE or "python:3.12-slim").strip()
    cleaned = [str(x).strip() for x in raw if str(x).strip()]
    if default_img and default_img not in cleaned and not any(fnmatchcase(default_img, pat) for pat in cleaned):
        cleaned.insert(0, default_img)
    return cleaned


def is_sandbox_image_allowed(image: str, allowed_patterns: list[str] | None = None) -> bool:
    """按精确匹配或通配符（fnmatch）校验容器镜像是否在白名单内。"""
    candidate = (image or "").strip()
    if not candidate:
        return False
    patterns = allowed_patterns if allowed_patterns is not None else get_allowed_sandbox_images()
    if not patterns:
        return False
    return any(fnmatchcase(candidate, pat) for pat in patterns)


def validate_sandbox_image(image: str | None) -> str:
    """校验并返回规范化的 OpenSandbox 镜像名；不在白名单时抛出 400 CustomException。"""
    conf = get_config()
    target = (image or "").strip() or (conf.OPENSANDBOX_DEFAULT_IMAGE or "python:3.12-slim").strip()
    allowed = get_allowed_sandbox_images()
    if not is_sandbox_image_allowed(target, allowed):
        allowed_preview = ", ".join(allowed[:8])
        raise CustomException(
            status_code=400,
            detail=f"容器镜像「{target}」不在沙箱白名单内（允许：{allowed_preview}）",
            custom_code=10005,
        )
    return target


def validate_script_payload(script_content: str, timeout_seconds: int) -> tuple[bool, str | None, int]:
    """校验脚本内容非空与字节体积，并将超时时间收敛到全局硬上限内。"""
    conf = get_config()
    max_bytes = max(4_096, int(conf.SANDBOX_MAX_SCRIPT_BYTES or 128_000))
    max_timeout = max(5, int(conf.SANDBOX_MAX_TIMEOUT_SECONDS or 120))
    if not script_content or not script_content.strip():
        return False, "脚本内容不能为空", 30
    size = len(script_content.encode("utf-8", errors="replace"))
    if size > max_bytes:
        return False, f"脚本文本超过体积上限（{size} > {max_bytes} bytes）", 30
    eff_timeout = max(1, min(int(timeout_seconds or 30), max_timeout))
    return True, None, eff_timeout


async def _check_quota_redis(owner_key: str, per_min: int, per_day: int) -> tuple[bool, str | None] | None:
    """优先使用 Redis 原子计数完成跨 Worker 分钟/日配额校验；不可用时返回 None 降级内存。"""
    conf = get_config()
    if not conf.REDIS_ENABLED:
        return None
    try:
        from app.db.redis_client import get_redis_pool

        pool = await get_redis_pool()
        now_dt = shanghai_now(naive=True)
        if per_min > 0:
            min_key = f"yp:sbx:rl:m:{owner_key}:{now_dt.strftime('%Y%m%d%H%M')}"
            min_cnt = int(await pool.incr(min_key))
            if min_cnt == 1:
                await pool.expire(min_key, 90)
            if min_cnt > per_min:
                return False, f"脚本执行频率超限（每分钟最多 {per_min} 次），请稍后再试"
        if per_day > 0:
            day_key = f"yp:sbx:rl:d:{owner_key}:{now_dt.strftime('%Y%m%d')}"
            day_cnt = int(await pool.incr(day_key))
            if day_cnt == 1:
                await pool.expire(day_key, 90_000)
            if day_cnt > per_day:
                return False, f"今日脚本执行配额已用尽（每日上限 {per_day} 次）"
        return True, None
    except Exception:
        return None


async def check_and_consume_quota(owner_id: int | None) -> tuple[bool, str | None]:
    """校验并扣减单用户沙箱执行分钟/日配额（优先 Redis，单机自动降级内存窗口）。"""
    if owner_id is None:
        return True, None
    conf = get_config()
    per_min = int(conf.SANDBOX_RATE_LIMIT_PER_MINUTE or 0)
    per_day = int(conf.SANDBOX_DAILY_QUOTA_PER_USER or 0)
    if per_min <= 0 and per_day <= 0:
        return True, None

    owner_key = str(owner_id)
    redis_res = await _check_quota_redis(owner_key, per_min, per_day)
    if redis_res is not None:
        return redis_res

    now_ts = time.monotonic()
    if per_min > 0:
        bucket = _MEM_MINUTE_BUCKETS[owner_key]
        while bucket and (now_ts - bucket[0]) >= 60.0:
            bucket.popleft()
        if len(bucket) >= per_min:
            return False, f"脚本执行频率超限（每分钟最多 {per_min} 次），请稍后再试"
        bucket.append(now_ts)

    if per_day > 0:
        day_str = shanghai_now(naive=True).strftime("%Y-%m-%d")
        dkey = (owner_key, day_str)
        if _MEM_DAILY_COUNTS[dkey] >= per_day:
            return False, f"今日脚本执行配额已用尽（每日上限 {per_day} 次）"
        _MEM_DAILY_COUNTS[dkey] += 1

    return True, None


async def record_sandbox_audit(
    *,
    owner_id: int | None,
    source_type: str,
    target_name: str,
    script_path: str | None,
    sandbox_mode: str,
    sandbox_image: str | None,
    state: str,
    exit_code: int | None,
    duration_ms: int,
    reject_reason: str | None = None,
    error_message: str | None = None,
) -> None:
    """持久化记录脚本沙箱执行或治理拦截审计日志（失败不影响主流程）。"""
    try:
        async with AsyncSessionLocal() as db:
            row = SandboxAudit(
                audit_uid=f"sba_{shortuuid.uuid()[:16]}",
                owner_id=owner_id,
                source_type=(source_type or "custom_tool")[:32],
                target_name=(target_name or "")[:160],
                script_path=(script_path[:255] if script_path else None),
                sandbox_mode=(sandbox_mode or "subprocess")[:32],
                sandbox_image=(sandbox_image[:255] if sandbox_image else None),
                state=(state or "ok")[:32],
                exit_code=exit_code,
                duration_ms=max(0, int(duration_ms or 0)),
                reject_reason=(reject_reason[:255] if reject_reason else None),
                error_message=(error_message[:1000] if error_message else None),
            )
            db.add(row)
            await db.commit()
    except Exception as exc:
        logger.warning(f"写入沙箱审计记录失败已忽略: {type(exc).__name__}: {exc}")


async def probe_opensandbox_health() -> dict[str, Any]:
    """探测 OpenSandbox 控制面 /health 接口连通性与响应延迟。"""
    conf = get_config()
    domain = (conf.OPENSANDBOX_DOMAIN or "").strip()
    if not domain:
        return {"configured": False, "reachable": False, "status_code": None, "latency_ms": None, "error": "未配置 OPENSANDBOX_DOMAIN"}

    base = domain if domain.startswith(("http://", "https://")) else f"http://{domain}"
    url = f"{base.rstrip('/')}/health"
    headers: dict[str, str] = {}
    if conf.OPENSANDBOX_API_KEY:
        headers["Authorization"] = f"Bearer {conf.OPENSANDBOX_API_KEY}"

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(url, headers=headers)
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "configured": True,
            "reachable": resp.status_code < 500,
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "error": None if resp.status_code < 500 else f"HTTP {resp.status_code}",
        }
    except Exception as exc:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "configured": True,
            "reachable": False,
            "status_code": None,
            "latency_ms": latency_ms,
            "error": f"{type(exc).__name__}: {str(exc)[:140]}",
        }


def serialize_sandbox_audit(row: SandboxAudit) -> dict[str, Any]:
    """序列化单条沙箱审计记录。"""
    return {
        "audit_uid": row.audit_uid,
        "owner_id": row.owner_id,
        "source_type": row.source_type,
        "target_name": row.target_name,
        "script_path": row.script_path,
        "sandbox_mode": row.sandbox_mode,
        "sandbox_image": row.sandbox_image,
        "state": row.state,
        "exit_code": row.exit_code,
        "duration_ms": row.duration_ms,
        "reject_reason": row.reject_reason,
        "error_message": row.error_message,
        "create_time": row.create_time.strftime("%Y-%m-%d %H:%M:%S") if row.create_time else None,
    }


async def get_sandbox_governance_status(db: AsyncSession, *, owner_id: int | None = None) -> dict[str, Any]:
    """返回沙箱治理全局状态、实时并发、白名单、OpenSandbox 健康态与近 24 小时统计。"""
    conf = get_config()
    since = shanghai_now(naive=True) - timedelta(hours=24)

    audit_stmt = (
        select(
            SandboxAudit.state,
            func.count(SandboxAudit.id),
            func.avg(SandboxAudit.duration_ms),
        )
        .where(SandboxAudit.is_deleted == 0, SandboxAudit.create_time >= since)
    )
    if owner_id is not None:
        audit_stmt = audit_stmt.where(SandboxAudit.owner_id == owner_id)
    rows = (await db.execute(audit_stmt.group_by(SandboxAudit.state))).all()

    counts: dict[str, int] = {"ok": 0, "failed": 0, "timed_out": 0, "rejected": 0}
    weighted_duration = 0.0
    executed_total = 0
    for st, cnt, avg_ms in rows:
        c = int(cnt or 0)
        key = str(st or "")
        if key in counts:
            counts[key] += c
        if key != "rejected":
            executed_total += c
            weighted_duration += float(avg_ms or 0.0) * c

    total_24h = sum(counts.values())
    success_rate = round((counts["ok"] / executed_total) * 100, 1) if executed_total > 0 else 100.0
    avg_duration_ms = int(round(weighted_duration / executed_total)) if executed_total > 0 else 0

    health = await probe_opensandbox_health()
    return {
        "sandbox_mode": (conf.SCRIPT_SANDBOX_MODE or "subprocess").strip().lower(),
        "default_image": (conf.OPENSANDBOX_DEFAULT_IMAGE or "python:3.12-slim").strip(),
        "allowed_images": get_allowed_sandbox_images(),
        "image_presets": SANDBOX_IMAGE_PRESETS,
        "active_concurrency": sandbox_slot_manager.active_count,
        "max_concurrency": sandbox_slot_manager.max_concurrency,
        "acquire_timeout_seconds": int(conf.SANDBOX_ACQUIRE_TIMEOUT_SECONDS or 15),
        "max_timeout_seconds": int(conf.SANDBOX_MAX_TIMEOUT_SECONDS or 120),
        "max_script_bytes": int(conf.SANDBOX_MAX_SCRIPT_BYTES or 128_000),
        "rate_limit_per_minute": int(conf.SANDBOX_RATE_LIMIT_PER_MINUTE or 30),
        "daily_quota_per_user": int(conf.SANDBOX_DAILY_QUOTA_PER_USER or 500),
        "opensandbox_domain": conf.OPENSANDBOX_DOMAIN,
        "opensandbox_health": health,
        "metrics_24h": {
            "total": total_24h,
            "ok": counts["ok"],
            "failed": counts["failed"],
            "timed_out": counts["timed_out"],
            "rejected": counts["rejected"],
            "success_rate": success_rate,
            "avg_duration_ms": avg_duration_ms,
        },
    }


async def list_sandbox_audits(
    db: AsyncSession,
    *,
    state: str | None = None,
    source_type: str | None = None,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    owner_id: int | None = None,
) -> dict[str, Any]:
    """分页查询沙箱执行与治理拦截审计记录（按最新时间倒序）。"""
    stmt = select(SandboxAudit).where(SandboxAudit.is_deleted == 0)
    if owner_id is not None:
        stmt = stmt.where(SandboxAudit.owner_id == owner_id)
    if state and state.strip():
        stmt = stmt.where(SandboxAudit.state == state.strip())
    if source_type and source_type.strip():
        stmt = stmt.where(SandboxAudit.source_type == source_type.strip())
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                SandboxAudit.target_name.ilike(pat),
                SandboxAudit.script_path.ilike(pat),
                SandboxAudit.sandbox_image.ilike(pat),
                SandboxAudit.reject_reason.ilike(pat),
                SandboxAudit.error_message.ilike(pat),
            )
        )
    stmt = stmt.order_by(SandboxAudit.create_time.desc(), SandboxAudit.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    return build_page_result([serialize_sandbox_audit(r) for r in rows], total=total, page=safe_page, page_size=safe_size)
