# @Time    : 2026-12-22 22:18:00
# @Author  : yangyuexiong
# @File    : code_interpreter_toolset.py

from collections.abc import Awaitable, Callable
import importlib.util
import json
from typing import Any

from app.core.config import get_config
from app.core.enums import ToolExecutionType
from app.runtime.harness.external_toolsets import build_script_input_files
from app.runtime.harness.script_executor import execute_script_tool, resolve_session_sandbox_workdir

_PROBE_PACKAGES: tuple[tuple[str, str], ...] = (
    ("pandas", "pandas"),
    ("numpy", "numpy"),
    ("openpyxl", "openpyxl"),
    ("matplotlib", "matplotlib"),
    ("PIL", "pillow"),
    ("tabulate", "tabulate"),
    ("docx", "python-docx"),
    ("docxtpl", "docxtpl"),
    ("fitz", "pymupdf"),
    ("pypdf", "pypdf"),
    ("yaml", "pyyaml"),
)

_PREBUILT_IMAGE_PACKAGES: list[str] = [
    "pandas",
    "numpy",
    "openpyxl",
    "matplotlib",
    "pillow",
    "tabulate",
    "python-docx",
    "docxtpl",
    "pypdf",
    "pyyaml",
]

_STDLIB_HIGHLIGHTS: list[str] = ["csv", "json", "sqlite3", "statistics", "math", "decimal", "re", "datetime"]


def _probe_host_packages() -> list[str]:
    """探测当前宿主机 Python 运行环境中真实可用的数据分析与文档第三方库。"""
    found: list[str] = []
    for import_name, display_name in _PROBE_PACKAGES:
        try:
            if importlib.util.find_spec(import_name) is not None:
                found.append(display_name)
        except Exception:
            continue
    return found


def get_code_interpreter_status() -> dict[str, Any]:
    """返回内置 Python 代码解释器的启用态、沙箱模式与当前环境真实可用的科学计算/报表库清单。"""
    conf = get_config()
    sandbox_mode = (conf.SCRIPT_SANDBOX_MODE or "subprocess").strip().lower()
    default_image = (conf.OPENSANDBOX_DEFAULT_IMAGE or "python:3.12-slim").strip()
    if sandbox_mode == "opensandbox":
        if "yp-sandbox-py" in default_image:
            available = list(_PREBUILT_IMAGE_PACKAGES)
        else:
            available = []
    else:
        available = _probe_host_packages()

    avail_set = set(available)
    return {
        "enabled": bool(conf.CODE_INTERPRETER_ENABLED),
        "require_approval": bool(conf.CODE_INTERPRETER_REQUIRE_APPROVAL),
        "default_timeout_seconds": max(5, int(conf.CODE_INTERPRETER_DEFAULT_TIMEOUT_SECONDS or 60)),
        "sandbox_mode": sandbox_mode,
        "default_image": default_image if sandbox_mode == "opensandbox" else None,
        "available_packages": available,
        "stdlib_highlights": list(_STDLIB_HIGHLIGHTS),
        "has_pandas": "pandas" in avail_set,
        "has_openpyxl": "openpyxl" in avail_set,
        "has_matplotlib": "matplotlib" in avail_set,
    }


