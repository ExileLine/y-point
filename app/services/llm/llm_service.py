# @Time    : 2026-12-10 16:05:00
# @Author  : yangyuexiong
# @File    : llm_service.py

import re
from typing import Any
from urllib.parse import urlparse

import httpx
import shortuuid
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import ModelProviderType
from app.core.permissions import (
    assert_owner_or_admin,
    can_manage_resource,
    is_platform_admin,
    require_platform_admin,
    resolve_resource_owner_id,
)
from app.core.security import decrypt_secret, encrypt_secret, mask_secret
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.base import build_deleted_code
from app.models.llm.model_config import ModelConfig
from app.models.llm.model_provider import ModelProvider
from app.schemas.llm.llm import (
    ModelApplyAgentsIn,
    ModelConfigCreateIn,
    ModelConfigUpdateIn,
    ModelProviderCreateIn,
    ModelProviderUpdateIn,
    ProviderBatchImportIn,
)


_AUTH_PREFIX_RE = re.compile(r"^\s*(?:authorization\s*:\s*(?:bearer\s+)?|bearer\s+)", re.IGNORECASE)


def _normalize_api_key(raw: str | None) -> str | None:
    """剥离用户误粘入的 Authorization / Bearer 前缀，仅保留纯 API Key / Token。"""
    if raw is None:
        return None
    cleaned = _AUTH_PREFIX_RE.sub("", str(raw).strip()).strip()
    return cleaned or None


def _serialize_provider(item: ModelProvider, *, actor: Admin | None = None) -> dict:
    """序列化供应商模型并屏蔽密文字段；非管理员查看共享供应商时同步隐藏脱敏 Key 与自定义头。"""
    is_shared = item.owner_id is None or item.code == "local_demo"
    can_manage = can_manage_resource(actor, item.owner_id)
    return {
        "provider_uid": item.provider_uid,
        "code": item.code,
        "name": item.name,
        "provider_type": item.provider_type,
        "base_url": item.base_url,
        "api_key_masked": item.api_key_masked if can_manage else None,
        "has_api_key": bool(item.api_key_encrypted),
        "extra_headers_json": (item.extra_headers_json or {}) if can_manage else {},
        "timeout_seconds": item.timeout_seconds,
        "max_retries": item.max_retries,
        "is_enabled": item.is_enabled,
        "is_default": item.is_default,
        "is_shared": is_shared,
        "can_manage": can_manage,
        "remark": item.remark,
    }


def _serialize_model(item: ModelConfig, *, is_shared: bool = False, can_manage: bool = True) -> dict:
    """序列化模型配置记录。"""
    return {
        "model_uid": item.model_uid,
        "provider_uid": item.provider_uid,
        "model_code": item.model_code,
        "display_name": item.display_name,
        "state": item.state,
        "is_enabled": item.is_enabled,
        "is_default": item.is_default,
        "capabilities_json": item.capabilities_json or [],
        "supports_reasoning": item.supports_reasoning,
        "supports_tools": item.supports_tools,
        "supports_vision": item.supports_vision,
        "max_output_tokens": item.max_output_tokens,
        "default_params_json": item.default_params_json or {},
        "pricing_json": item.pricing_json or {},
        "sort_order": item.sort_order,
        "is_shared": is_shared,
        "can_manage": can_manage,
    }


