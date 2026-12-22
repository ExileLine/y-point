# @Time    : 2026-12-12 12:55:00
# @Author  : yangyuexiong
# @File    : skill_package_service.py

import asyncio
import ast
import hashlib
import importlib.metadata
import importlib.util
from io import BytesIO
import json
import mimetypes
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
from typing import Any
import zipfile

from fastapi import UploadFile
import shortuuid
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
import yaml

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import SkillState
from app.core.permissions import assert_owner_or_admin, require_platform_admin, resolve_resource_owner_id
from app.models.admin import Admin
from app.models.skills.skill_definition import SkillDefinition

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_SKILL_STORAGE_ROOT = _PROJECT_ROOT / "storage" / "skills"

_MAX_PACKAGE_BYTES = 30 * 1024 * 1024  # 30 MB uncompressed
_MAX_PACKAGE_FILES = 200
_MAX_TEXT_PREVIEW_BYTES = 64 * 1024  # 64 KB text preview cap
_MAX_TEXT_EDIT_BYTES = 128 * 1024  # 128 KB online edit cap

_PREBUILT_SANDBOX_PACKAGES = frozenset(
    {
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
    }
)

_IMPORT_TO_PYPI: dict[str, str] = {
    "docx": "python-docx",
    "pil": "pillow",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "fitz": "pymupdf",
    "sklearn": "scikit-learn",
    "cv2": "opencv-python",
    "dateutil": "python-dateutil",
    "dotenv": "python-dotenv",
    "pptx": "python-pptx",
    "crypto": "pycryptodome",
}
_PYPI_TO_IMPORT: dict[str, str] = {v: k for k, v in _IMPORT_TO_PYPI.items()}
_REQ_LINE_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*([^#;\s]*).*$")

_FRONTMATTER_RE = re.compile(r"\A\ufeff?---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
_SLUG_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_VERSION_SAFE_RE = re.compile(r"[^a-zA-Z0-9._-]+")

_TEXT_EXTENSIONS = frozenset(
    {
        ".md",
        ".markdown",
        ".txt",
        ".json",
        ".yaml",
        ".yml",
        ".csv",
        ".tsv",
        ".py",
        ".sh",
        ".bash",
        ".sql",
        ".xml",
        ".html",
        ".htm",
        ".css",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".toml",
        ".ini",
        ".cfg",
        ".env",
        ".jsonl",
    }
)


def parse_skill_markdown(text: str) -> tuple[dict[str, Any], str]:
    """解析 SKILL.md 顶部的 YAML Frontmatter 与正文 Markdown。"""
    clean = (text or "").replace("\r\n", "\n")
    m = _FRONTMATTER_RE.match(clean)
    if not m:
        return {}, clean.strip()
    raw_yaml = m.group(1)
    body = clean[m.end() :].strip()
    try:
        loaded = yaml.safe_load(raw_yaml)
        frontmatter = loaded if isinstance(loaded, dict) else {}
    except Exception:
        frontmatter = {}
    return frontmatter, body


def classify_skill_path(rel_path: str) -> str:
    """按业界 Agent Skills 目录约定归类技能包内文件。"""
    norm = rel_path.strip("/")
    lower = norm.lower()
    if lower == "skill.md":
        return "skill_md"
    if lower.startswith("references/"):
        return "reference"
    if lower.startswith("scripts/"):
        return "script"
    if lower.startswith("assets/examples/"):
        return "asset_example"
    if lower.startswith("assets/schemas/"):
        return "asset_schema"
    if lower.startswith("assets/templates/"):
        return "asset_template"
    if lower.startswith("assets/"):
        return "asset"
    return "other"


def summarize_package_manifest(manifest: list[dict[str, Any]] | None) -> dict[str, int]:
    """汇总技能包内各类文件数量（用于列表徽章与 Prompt 提示）。"""
    items = manifest or []
    scripts = 0
    references = 0
    assets = 0
    total_bytes = 0
    for item in items:
        cat = str(item.get("category") or "")
        total_bytes += int(item.get("size_bytes") or 0)
        if cat == "script":
            scripts += 1
        elif cat == "reference":
            references += 1
        elif cat.startswith("asset"):
            assets += 1
    return {
        "total_files": len(items),
        "total_bytes": total_bytes,
        "scripts": scripts,
        "references": references,
        "assets": assets,
    }


def _slugify_code(raw: str) -> str:
    """将目录名或技能名称规范化为安全技能编码。"""
    cleaned = _SLUG_SAFE_RE.sub("_", (raw or "").strip().lower()).strip("_-")
    if not cleaned:
        cleaned = f"skill_{shortuuid.uuid()[:8].lower()}"
    return cleaned[:120]


def _normalize_rel_path(raw_path: str) -> str | None:
    """校验并规范化相对路径；拒绝路径穿越与系统噪声文件，忽略目录项。"""
    if not raw_path:
        return None
    normalized = raw_path.replace("\\", "/").strip()
    if not normalized or normalized.endswith("/"):
        return None
    if normalized.startswith("/") or re.match(r"^[a-zA-Z]:", normalized):
        raise CustomException(status_code=400, detail=f"技能包包含非法绝对路径: {raw_path}", custom_code=10005)
    posix = PurePosixPath(normalized)
    parts = [p for p in posix.parts if p not in ("", ".")]
    if not parts:
        return None
    if any(p == ".." for p in parts):
        raise CustomException(status_code=400, detail=f"技能包包含非法路径穿越: {raw_path}", custom_code=10005)
    # 过滤 macOS / 常见隐藏系统垃圾文件
    if any(p == "__MACOSX" or p == ".DS_Store" or p.startswith("._") or p == ".git" for p in parts):
        return None
    return "/".join(parts)


def _strip_single_wrapper_dir(raw_entries: dict[str, bytes], fallback_hint: str) -> tuple[dict[str, bytes], str]:
    """若所有文件位于单一顶层目录下（如 my-skill/SKILL.md），自动剥离该外层目录。"""
    if not raw_entries:
        return {}, fallback_hint
    has_root_skill_md = any(p.lower() == "skill.md" for p in raw_entries)
    if has_root_skill_md:
        return raw_entries, fallback_hint

    top_dirs = {p.split("/", 1)[0] for p in raw_entries if "/" in p}
    all_nested = all("/" in p for p in raw_entries)
    if all_nested and len(top_dirs) == 1:
        wrapper = next(iter(top_dirs))
        stripped = {p.split("/", 1)[1]: data for p, data in raw_entries.items()}
        return stripped, wrapper or fallback_hint
    return raw_entries, fallback_hint


def extract_entries_from_zip(raw_bytes: bytes, filename_hint: str = "") -> tuple[dict[str, bytes], str]:
    """安全解压 .zip 技能包到内存映射（拒绝 Zip Slip、软链接、超大体积与超多文件）。"""
    if not raw_bytes:
        raise CustomException(status_code=400, detail="上传的技能包为空", custom_code=10001)
    try:
        zf = zipfile.ZipFile(BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise CustomException(status_code=400, detail="文件不是有效的 .zip 压缩包", custom_code=10005) from exc

    raw_entries: dict[str, bytes] = {}
    total_bytes = 0
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode and stat.S_ISLNK(mode):
                raise CustomException(status_code=400, detail=f"技能包不允许包含符号链接: {info.filename}", custom_code=10005)
            rel = _normalize_rel_path(info.filename)
            if not rel:
                continue
            if len(raw_entries) >= _MAX_PACKAGE_FILES:
                raise CustomException(status_code=400, detail=f"技能包文件数超过上限（最多 {_MAX_PACKAGE_FILES} 个）", custom_code=10005)
            data = zf.read(info)
            total_bytes += len(data)
            if total_bytes > _MAX_PACKAGE_BYTES:
                raise CustomException(status_code=400, detail="技能包解压后体积超过上限（最大 30 MB）", custom_code=10005)
            raw_entries[rel] = data

    stem = Path(filename_hint or "").stem
    return _strip_single_wrapper_dir(raw_entries, stem)


async def extract_entries_from_uploads(
    files: list[UploadFile],
    relative_paths: list[str] | None = None,
) -> tuple[dict[str, bytes], str]:
    """从浏览器多文件/文件夹上传中提取安全相对路径映射。"""
    if not files:
        raise CustomException(status_code=400, detail="请至少选择一个技能包或技能目录文件", custom_code=10001)

    raw_entries: dict[str, bytes] = {}
    total_bytes = 0
    for idx, up in enumerate(files):
        rel_candidate = (
            relative_paths[idx]
            if relative_paths and idx < len(relative_paths) and relative_paths[idx]
            else (up.filename or "")
        )
        rel = _normalize_rel_path(rel_candidate)
        if not rel:
            continue
        if len(raw_entries) >= _MAX_PACKAGE_FILES:
            raise CustomException(status_code=400, detail=f"技能包文件数超过上限（最多 {_MAX_PACKAGE_FILES} 个）", custom_code=10005)
        data = await up.read()
        total_bytes += len(data)
        if total_bytes > _MAX_PACKAGE_BYTES:
            raise CustomException(status_code=400, detail="技能包总体积超过上限（最大 30 MB）", custom_code=10005)
        raw_entries[rel] = data

    return _strip_single_wrapper_dir(raw_entries, "")


def _is_text_file(rel_path: str, data: bytes | None = None) -> bool:
    """判断技能包内文件是否为可在线预览的文本文件。"""
    ext = Path(rel_path).suffix.lower()
    if ext in _TEXT_EXTENSIONS:
        return True
    if data is not None and len(data) <= 4096 and b"\x00" not in data:
        try:
            data.decode("utf-8")
            return True
        except UnicodeDecodeError:
            return False
    return False


def _parse_package_entries(entries: dict[str, bytes], root_hint: str) -> dict[str, Any]:
    """校验 SKILL.md、解析 Frontmatter 并构建标准化文件清单。"""
    if not entries:
        raise CustomException(status_code=400, detail="技能包内未检测到有效文件", custom_code=10005)

    skill_md_key = next((k for k in entries if k.lower() == "skill.md"), None)
    if not skill_md_key:
        raise CustomException(status_code=400, detail="技能包根目录缺少必需的 SKILL.md 文件", custom_code=10005)

    # 统一将 skill.md 规范化为 SKILL.md
    normalized_entries: dict[str, bytes] = {}
    for k, v in entries.items():
        norm_k = "SKILL.md" if k == skill_md_key else k
        normalized_entries[norm_k] = v

    try:
        skill_md_text = normalized_entries["SKILL.md"].decode("utf-8")
    except UnicodeDecodeError:
        skill_md_text = normalized_entries["SKILL.md"].decode("utf-8", errors="replace")

    frontmatter, body_markdown = parse_skill_markdown(skill_md_text)

    raw_name = str(frontmatter.get("name") or "").strip()
    if not raw_name:
        # 尝试从正文首行一级标题提取名称
        h1_match = re.search(r"(?m)^\s*#\s+(.+?)\s*$", body_markdown)
        raw_name = h1_match.group(1).strip() if h1_match else (root_hint or "未命名技能")
    name = raw_name[:128]

    raw_code = str(frontmatter.get("code") or "").strip()
    code = _slugify_code(raw_code or root_hint or name)

    description = str(frontmatter.get("description") or "").strip()[:512]
    if not description:
        # 从正文首段提取简短摘要
        first_para = next((ln.strip().lstrip("# ").strip() for ln in body_markdown.splitlines() if ln.strip()), "")
        description = first_para[:240]

    version = str(frontmatter.get("version") or "1.0.0").strip()[:32] or "1.0.0"

    raw_tags = frontmatter.get("tags")
    tags: list[str] = []
    if isinstance(raw_tags, list):
        tags = [str(t).strip() for t in raw_tags if str(t).strip()][:20]
    elif isinstance(raw_tags, str) and raw_tags.strip():
        tags = [t.strip() for t in re.split(r"[,，\s]+", raw_tags) if t.strip()][:20]

    manifest: list[dict[str, Any]] = []
    for rel_path in sorted(normalized_entries.keys()):
        raw = normalized_entries[rel_path]
        mime_type, _ = mimetypes.guess_type(rel_path)
        category = classify_skill_path(rel_path)
        manifest.append(
            {
                "path": rel_path,
                "category": category,
                "size_bytes": len(raw),
                "mime_type": mime_type or ("text/plain" if _is_text_file(rel_path, raw) else "application/octet-stream"),
                "is_binary": not _is_text_file(rel_path, raw),
                "sha256": hashlib.sha256(raw).hexdigest()[:16],
            }
        )

    summary = summarize_package_manifest(manifest)
    return {
        "entries": normalized_entries,
        "metadata": {
            "code": code,
            "name": name,
            "description": description,
            "version": version,
            "tags_json": tags,
        },
        "instructions_markdown": body_markdown,
        "manifest": manifest,
        "summary": summary,
    }


def _normalize_pkg_name(raw_name: str) -> str:
    return re.sub(r"[-_.]+", "-", (raw_name or "").strip().lower()).strip("-")


def _is_pkg_installed_in_host(pypi_name: str, import_hint: str | None = None) -> bool:
    norm = _normalize_pkg_name(pypi_name)
    candidates = [norm, norm.replace("-", "_")]
    if import_hint:
        candidates.insert(0, import_hint)
    mapped_imp = _PYPI_TO_IMPORT.get(norm)
    if mapped_imp:
        candidates.insert(0, mapped_imp)
    for mod in candidates:
        if not mod:
            continue
        try:
            if importlib.util.find_spec(mod) is not None:
                return True
        except (ValueError, ModuleNotFoundError):
            pass
    for dist_name in {pypi_name, norm, norm.replace("-", "_")}:
        try:
            importlib.metadata.distribution(dist_name)
            return True
        except importlib.metadata.PackageNotFoundError:
            pass
    return False


def analyze_skill_dependencies(
    *,
    entries: dict[str, bytes] | None = None,
    package_uri: str | None = None,
) -> dict[str, Any]:
    """解析技能包的 requirements.txt、y-point.yaml 与 scripts/*.py 导入依赖，并校验宿主机与预制沙箱镜像覆盖度。"""
    file_map: dict[str, bytes] = {}
    if entries is not None:
        file_map = dict(entries)
    elif package_uri:
        pkg_dir = resolve_skill_package_dir(package_uri)
        if pkg_dir:
            for fp in pkg_dir.rglob("*"):
                if fp.is_file():
                    rel = fp.relative_to(pkg_dir).as_posix()
                    if rel.lower() in {"requirements.txt", "scripts/requirements.txt", "y-point.yaml", "y-point.yml"} or (
                        rel.lower().startswith("scripts/") and rel.lower().endswith(".py")
                    ):
                        try:
                            file_map[rel] = fp.read_bytes()
                        except OSError:
                            continue

    discovered: dict[str, dict[str, Any]] = {}
    stdlib_names = set(getattr(sys, "stdlib_module_names", set())) | set(sys.builtin_module_names)
    local_script_stems = {
        Path(p).stem.lower()
        for p in file_map
        if p.lower().startswith("scripts/") and p.lower().endswith(".py")
    }

    def _add_dep(raw_pkg: str, *, specifier: str = "", source: str, import_hint: str | None = None) -> None:
        norm = _normalize_pkg_name(raw_pkg)
        if not norm or norm in {"python", "pip", "setuptools", "wheel"}:
            return
        if norm in discovered:
            if source == "requirements.txt":
                discovered[norm]["source"] = "requirements.txt"
                if specifier:
                    discovered[norm]["specifier"] = specifier
            return
        in_host = _is_pkg_installed_in_host(norm, import_hint=import_hint)
        in_sandbox = norm in _PREBUILT_SANDBOX_PACKAGES
        discovered[norm] = {
            "package": norm,
            "specifier": specifier,
            "source": source,
            "installed_in_host": in_host,
            "installed_in_sandbox_image": in_sandbox,
        }

    for rel_path, raw in file_map.items():
        low = rel_path.lower()
        if low in {"requirements.txt", "scripts/requirements.txt"}:
            text = raw.decode("utf-8", errors="replace")
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith(("#", "-r", "--", "-e", "git+", "http://", "https://")):
                    continue
                m = _REQ_LINE_RE.match(stripped)
                if m:
                    _add_dep(m.group(1), specifier=m.group(2) or "", source="requirements.txt")
        elif low in {"y-point.yaml", "y-point.yml"}:
            try:
                loaded = yaml.safe_load(raw.decode("utf-8", errors="replace"))
                if isinstance(loaded, dict) and isinstance(loaded.get("dependencies"), list):
                    for dep in loaded["dependencies"]:
                        m = _REQ_LINE_RE.match(str(dep or "").strip())
                        if m:
                            _add_dep(m.group(1), specifier=m.group(2) or "", source="y-point.yaml")
            except Exception:
                pass

    for rel_path, raw in file_map.items():
        low = rel_path.lower()
        if not (low.startswith("scripts/") and low.endswith(".py")):
            continue
        try:
            tree = ast.parse(raw.decode("utf-8", errors="replace"), filename=rel_path)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            mod_roots: list[str] = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = (alias.name or "").split(".", 1)[0].strip()
                    if root_mod:
                        mod_roots.append(root_mod)
            elif isinstance(node, ast.ImportFrom):
                if getattr(node, "level", 0) and node.level > 0:
                    continue
                root_mod = (node.module or "").split(".", 1)[0].strip()
                if root_mod:
                    mod_roots.append(root_mod)
            for root_mod in mod_roots:
                low_mod = root_mod.lower()
                if root_mod in stdlib_names or low_mod in stdlib_names or low_mod in local_script_stems:
                    continue
                pypi_name = _IMPORT_TO_PYPI.get(low_mod, root_mod)
                _add_dep(pypi_name, source="script_import", import_hint=root_mod)

    items = sorted(discovered.values(), key=lambda x: x["package"])
    missing_host = [x["package"] for x in items if not x["installed_in_host"]]
    missing_sandbox = [x["package"] for x in items if not x["installed_in_sandbox_image"]]
    conf = get_config()
    sandbox_mode = (conf.SCRIPT_SANDBOX_MODE or "subprocess").strip().lower()
    default_image = (conf.OPENSANDBOX_DEFAULT_IMAGE or "python:3.12-slim").strip()
    recommend_prebuilt = bool(items and sandbox_mode == "opensandbox" and default_image == "python:3.12-slim")

    return {
        "items": items,
        "missing_in_host": missing_host,
        "missing_in_sandbox_image": missing_sandbox,
        "sandbox_mode": sandbox_mode,
        "opensandbox_default_image": default_image,
        "recommend_switch_to_prebuilt_image": recommend_prebuilt,
    }


async def preview_skill_package(
    db: AsyncSession,
    *,
    entries: dict[str, bytes],
    root_hint: str,
) -> dict[str, Any]:
    """预解析技能包元信息、目录清单、第三方依赖健康度与冲突状态（不写盘、不入库）。"""
    parsed = _parse_package_entries(entries, root_hint)
    code = parsed["metadata"]["code"]
    existing = (
        await db.execute(
            select(SkillDefinition).where(SkillDefinition.code == code, SkillDefinition.is_deleted == 0)
        )
    ).scalars().first()
    dependencies = analyze_skill_dependencies(entries=parsed["entries"])
    return {
        "metadata": parsed["metadata"],
        "manifest": parsed["manifest"],
        "summary": parsed["summary"],
        "has_scripts": parsed["summary"]["scripts"] > 0,
        "dependencies": dependencies,
        "conflict_exists": existing is not None,
        "existing_skill_uid": existing.skill_uid if existing else None,
        "existing_skill_name": existing.name if existing else None,
    }


def _safe_version_dir_name(version: str) -> str:
    cleaned = _VERSION_SAFE_RE.sub("_", (version or "1.0.0").strip()).strip("._-")
    return cleaned[:32] or "1.0.0"


def resolve_skill_package_dir(package_uri: str | None) -> Path | None:
    """安全解析技能包落盘目录，严防路径穿越出 storage/skills。"""
    if not package_uri:
        return None
    root = _SKILL_STORAGE_ROOT.resolve()
    target = (root / package_uri).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target if target.is_dir() else None


async def import_skill_package(
    db: AsyncSession,
    *,
    owner_id: int,
    entries: dict[str, bytes],
    root_hint: str,
    on_conflict: str = "fail",
    code_override: str | None = None,
    name_override: str | None = None,
    allow_auto_match: bool = True,
    scripts_require_approval: bool = True,
    is_shared: bool = False,
    actor: Admin | None = None,
) -> SkillDefinition:
    """将标准技能包安全落盘并创建/覆盖 SkillDefinition 记录。"""
    resolved_owner_id = resolve_resource_owner_id(actor, owner_id, is_shared)
    parsed = _parse_package_entries(entries, root_hint)
    meta = dict(parsed["metadata"])
    if code_override and code_override.strip():
        meta["code"] = _slugify_code(code_override)
    if name_override and name_override.strip():
        meta["name"] = name_override.strip()[:128]

    code = meta["code"]
    existing = (
        await db.execute(
            select(SkillDefinition).where(SkillDefinition.code == code, SkillDefinition.is_deleted == 0)
        )
    ).scalars().first()

    conflict_mode = (on_conflict or "fail").strip().lower()
    if existing and conflict_mode != "overwrite":
        raise CustomException(
            status_code=409,
            detail=f"技能编码 {code} 已存在，请选择「覆盖更新」或修改编码后再导入",
            custom_code=10003,
        )
    if existing:
        assert_owner_or_admin(actor, existing.owner_id, resource_name="技能")

    skill_uid = existing.skill_uid if existing else f"skl_{shortuuid.uuid()[:16]}"
    safe_ver = _safe_version_dir_name(meta["version"])
    rel_pkg_uri = f"{skill_uid}/{safe_ver}"

    root = _SKILL_STORAGE_ROOT.resolve()
    target_dir = (root / rel_pkg_uri).resolve()
    try:
        target_dir.relative_to(root)
    except ValueError as exc:
        raise CustomException(status_code=400, detail="非法的技能包存储路径", custom_code=10005) from exc

    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    for rel_path, raw_bytes in parsed["entries"].items():
        file_dest = (target_dir / rel_path).resolve()
        try:
            file_dest.relative_to(target_dir)
        except ValueError as exc:
            raise CustomException(status_code=400, detail=f"非法包内路径: {rel_path}", custom_code=10005) from exc
        file_dest.parent.mkdir(parents=True, exist_ok=True)
        file_dest.write_bytes(raw_bytes)

    if existing:
        existing.name = meta["name"]
        existing.description = meta["description"]
        existing.version = meta["version"]
        existing.tags_json = meta["tags_json"]
        existing.instructions_markdown = parsed["instructions_markdown"]
        existing.package_uri = rel_pkg_uri
        existing.package_manifest_json = parsed["manifest"]
        existing.allow_auto_match = bool(allow_auto_match)
        existing.scripts_require_approval = bool(scripts_require_approval)
        existing.is_enabled = True
        if is_shared:
            require_platform_admin(actor, action_desc="设置技能为团队共享")
            existing.owner_id = None
        item = existing
    else:
        item = SkillDefinition(
            skill_uid=skill_uid,
            code=code,
            name=meta["name"],
            description=meta["description"],
            version=meta["version"],
            state=SkillState.ACTIVE,
            allow_auto_match=bool(allow_auto_match),
            is_enabled=True,
            instructions_markdown=parsed["instructions_markdown"],
            package_uri=rel_pkg_uri,
            package_manifest_json=parsed["manifest"],
            scripts_require_approval=bool(scripts_require_approval),
            tags_json=meta["tags_json"],
            owner_id=resolved_owner_id,
        )
        db.add(item)

    await db.commit()
    await db.refresh(item)
    return item


def _resolve_package_file_on_disk(package_uri: str | None, rel_path: str) -> tuple[str, Path]:
    """将包内相对路径安全解析为磁盘文件对象。"""
    pkg_dir = resolve_skill_package_dir(package_uri)
    if not pkg_dir:
        raise CustomException(status_code=404, detail="当前技能不包含已落盘的技能包文件", custom_code=10002)
    clean_rel = _normalize_rel_path(rel_path)
    if not clean_rel:
        raise CustomException(status_code=400, detail="文件路径不合法", custom_code=10005)
    target = (pkg_dir / clean_rel).resolve()
    try:
        target.relative_to(pkg_dir)
    except ValueError as exc:
        raise CustomException(status_code=400, detail="禁止访问技能包目录之外的文件", custom_code=10005) from exc
    if not target.is_file():
        raise CustomException(status_code=404, detail=f"技能包内未找到文件: {clean_rel}", custom_code=10002)
    return clean_rel, target


def read_skill_package_file(
    package_uri: str | None,
    manifest: list[dict[str, Any]] | None,
    rel_path: str,
) -> dict[str, Any]:
    """读取技能包内指定文件的内容（文本截断至 64 KB；二进制返回元信息提示下载）。"""
    clean_rel, target = _resolve_package_file_on_disk(package_uri, rel_path)
    raw = target.read_bytes()
    meta_by_path = {str(m.get("path")): m for m in (manifest or []) if isinstance(m, dict)}
    meta = meta_by_path.get(clean_rel) or {}
    is_text = _is_text_file(clean_rel, raw)
    mime_type = str(meta.get("mime_type") or mimetypes.guess_type(clean_rel)[0] or ("text/plain" if is_text else "application/octet-stream"))
    category = str(meta.get("category") or classify_skill_path(clean_rel))

    if not is_text:
        return {
            "path": clean_rel,
            "category": category,
            "mime_type": mime_type,
            "size_bytes": len(raw),
            "is_binary": True,
            "truncated": False,
            "content": "",
        }

    truncated = len(raw) > _MAX_TEXT_PREVIEW_BYTES
    content = raw[:_MAX_TEXT_PREVIEW_BYTES].decode("utf-8", errors="replace")
    return {
        "path": clean_rel,
        "category": category,
        "mime_type": mime_type,
        "size_bytes": len(raw),
        "is_binary": False,
        "truncated": truncated,
        "content": content,
    }


def read_skill_package_file_bytes(package_uri: str | None, rel_path: str) -> tuple[str, str, bytes]:
    """读取技能包内指定文件的原始字节（用于二进制模板下载）。"""
    clean_rel, target = _resolve_package_file_on_disk(package_uri, rel_path)
    mime_type = mimetypes.guess_type(clean_rel)[0] or "application/octet-stream"
    return Path(clean_rel).name, mime_type, target.read_bytes()


def build_standard_skill_md(item: SkillDefinition) -> str:
    """按业界 Agent Skills 标准合成带 YAML Frontmatter 的 SKILL.md 内容。"""
    fm: dict[str, Any] = {
        "name": item.name,
        "code": item.code,
        "description": item.description or "",
        "version": item.version or "1.0.0",
    }
    if item.tags_json:
        fm["tags"] = list(item.tags_json)
    yaml_text = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False).strip()
    body = (item.instructions_markdown or "").strip()
    return f"---\n{yaml_text}\n---\n\n{body}\n"


def _build_manifest_entry(rel_path: str, raw: bytes) -> dict[str, Any]:
    mime_type, _ = mimetypes.guess_type(rel_path)
    return {
        "path": rel_path,
        "category": classify_skill_path(rel_path),
        "size_bytes": len(raw),
        "mime_type": mime_type or ("text/plain" if _is_text_file(rel_path, raw) else "application/octet-stream"),
        "is_binary": not _is_text_file(rel_path, raw),
        "sha256": hashlib.sha256(raw).hexdigest()[:16],
    }


def sync_skill_md_to_package_disk(item: SkillDefinition) -> None:
    """当 DB 中的技能指令或元数据更新时，同步覆写已落盘技能包根目录的 SKILL.md 与文件清单。"""
    pkg_dir = resolve_skill_package_dir(item.package_uri)
    if not pkg_dir:
        return
    raw_md = build_standard_skill_md(item).encode("utf-8")
    (pkg_dir / "SKILL.md").write_bytes(raw_md)
    manifest = [m for m in (item.package_manifest_json or []) if isinstance(m, dict) and str(m.get("path") or "").lower() != "skill.md"]
    manifest.append(_build_manifest_entry("SKILL.md", raw_md))
    manifest.sort(key=lambda m: str(m.get("path") or ""))
    item.package_manifest_json = manifest


async def update_skill_package_file(
    db: AsyncSession,
    skill_uid: str,
    rel_path: str,
    content: str,
    *,
    actor: Admin,
) -> dict[str, Any]:
    """在线编辑并保存技能包内的文本文件（带权限、路径穿越与 Python 语法校验，编辑 SKILL.md 时反向同步 DB）。"""
    item = (
        await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid == skill_uid, SkillDefinition.is_deleted == 0))
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="技能不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="技能")

    pkg_dir = resolve_skill_package_dir(item.package_uri)
    if not pkg_dir:
        raise CustomException(status_code=404, detail="当前技能不包含已落盘的技能包文件", custom_code=10002)

    clean_rel = _normalize_rel_path(rel_path)
    if not clean_rel:
        raise CustomException(status_code=400, detail="文件路径不合法", custom_code=10005)
    if clean_rel.lower() == "skill.md":
        clean_rel = "SKILL.md"
    if not _is_text_file(clean_rel):
        raise CustomException(status_code=400, detail=f"仅支持在线编辑文本文件：{clean_rel}", custom_code=10005)

    raw_bytes = content.encode("utf-8")
    if len(raw_bytes) > _MAX_TEXT_EDIT_BYTES:
        raise CustomException(status_code=400, detail="在线编辑文本文件不能超过 128 KB", custom_code=10005)

    if clean_rel.lower().endswith(".py"):
        try:
            ast.parse(content, filename=clean_rel)
        except SyntaxError as exc:
            raise CustomException(
                status_code=400,
                detail=f"Python 语法校验未通过（第 {exc.lineno or '?'} 行）：{exc.msg}",
                custom_code=10005,
            ) from exc

    target = (pkg_dir / clean_rel).resolve()
    try:
        target.relative_to(pkg_dir)
    except ValueError as exc:
        raise CustomException(status_code=400, detail="禁止写入技能包目录之外的文件", custom_code=10005) from exc

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw_bytes)

    manifest = [m for m in (item.package_manifest_json or []) if isinstance(m, dict) and str(m.get("path") or "") != clean_rel]
    manifest.append(_build_manifest_entry(clean_rel, raw_bytes))
    manifest.sort(key=lambda m: str(m.get("path") or ""))
    item.package_manifest_json = manifest

    if clean_rel == "SKILL.md":
        fm, body = parse_skill_markdown(content)
        item.instructions_markdown = body
        if isinstance(fm.get("description"), str) and fm["description"].strip():
            item.description = fm["description"].strip()[:512]
        if isinstance(fm.get("version"), str) and fm["version"].strip():
            item.version = fm["version"].strip()[:32]
        raw_tags = fm.get("tags")
        if isinstance(raw_tags, list):
            item.tags_json = [str(t).strip() for t in raw_tags if str(t).strip()][:20]

    await db.commit()
    await db.refresh(item)
    file_info = read_skill_package_file(item.package_uri, item.package_manifest_json, clean_rel)
    return {
        "file": file_info,
        "manifest": list(item.package_manifest_json or []),
        "summary": summarize_package_manifest(item.package_manifest_json),
        "dependencies": analyze_skill_dependencies(package_uri=item.package_uri),
    }


def _build_skill_zip_bytes_sync(root_folder: str, skill_md_bytes: bytes, pkg_dir: Path | None) -> bytes:
    """在工作线程中打包技能 .zip 二进制内容，避免大技能包阻塞事件循环。"""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{root_folder}/SKILL.md", skill_md_bytes)
        if pkg_dir:
            for file_path in sorted(pkg_dir.rglob("*")):
                if not file_path.is_file():
                    continue
                rel = file_path.relative_to(pkg_dir).as_posix()
                if rel.lower() == "skill.md":
                    continue
                zf.write(file_path, arcname=f"{root_folder}/{rel}")
    return buf.getvalue()


async def export_skill_package_zip(db: AsyncSession, skill_uid: str, *, actor: Admin | None = None) -> tuple[str, bytes]:
    """按业界标准目录结构导出技能为 .zip 压缩包（纯 Markdown 技能也会自动生成标准 SKILL.md）。"""
    item = (
        await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid == skill_uid, SkillDefinition.is_deleted == 0))
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="技能不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="技能", allow_shared_none=True)

    root_folder = _slugify_code(item.code)
    skill_md_bytes = build_standard_skill_md(item).encode("utf-8")
    pkg_dir = resolve_skill_package_dir(item.package_uri)
    zip_bytes = await asyncio.to_thread(_build_skill_zip_bytes_sync, root_folder, skill_md_bytes, pkg_dir)

    safe_ver = _safe_version_dir_name(item.version or "1.0.0")
    filename = f"{root_folder}-{safe_ver}.zip"
    return filename, zip_bytes