def build_code_interpreter_runner_script(user_code: str) -> str:
    """将用户/模型编写的 Python 分析代码包装进保留精确行号的沙箱执行引导脚本。"""
    encoded_code = json.dumps(user_code, ensure_ascii=False)
    return f"""# -*- coding: utf-8 -*-
import os as _yp_os
import pathlib as _yp_pathlib
import shutil as _yp_shutil
import sys as _yp_sys

_yp_os.environ.setdefault("MPLBACKEND", "Agg")

_YP_UPLOADS_DIR = _yp_pathlib.Path(_yp_os.environ.get("YP_UPLOADS_DIR", ".")).resolve()
_YP_WORK_DIR = _yp_pathlib.Path(_yp_os.environ.get("YP_WORK_DIR", ".")).resolve()
_YP_OUTPUT_DIR = _yp_pathlib.Path(_yp_os.environ.get("YP_OUTPUT_DIR", ".")).resolve()
_YP_WORK_DIR.mkdir(parents=True, exist_ok=True)
_YP_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
_yp_os.chdir(_YP_WORK_DIR)

_YP_DELIVERABLE_EXTS = {{
    ".xlsx", ".docx", ".pptx", ".pdf", ".csv", ".tsv",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".html", ".htm",
}}
_YP_IMAGE_EXTS = {{".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}}


def _yp_snapshot_work_deliverables():
    snap = {{}}
    for fp in _YP_WORK_DIR.rglob("*"):
        if not fp.is_file() or fp.is_symlink():
            continue
        rel = fp.relative_to(_YP_WORK_DIR)
        if any(part in {{"__pycache__", "_tmp"}} or part.startswith(".") for part in rel.parts):
            continue
        if fp.suffix.lower() not in _YP_DELIVERABLE_EXTS:
            continue
        try:
            st = fp.stat()
            snap[fp.resolve()] = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
    return snap


def _yp_configure_matplotlib():
    try:
        import matplotlib as _mpl

        _mpl.use("Agg", force=True)
        from matplotlib import font_manager as _fm

        preferred = [
            "PingFang SC", "Hiragino Sans GB", "Heiti TC", "STHeiti",
            "WenQuanYi Zen Hei", "Noto Sans CJK SC", "Noto Sans SC",
            "Source Han Sans SC", "Microsoft YaHei", "SimHei", "Arial Unicode MS",
        ]
        installed = {{f.name for f in _fm.fontManager.ttflist}}
        chosen = [name for name in preferred if name in installed]
        chosen.append("DejaVu Sans")
        _mpl.rcParams["font.sans-serif"] = chosen
        _mpl.rcParams["axes.unicode_minus"] = False
    except Exception:
        pass


def _yp_list_uploaded_files():
    if not _YP_UPLOADS_DIR.is_dir():
        return []
    return sorted(p.name for p in _YP_UPLOADS_DIR.iterdir() if p.is_file())


def _yp_upload_path(filename: str):
    target = _YP_UPLOADS_DIR / filename
    if target.is_file():
        return target
    low = filename.lower()
    if _YP_UPLOADS_DIR.is_dir():
        for p in _YP_UPLOADS_DIR.iterdir():
            if p.is_file() and p.name.lower() == low:
                return p
    return target


def _yp_output_path(filename: str):
    return _YP_OUTPUT_DIR / filename


_yp_pre_work = _yp_snapshot_work_deliverables()
_yp_configure_matplotlib()

_YP_USER_CODE = {encoded_code}
_yp_ns = {{
    "__name__": "__main__",
    "__file__": "<code_interpreter>",
    "UPLOADS_DIR": _YP_UPLOADS_DIR,
    "WORK_DIR": _YP_WORK_DIR,
    "OUTPUT_DIR": _YP_OUTPUT_DIR,
    "list_uploaded_files": _yp_list_uploaded_files,
    "upload_path": _yp_upload_path,
    "output_path": _yp_output_path,
}}

_yp_ok = False
try:
    exec(compile(_YP_USER_CODE, "<code_interpreter>", "exec"), _yp_ns)
    _yp_ok = True
finally:
    if _yp_ok:
        # 自动抢救忘记调用 plt.savefig() 的 matplotlib 活跃画布
        try:
            _plt = _yp_sys.modules.get("matplotlib.pyplot")
            if _plt is not None:
                _fignums = list(_plt.get_fignums())
                if _fignums:
                    _has_img_out = any(
                        p.is_file() and p.suffix.lower() in _YP_IMAGE_EXTS
                        for p in _YP_OUTPUT_DIR.rglob("*")
                    )
                    if not _has_img_out:
                        for _idx, _fnum in enumerate(_fignums[:6], start=1):
                            _fig = _plt.figure(_fnum)
                            _fig.savefig(_YP_OUTPUT_DIR / f"chart_{{_idx}}.png", dpi=160, bbox_inches="tight")
                    _plt.close("all")
        except Exception:
            pass
        # 将直接写入 WORK_DIR 的新增/更新交付文件同步镜像到 OUTPUT_DIR，兼容 subprocess 与 OpenSandbox 双引擎收集
        try:
            _post_work = _yp_snapshot_work_deliverables()
            for _fp, _sig in _post_work.items():
                if _yp_pre_work.get(_fp) == _sig:
                    continue
                _dst = _YP_OUTPUT_DIR / _fp.name
                if not _dst.exists():
                    _yp_shutil.copy2(_fp, _dst)
        except Exception:
            pass
"""