async def list_providers(
    db: AsyncSession,
    *,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询未删除的模型供应商列表。"""
    stmt = select(ModelProvider).where(ModelProvider.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(
            or_(
                ModelProvider.owner_id == actor.id,
                ModelProvider.owner_id.is_(None),
                ModelProvider.code == "local_demo",
            )
        )
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                ModelProvider.name.ilike(pat),
                ModelProvider.code.ilike(pat),
                ModelProvider.base_url.ilike(pat),
            )
        )
    stmt = stmt.order_by(ModelProvider.is_default.desc(), ModelProvider.id.asc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    return build_page_result([_serialize_provider(r, actor=actor) for r in rows], total=total, page=safe_page, page_size=safe_size)


async def _resolve_or_generate_provider_code(
    db: AsyncSession,
    raw_code: str | None,
    *,
    name: str,
    provider_type: str,
    base_url: str | None,
) -> str:
    """校验显式传入的供应商编码，或在留空时基于名称/网关地址自动生成唯一可读编码。"""
    clean_code = (raw_code or "").strip()
    if clean_code:
        dup = (await db.execute(select(ModelProvider).where(ModelProvider.code == clean_code, ModelProvider.is_deleted == 0))).scalars().first()
        if dup:
            raise CustomException(status_code=400, detail=f"供应商编码 {clean_code} 已存在", custom_code=10003)
        return clean_code

    tokens = re.findall(r"[a-z0-9]+", (name or "").lower())
    base_slug = "_".join(tokens).strip("_")
    if not base_slug and base_url:
        host = (urlparse(base_url.strip()).hostname or "").lower()
        host_tokens = re.findall(r"[a-z0-9]+", host)
        if host_tokens:
            base_slug = f"{provider_type}_{'_'.join(host_tokens)}"
    if not base_slug:
        base_slug = (provider_type or "provider").strip().lower()
    base_slug = base_slug[:48].strip("_") or "provider"
    if base_slug == "local_demo":
        base_slug = "custom_provider"

    existing_codes = set(
        (await db.execute(select(ModelProvider.code).where(ModelProvider.code.like(f"{base_slug}%")))).scalars().all()
    )
    if base_slug not in existing_codes:
        return base_slug
    for idx in range(2, 100):
        candidate = f"{base_slug}_{idx}"
        if candidate not in existing_codes:
            return candidate
    return f"{base_slug[:40]}_{shortuuid.uuid()[:6].lower()}"


async def create_provider(
    db: AsyncSession,
    payload: ModelProviderCreateIn,
    owner_id: int,
    *,
    actor: Admin | None = None,
) -> dict:
    """新增模型供应商配置并加密保存 API Key（仅平台管理员可设为团队共享；code 留空自动生成）。"""
    resolved_owner_id = resolve_resource_owner_id(actor, owner_id, payload.is_shared)
    resolved_code = await _resolve_or_generate_provider_code(
        db,
        payload.code,
        name=payload.name,
        provider_type=payload.provider_type.value,
        base_url=payload.base_url,
    )

    if payload.is_default:
        others = (await db.execute(select(ModelProvider).where(ModelProvider.is_default.is_(True)))).scalars().all()
        for other in others:
            other.is_default = False

    normalized_api_key = _normalize_api_key(payload.api_key)

    item = ModelProvider(
        provider_uid=f"prv_{shortuuid.uuid()[:16]}",
        code=resolved_code,
        name=payload.name.strip(),
        provider_type=payload.provider_type.value,
        base_url=payload.base_url.strip() if payload.base_url else None,
        api_key_encrypted=encrypt_secret(normalized_api_key) if normalized_api_key else None,
        api_key_masked=mask_secret(normalized_api_key) if normalized_api_key else None,
        extra_headers_json=payload.extra_headers_json,
        timeout_seconds=payload.timeout_seconds,
        max_retries=payload.max_retries,
        is_enabled=payload.is_enabled,
        is_default=payload.is_default,
        owner_id=resolved_owner_id,
        remark=payload.remark,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return _serialize_provider(item, actor=actor)


async def update_provider(
    db: AsyncSession,
    provider_uid: str,
    payload: ModelProviderUpdateIn,
    *,
    actor: Admin | None = None,
) -> dict:
    """更新模型供应商配置；api_key 留空时保留原密文（变更上游地址或协议时必须重填 API Key）。"""
    item = (await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == provider_uid, ModelProvider.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="模型供应商不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="模型供应商")

    data = payload.model_dump(exclude_unset=True)
    is_shared = data.pop("is_shared", None)
    if is_shared is True:
        require_platform_admin(actor, action_desc="设置模型供应商为团队共享")
        item.owner_id = None
    elif is_shared is False:
        if item.code == "local_demo":
            raise CustomException(status_code=400, detail="系统预置演示供应商不支持取消团队共享", custom_code=10005)
        if item.owner_id is None:
            require_platform_admin(actor, action_desc="取消模型供应商团队共享")
            if actor is not None:
                item.owner_id = actor.id
    raw_api_key = data.pop("api_key", None)
    normalized_api_key = _normalize_api_key(raw_api_key)
    has_stored_key = bool(item.api_key_encrypted)
    replacing_key = bool(normalized_api_key)
    old_base = (item.base_url or "").strip().rstrip("/")
    next_base = (data["base_url"] or "").strip().rstrip("/") if "base_url" in data else old_base
    old_ptype = str(item.provider_type or "")
    raw_next_ptype = data.get("provider_type", item.provider_type)
    next_ptype = raw_next_ptype.value if hasattr(raw_next_ptype, "value") else str(raw_next_ptype or "")
    if has_stored_key and not replacing_key and (next_base != old_base or next_ptype != old_ptype):
        raise CustomException(
            status_code=400,
            detail="修改上游 Base URL 或供应商协议类型时必须重新填写 API Key，防止既有凭据发往新端点",
            custom_code=10005,
        )

    if data.get("is_default"):
        others = (await db.execute(select(ModelProvider).where(ModelProvider.is_default.is_(True), ModelProvider.provider_uid != provider_uid))).scalars().all()
        for other in others:
            other.is_default = False

    if replacing_key and normalized_api_key is not None:
        item.api_key_encrypted = encrypt_secret(normalized_api_key)
        item.api_key_masked = mask_secret(normalized_api_key)

    for key, value in data.items():
        if key == "provider_type" and value is not None:
            setattr(item, key, value.value if hasattr(value, "value") else value)
        else:
            setattr(item, key, value)

    await db.commit()
    await db.refresh(item)
    return _serialize_provider(item, actor=actor)


async def delete_provider(db: AsyncSession, provider_uid: str, *, actor: Admin | None = None) -> None:
    """逻辑删除模型供应商（禁止删除内置演示供应商或仍有活跃模型的供应商）。"""
    item = (await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == provider_uid, ModelProvider.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="模型供应商不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="模型供应商")
    if item.code == "local_demo":
        raise CustomException(status_code=400, detail="系统内置演示供应商不可删除", custom_code=10005)
    model_count = int(
        (
            await db.execute(
                select(func.count(ModelConfig.id)).where(
                    ModelConfig.provider_uid == provider_uid,
                    ModelConfig.is_deleted == 0,
                )
            )
        ).scalar()
        or 0
    )
    if model_count > 0:
        raise CustomException(
            status_code=400,
            detail=f"该供应商下仍有 {model_count} 个模型配置，请先删除或迁移下属模型",
            custom_code=10005,
        )
    item.code = build_deleted_code(item.code, item.id, max_len=64)
    item.is_deleted = 1
    item.is_enabled = False
    await db.commit()


_REASONING_HINTS = (
    "reasoner",
    "deepseek-r1",
    "-r1",
    "o1",
    "o3",
    "o4",
    "thinking",
    "qwq",
    "claude-3-7",
    "claude-3.7",
    "claude-sonnet-4",
    "claude-opus-4",
    "claude-4",
    "gemini-2.5",
    "gemini-3",
)
_VISION_HINTS = (
    "vision",
    "-vl",
    "4o",
    "4.1",
    "4.5",
    "gpt-5",
    "claude-3",
    "claude-4",
    "claude-sonnet-4",
    "claude-opus-4",
    "gemini-1.5",
    "gemini-2",
    "gemini-3",
)
_NON_TOOL_HINTS = (
    "embedding",
    "embed",
    "rerank",
    "tts",
    "whisper",
    "dall-e",
    "imagen",
    "moderation",
    "audio",
)


def _build_provider_models_request(item: ModelProvider, api_key: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """按供应商协议类型构造模型列表探测请求（URL、Headers、Query Params）。"""
    headers: dict[str, str] = {str(k): str(v) for k, v in (item.extra_headers_json or {}).items()}
    params: dict[str, str] = {}

    if item.provider_type == ModelProviderType.ANTHROPIC:
        base = (item.base_url or "https://api.anthropic.com").rstrip("/")
        url = f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"
        if api_key:
            headers.setdefault("x-api-key", api_key)
        headers.setdefault("anthropic-version", "2023-06-01")
        return url, headers, params

    if item.provider_type == ModelProviderType.GOOGLE_GEMINI:
        base = (item.base_url or "https://generativelanguage.googleapis.com").rstrip("/")
        url = f"{base}/models" if base.endswith("/v1beta") or base.endswith("/v1") else f"{base}/v1beta/models"
        if api_key:
            params["key"] = api_key
        return url, headers, params

    if item.provider_type == ModelProviderType.DEEPSEEK:
        base = (item.base_url or "https://api.deepseek.com/v1").rstrip("/")
        url = f"{base}/models"
        if api_key:
            headers.setdefault("Authorization", f"Bearer {api_key}")
        return url, headers, params

    base = (item.base_url or "https://api.openai.com/v1").rstrip("/")
    url = f"{base}/models"
    if api_key:
        headers.setdefault("Authorization", f"Bearer {api_key}")
    return url, headers, params


_EMBEDDING_HINTS = (
    "embedding",
    "embed",
    "bge-",
    "bge_",
    "gte-",
    "e5-",
    "m3e",
)


def _infer_model_capabilities(model_code: str) -> tuple[bool, bool, bool, bool]:
    """根据模型标识启发式推断思考流、工具调用、视觉理解与向量 Embedding 能力。"""
    mid = model_code.lower()
    is_embedding = any(token in mid for token in _EMBEDDING_HINTS)
    if is_embedding:
        return False, False, False, True
    supports_reasoning = any(token in mid for token in _REASONING_HINTS)
    supports_vision = any(token in mid for token in _VISION_HINTS)
    supports_tools = not any(token in mid for token in _NON_TOOL_HINTS)
    return supports_reasoning, supports_tools, supports_vision, False


def _parse_discovered_models(provider_type: str, payload: Any) -> list[dict[str, Any]]:
    """兼容解析 OpenAI / DeepSeek / Anthropic / Google Gemini 等多协议模型目录响应。"""
    raw_items: list[Any] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            raw_items = payload["data"]
        elif isinstance(payload.get("models"), list):
            raw_items = payload["models"]
    elif isinstance(payload, list):
        raw_items = payload

    seen: set[str] = set()
    parsed: list[dict[str, Any]] = []
    for entry in raw_items:
        model_code = ""
        display_name = ""
        owned_by: str | None = None

        if isinstance(entry, str):
            model_code = entry.strip()
            display_name = model_code
        elif isinstance(entry, dict):
            raw_id = entry.get("id") or entry.get("name") or ""
            model_code = str(raw_id).strip()
            if provider_type == ModelProviderType.GOOGLE_GEMINI and model_code.startswith("models/"):
                model_code = model_code.removeprefix("models/")
            elif model_code.startswith("models/"):
                model_code = model_code.removeprefix("models/")
            raw_display = entry.get("display_name") or entry.get("displayName") or model_code
            display_name = str(raw_display).strip() or model_code
            raw_owner = entry.get("owned_by")
            owned_by = str(raw_owner).strip() if raw_owner else None

        if not model_code or model_code in seen:
            continue
        seen.add(model_code)
        supports_reasoning, supports_tools, supports_vision, is_embedding = _infer_model_capabilities(model_code)
        parsed.append(
            {
                "model_code": model_code,
                "display_name": display_name,
                "owned_by": owned_by,
                "supports_reasoning": supports_reasoning,
                "supports_tools": supports_tools,
                "supports_vision": supports_vision,
                "is_embedding": is_embedding,
            }
        )

    parsed.sort(key=lambda x: x["model_code"].lower())
    return parsed


async def test_provider_connection(db: AsyncSession, provider_uid: str, *, actor: Admin | None = None) -> dict:
    """探测模型供应商端点连通性。"""
    item = (await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == provider_uid, ModelProvider.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="模型供应商不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="模型供应商")

    if item.code == "local_demo":
        return {
            "ok": True,
            "message": "本地多 Agent 演示引擎已就绪（无需外部 API Key）",
        }

    api_key = decrypt_secret(item.api_key_encrypted)
    allow_keyless = item.provider_type == ModelProviderType.OPENAI_COMPATIBLE and bool(item.base_url)
    if not api_key and not allow_keyless:
        return {
            "ok": False,
            "message": "尚未配置 API Key，请先填写并保存后再测试",
        }

    url, headers, params = _build_provider_models_request(item, api_key)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=headers, params=params)
        if resp.status_code < 400:
            return {
                "ok": True,
                "message": f"连通性测试成功（HTTP {resp.status_code}）",
            }
        return {
            "ok": False,
            "message": f"上游返回异常状态码 HTTP {resp.status_code}，请检查 Key 或 Base URL",
        }
    except Exception as exc:
        return {
            "ok": False,
            "message": f"连接上游失败：{type(exc).__name__}",
        }


async def discover_provider_models(db: AsyncSession, provider_uid: str, *, actor: Admin | None = None) -> dict:
    """调用模型供应商上游目录接口，自动发现可添加的模型列表。"""
    item = (await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == provider_uid, ModelProvider.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="模型供应商不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="模型供应商")

    existing_rows = (
        (
            await db.execute(
                select(ModelConfig.model_code).where(
                    ModelConfig.provider_uid == provider_uid,
                    ModelConfig.is_deleted == 0,
                )
            )
        )
        .scalars()
        .all()
    )
    existing_codes = set(existing_rows)

    if item.code == "local_demo":
        demo_code = "yp-demo-multi-agent"
        return {
            "ok": True,
            "provider_uid": item.provider_uid,
            "message": "已发现 1 个本地演示模型",
            "models": [
                {
                    "model_code": demo_code,
                    "display_name": "Y-Point Demo（多 Agent 本地演示模型）",
                    "owned_by": "local_demo",
                    "supports_reasoning": True,
                    "supports_tools": True,
                    "supports_vision": False,
                    "is_embedding": False,
                    "already_added": demo_code in existing_codes,
                }
            ],
        }

    api_key = decrypt_secret(item.api_key_encrypted)
    allow_keyless = item.provider_type == ModelProviderType.OPENAI_COMPATIBLE and bool(item.base_url)
    if not api_key and not allow_keyless:
        return {
            "ok": False,
            "provider_uid": item.provider_uid,
            "message": "尚未配置 API Key，请先填写并保存后再发现模型",
            "models": [],
        }

    url, headers, params = _build_provider_models_request(item, api_key)
    timeout_sec = min(max(float(item.timeout_seconds or 15), 5.0), 30.0)
    try:
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.get(url, headers=headers, params=params)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "provider_uid": item.provider_uid,
                "message": f"上游返回异常状态码 HTTP {resp.status_code}，请检查 API Key 或 Base URL（也可手动输入模型编码）",
                "models": [],
            }
        payload = resp.json()
    except Exception as exc:
        return {
            "ok": False,
            "provider_uid": item.provider_uid,
            "message": f"发现模型失败（{type(exc).__name__}），请检查网络与 Base URL（也可手动输入模型编码）",
            "models": [],
        }

    discovered = _parse_discovered_models(item.provider_type, payload)
    for row in discovered:
        row["already_added"] = row["model_code"] in existing_codes

    if not discovered:
        return {
            "ok": True,
            "provider_uid": item.provider_uid,
            "message": "上游未返回模型列表，可手动输入模型编码添加",
            "models": [],
        }

    return {
        "ok": True,
        "provider_uid": item.provider_uid,
        "message": f"成功发现 {len(discovered)} 个可用模型",
        "models": discovered,
    }


async def list_models(
    db: AsyncSession,
    provider_uid: str | None = None,
    *,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询模型目录列表。"""
    stmt = select(ModelConfig).where(ModelConfig.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        visible_providers = select(ModelProvider.provider_uid).where(
            ModelProvider.is_deleted == 0,
            or_(
                ModelProvider.owner_id == actor.id,
                ModelProvider.owner_id.is_(None),
                ModelProvider.code == "local_demo",
            ),
        )
        stmt = stmt.where(ModelConfig.provider_uid.in_(visible_providers))
    if provider_uid:
        stmt = stmt.where(ModelConfig.provider_uid == provider_uid)
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                ModelConfig.display_name.ilike(pat),
                ModelConfig.model_code.ilike(pat),
            )
        )
    stmt = stmt.order_by(ModelConfig.is_default.desc(), ModelConfig.sort_order.asc(), ModelConfig.id.asc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    provider_uids = {r.provider_uid for r in rows if r.provider_uid}
    provider_map: dict[str, ModelProvider] = {}
    if provider_uids:
        p_rows = (
            await db.execute(select(ModelProvider).where(ModelProvider.provider_uid.in_(provider_uids)))
        ).scalars().all()
        provider_map = {p.provider_uid: p for p in p_rows}
    serialized_models = []
    for r in rows:
        prov = provider_map.get(r.provider_uid)
        p_shared = bool(prov is not None and (prov.owner_id is None or prov.code == "local_demo"))
        p_manage = can_manage_resource(actor, prov.owner_id if prov is not None else None)
        serialized_models.append(_serialize_model(r, is_shared=p_shared, can_manage=p_manage))
    return build_page_result(serialized_models, total=total, page=safe_page, page_size=safe_size)


async def create_model(db: AsyncSession, payload: ModelConfigCreateIn, *, actor: Admin | None = None) -> dict:
    """新增模型目录配置。"""
    provider = (
        await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == payload.provider_uid, ModelProvider.is_deleted == 0))
    ).scalars().first()
    if not provider:
        raise CustomException(status_code=404, detail="所属模型供应商不存在", custom_code=10002)
    assert_owner_or_admin(actor, provider.owner_id, resource_name="模型供应商")

    dup = (
        await db.execute(
            select(ModelConfig).where(
                ModelConfig.provider_uid == payload.provider_uid,
                ModelConfig.model_code == payload.model_code,
                ModelConfig.is_deleted == 0,
            )
        )
    ).scalars().first()
    if dup:
        raise CustomException(status_code=400, detail=f"该供应商下模型 {payload.model_code} 已存在", custom_code=10003)

    if payload.is_default:
        others = (await db.execute(select(ModelConfig).where(ModelConfig.is_default.is_(True)))).scalars().all()
        for other in others:
            other.is_default = False

    item = ModelConfig(
        model_uid=f"mdl_{shortuuid.uuid()[:16]}",
        provider_uid=payload.provider_uid,
        model_code=payload.model_code.strip(),
        display_name=payload.display_name.strip(),
        state=payload.state.value,
        is_enabled=payload.is_enabled,
        is_default=payload.is_default,
        capabilities_json=[c.value for c in payload.capabilities_json],
        supports_reasoning=payload.supports_reasoning,
        supports_tools=payload.supports_tools,
        supports_vision=payload.supports_vision,
        max_output_tokens=payload.max_output_tokens,
        default_params_json=payload.default_params_json,
        pricing_json=payload.pricing_json,
        sort_order=payload.sort_order,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return _serialize_model(
        item,
        is_shared=provider.owner_id is None or provider.code == "local_demo",
        can_manage=can_manage_resource(actor, provider.owner_id),
    )


async def update_model(
    db: AsyncSession,
    model_uid: str,
    payload: ModelConfigUpdateIn,
    *,
    actor: Admin | None = None,
) -> dict:
    """更新模型目录配置。"""
    item = (await db.execute(select(ModelConfig).where(ModelConfig.model_uid == model_uid, ModelConfig.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="模型配置不存在", custom_code=10002)
    provider = (
        await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == item.provider_uid, ModelProvider.is_deleted == 0))
    ).scalars().first()
    assert_owner_or_admin(actor, provider.owner_id if provider else None, resource_name="模型配置")

    data = payload.model_dump(exclude_unset=True)
    if data.get("is_default"):
        others = (await db.execute(select(ModelConfig).where(ModelConfig.is_default.is_(True), ModelConfig.model_uid != model_uid))).scalars().all()
        for other in others:
            other.is_default = False

    for key, value in data.items():
        if key == "capabilities_json" and value is not None:
            setattr(item, key, [c.value if hasattr(c, "value") else c for c in value])
        elif key == "state" and value is not None:
            setattr(item, key, value.value if hasattr(value, "value") else value)
        else:
            setattr(item, key, value)

    await db.commit()
    await db.refresh(item)
    return _serialize_model(
        item,
        is_shared=bool(provider is not None and (provider.owner_id is None or provider.code == "local_demo")),
        can_manage=can_manage_resource(actor, provider.owner_id if provider else None),
    )


async def delete_model(db: AsyncSession, model_uid: str, *, actor: Admin | None = None) -> None:
    """逻辑删除模型目录配置。"""
    item = (await db.execute(select(ModelConfig).where(ModelConfig.model_uid == model_uid, ModelConfig.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="模型配置不存在", custom_code=10002)
    provider = (
        await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == item.provider_uid, ModelProvider.is_deleted == 0))
    ).scalars().first()
    assert_owner_or_admin(actor, provider.owner_id if provider else None, resource_name="模型配置")
    item.model_code = build_deleted_code(item.model_code, item.id, max_len=128)
    item.is_deleted = 1
    item.is_enabled = False
    await db.commit()


async def apply_model_to_agents(
    db: AsyncSession,
    model_uid: str,
    payload: ModelApplyAgentsIn,
    *,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """将指定对话模型批量应用到当前用户可管理的 Agent（含主协调与子 Agent）。"""
    model = (await db.execute(select(ModelConfig).where(ModelConfig.model_uid == model_uid, ModelConfig.is_deleted == 0))).scalars().first()
    if not model:
        raise CustomException(status_code=404, detail="模型配置不存在", custom_code=10002)
    if not model.is_enabled:
        raise CustomException(status_code=400, detail="目标模型未启用，请先启用后再批量应用", custom_code=400)

    provider = (
        await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == model.provider_uid, ModelProvider.is_deleted == 0))
    ).scalars().first()
    if not provider or not provider.is_enabled:
        raise CustomException(status_code=400, detail="所属模型供应商不存在或未启用", custom_code=400)

    caps = [str(c).lower() for c in (model.capabilities_json or [])]
    if "embedding" in caps and "chat" not in caps:
        raise CustomException(status_code=400, detail="向量（Embedding）模型不可作为对话 Agent 的主模型", custom_code=400)

    from app.services.agents.agent_service import assert_can_use_model

    await assert_can_use_model(db, model_uid, actor)

    demo_rows = (
        (
            await db.execute(
                select(ModelConfig.model_uid)
                .join(ModelProvider, ModelConfig.provider_uid == ModelProvider.provider_uid)
                .where(
                    ModelConfig.is_deleted == 0,
                    ModelProvider.is_deleted == 0,
                    or_(
                        ModelProvider.code == "local_demo",
                        ModelConfig.model_code == "yp-demo-multi-agent",
                        ModelConfig.model_uid == "mdl_demo_multi_agent",
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    demo_model_uids = set(demo_rows) | {"mdl_demo_multi_agent"}

    stmt = select(AgentProfile).where(AgentProfile.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(AgentProfile.owner_id == actor.id, AgentProfile.is_default.is_(False))

    if payload.scope == "selected":
        wanted_uids = list(dict.fromkeys(str(u).strip() for u in (payload.agent_uids or []) if str(u).strip()))
        if not wanted_uids:
            raise CustomException(status_code=400, detail="请至少选择一个目标 Agent", custom_code=400)
        stmt = stmt.where(AgentProfile.agent_uid.in_(wanted_uids))

    agents = list((await db.execute(stmt.order_by(AgentProfile.is_default.desc(), AgentProfile.id.asc()))).scalars().all())
    if payload.scope == "demo_only":
        candidates = [a for a in agents if a.model_uid in demo_model_uids]
    else:
        candidates = agents

    updated_agents: list[dict[str, str]] = []
    skipped_count = 0
    for agent in candidates:
        if agent.model_uid == model_uid:
            skipped_count += 1
            continue
        agent.model_uid = model_uid
        agent.config_version = int(agent.config_version or 1) + 1
        updated_agents.append({"agent_uid": agent.agent_uid, "name": agent.name})

    if updated_agents:
        await db.commit()

    return {
        "model_uid": model.model_uid,
        "model_name": model.display_name,
        "scope": payload.scope,
        "updated_count": len(updated_agents),
        "skipped_count": skipped_count,
        "updated_agents": updated_agents,
    }


def _is_embedding_model_row(row: ModelConfig) -> bool:
    caps = [str(c).lower() for c in (row.capabilities_json or [])]
    return "embedding" in caps and "chat" not in caps


async def batch_import_provider_models(
    db: AsyncSession,
    provider_uid: str,
    payload: ProviderBatchImportIn,
    *,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """批量导入指定供应商的多个模型，并可一次性设置默认对话模型及自动替换 Agent 模型。"""
    provider = (
        await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == provider_uid, ModelProvider.is_deleted == 0))
    ).scalars().first()
    if not provider:
        raise CustomException(status_code=404, detail="所属模型供应商不存在", custom_code=10002)
    assert_owner_or_admin(actor, provider.owner_id, resource_name="模型供应商")

    existing_rows = (
        await db.execute(
            select(ModelConfig).where(
                ModelConfig.provider_uid == provider_uid,
                ModelConfig.is_deleted == 0,
            )
        )
    ).scalars().all()
    existing_by_code: dict[str, ModelConfig] = {r.model_code: r for r in existing_rows}

    seen_codes: set[str] = set()
    skipped_codes: list[str] = []
    created_rows: list[ModelConfig] = []
    created_chat_by_code: dict[str, ModelConfig] = {}
    existing_chat_by_code: dict[str, ModelConfig] = {}

    base_sort = max((int(r.sort_order or 0) for r in existing_rows), default=0)
    for offset, entry in enumerate(payload.models):
        clean_code = (entry.model_code or "").strip()
        if not clean_code or clean_code in seen_codes:
            continue
        seen_codes.add(clean_code)

        if clean_code in existing_by_code:
            skipped_codes.append(clean_code)
            existing_row = existing_by_code[clean_code]
            if not _is_embedding_model_row(existing_row):
                existing_chat_by_code[clean_code] = existing_row
            continue

        inf_reasoning, inf_tools, inf_vision, inf_emb = _infer_model_capabilities(clean_code)
        is_emb = inf_emb if entry.is_embedding is None else bool(entry.is_embedding)
        if is_emb:
            supports_reasoning = False
            supports_tools = False
            supports_vision = False
            capabilities = ["embedding"]
        else:
            supports_reasoning = inf_reasoning if entry.supports_reasoning is None else bool(entry.supports_reasoning)
            supports_tools = inf_tools if entry.supports_tools is None else bool(entry.supports_tools)
            supports_vision = inf_vision if entry.supports_vision is None else bool(entry.supports_vision)
            capabilities = ["chat"]
            if supports_tools:
                capabilities.append("tool_calling")
            if supports_reasoning:
                capabilities.append("reasoning")
            if supports_vision:
                capabilities.append("vision")

        display_name = (entry.display_name or "").strip() or clean_code
        row = ModelConfig(
            model_uid=f"mdl_{shortuuid.uuid()[:16]}",
            provider_uid=provider_uid,
            model_code=clean_code,
            display_name=display_name[:128],
            state="active",
            is_enabled=True,
            is_default=False,
            capabilities_json=capabilities,
            supports_reasoning=supports_reasoning,
            supports_tools=supports_tools,
            supports_vision=supports_vision,
            max_output_tokens=entry.max_output_tokens,
            default_params_json={},
            pricing_json={},
            sort_order=min(base_sort + offset, 9999),
        )
        db.add(row)
        created_rows.append(row)
        if not is_emb:
            created_chat_by_code[clean_code] = row

    wanted_default_code = (payload.default_model_code or "").strip()
    primary_chat_model: ModelConfig | None = None
    if wanted_default_code:
        primary_chat_model = created_chat_by_code.get(wanted_default_code) or existing_chat_by_code.get(wanted_default_code)
    if primary_chat_model is None and created_chat_by_code:
        primary_chat_model = next(iter(created_chat_by_code.values()))
    if primary_chat_model is None and existing_chat_by_code:
        primary_chat_model = next(iter(existing_chat_by_code.values()))

    default_applied = False
    if payload.set_default_chat_model and primary_chat_model is not None:
        if actor is not None and not is_platform_admin(actor):
            own_provider_uids = select(ModelProvider.provider_uid).where(
                ModelProvider.owner_id == actor.id,
                ModelProvider.is_deleted == 0,
            )
            others = (
                await db.execute(
                    select(ModelConfig).where(
                        ModelConfig.is_default.is_(True),
                        ModelConfig.provider_uid.in_(own_provider_uids),
                    )
                )
            ).scalars().all()
        else:
            others = (await db.execute(select(ModelConfig).where(ModelConfig.is_default.is_(True)))).scalars().all()
        for other in others:
            other.is_default = False
        primary_chat_model.is_default = True
        default_applied = True

    if created_rows or default_applied:
        await db.commit()
        for row in created_rows:
            await db.refresh(row)
        if primary_chat_model is not None and primary_chat_model not in created_rows:
            await db.refresh(primary_chat_model)

    apply_res: dict[str, Any] | None = None
    if (
        payload.apply_to_agents_scope != "none"
        and primary_chat_model is not None
        and provider.is_enabled
        and primary_chat_model.is_enabled
    ):
        apply_res = await apply_model_to_agents(
            db,
            primary_chat_model.model_uid,
            ModelApplyAgentsIn(scope=payload.apply_to_agents_scope),
            actor=actor,
        )

    is_shared = provider.owner_id is None or provider.code == "local_demo"
    can_manage = can_manage_resource(actor, provider.owner_id)
    return {
        "provider_uid": provider.provider_uid,
        "created_count": len(created_rows),
        "skipped_count": len(skipped_codes),
        "skipped_codes": skipped_codes,
        "created_models": [_serialize_model(m, is_shared=is_shared, can_manage=can_manage) for m in created_rows],
        "default_model_uid": primary_chat_model.model_uid if default_applied and primary_chat_model is not None else None,
        "default_model_name": primary_chat_model.display_name if default_applied and primary_chat_model is not None else None,
        "applied_agents_scope": payload.apply_to_agents_scope if apply_res is not None else "none",
        "applied_agents_count": int(apply_res["updated_count"]) if apply_res is not None else 0,
    }