def load_skill_ypoint_config(package_uri: str | None) -> dict[str, Any]:
    """读取技能包根目录可选的 y-point.yaml 声明（templates -> schema 映射与 scripts 入参 Schema）。"""
    pkg_dir = resolve_skill_package_dir(package_uri)
    if not pkg_dir:
        return {"templates": {}, "scripts": {}}
    for candidate in ("y-point.yaml", "y-point.yml"):
        cfg_file = pkg_dir / candidate
        if cfg_file.is_file():
            try:
                loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return {
                        "templates": loaded.get("templates") if isinstance(loaded.get("templates"), dict) else {},
                        "scripts": loaded.get("scripts") if isinstance(loaded.get("scripts"), dict) else {},
                    }
            except Exception:
                return {"templates": {}, "scripts": {}}
    return {"templates": {}, "scripts": {}}


def render_skill_docx_template(
    *,
    package_uri: str | None,
    template_path: str,
    fields: dict[str, Any],
) -> bytes:
    """使用 docxtpl 将结构化字段渲染进技能包内的 .docx Word 模板（若 y-point.yaml 配有 JSON Schema 则先校验）。"""
    clean_rel, target = _resolve_package_file_on_disk(package_uri, template_path)
    if not clean_rel.lower().endswith(".docx"):
        raise CustomException(status_code=400, detail=f"仅支持渲染 .docx 模板文件: {clean_rel}", custom_code=10005)
    if not isinstance(fields, dict):
        raise CustomException(status_code=400, detail="模板渲染字段 fields 必须为 JSON 对象", custom_code=10005)

    ypoint_cfg = load_skill_ypoint_config(package_uri)
    templates_map = ypoint_cfg.get("templates") or {}
    schema_rel = templates_map.get(clean_rel)
    if isinstance(schema_rel, str) and schema_rel.strip():
        _, schema_file = _resolve_package_file_on_disk(package_uri, schema_rel)
        try:
            import jsonschema

            schema_obj = json.loads(schema_file.read_text(encoding="utf-8"))
            jsonschema.validate(instance=fields, schema=schema_obj)
        except ImportError:
            pass
        except Exception as exc:
            msg = getattr(exc, "message", str(exc))
            raise CustomException(status_code=400, detail=f"模板字段未通过 Schema 校验（{schema_rel}）：{msg[:260]}", custom_code=10005) from exc

    try:
        from docxtpl import DocxTemplate
        from jinja2.sandbox import ImmutableSandboxedEnvironment, SecurityError
    except ImportError as exc:
        raise CustomException(status_code=500, detail="服务端未安装 docxtpl，无法渲染 Word 模板", custom_code=10005) from exc

    try:
        tpl = DocxTemplate(str(target))
        sandbox_env = ImmutableSandboxedEnvironment()
        tpl.render(fields, jinja_env=sandbox_env)
        out_buf = BytesIO()
        tpl.save(out_buf)
        return out_buf.getvalue()
    except SecurityError as exc:
        raise CustomException(
            status_code=400,
            detail=f"Word 模板包含不安全表达式，已拦截渲染：{str(exc)[:180]}",
            custom_code=10005,
        ) from exc
    except Exception as exc:
        raise CustomException(status_code=500, detail=f"渲染 Word 模板失败（{type(exc).__name__}）：{str(exc)[:240]}", custom_code=10005) from exc