async def execute_python_analysis(
    *,
    code: str,
    description: str = "",
    workspace_files: dict[str, str] | None = None,
    timeout_seconds: int | None = None,
    session_uid: str | None = None,
    owner_id: int | None = None,
    session_attachments: list[Any] | None = None,
    on_script_output_files: Callable[[list[dict[str, Any]], dict[str, Any]], Awaitable[list[dict[str, Any]]]] | None = None,
    bypass_quota: bool = False,
    record_audit: bool = True,
) -> dict[str, Any]:
    """在受治理的隔离沙箱中执行内置 Python 数据分析代码，并自动挂载会话附件与回收交付产物。"""
    conf = get_config()
    if not conf.CODE_INTERPRETER_ENABLED:
        return {"ok": False, "error": "服务端已禁用内置 Python 代码解释器"}

    clean_code = str(code or "").strip()
    if not clean_code:
        return {"ok": False, "error": "Python 代码内容不能为空"}

    default_to = max(5, int(conf.CODE_INTERPRETER_DEFAULT_TIMEOUT_SECONDS or 60))
    max_to = max(10, int(conf.SANDBOX_MAX_TIMEOUT_SECONDS or 120))
    eff_timeout = max(5, min(int(timeout_seconds or default_to), max_to))

    input_files_payload = build_script_input_files(session_attachments)
    uploaded_names = [str(f.get("filename") or "") for f in input_files_payload if f.get("filename")]
    wrapped_script = build_code_interpreter_runner_script(clean_code)
    clean_desc = (description or "").strip()[:120]

    res = await execute_script_tool(
        execution_type=ToolExecutionType.PYTHON_SCRIPT,
        script_content=wrapped_script,
        arguments={"description": clean_desc} if clean_desc else {},
        timeout_seconds=eff_timeout,
        input_files=input_files_payload,
        work_dir=resolve_session_sandbox_workdir(session_uid),
        workspace_files=workspace_files,
        owner_id=owner_id,
        source_type="code_interpreter",
        target_name=clean_desc or "run_python_analysis",
        bypass_quota=bypass_quota,
        record_audit=record_audit,
    )

    persisted_artifacts: list[dict[str, Any]] = []
    if res.ok and res.output_files and on_script_output_files is not None:
        persisted_artifacts = await on_script_output_files(
            res.output_files,
            {
                "source_type": "code_interpreter",
                "description": clean_desc or "Python 数据分析",
            },
        )

    return {
        "ok": res.ok,
        "description": clean_desc or "Python 数据分析",
        "sandbox_mode": res.sandbox_mode,
        "exit_code": res.exit_code,
        "duration_ms": res.duration_ms,
        "timed_out": res.timed_out,
        "uploaded_files": uploaded_names,
        "generated_files": [str(f.get("name") or "") for f in (res.output_files or []) if f.get("name")],
        "stdout": res.stdout,
        "stderr": res.stderr,
        "error": res.error_message,
        **({"artifacts": persisted_artifacts} if persisted_artifacts else {}),
    }
