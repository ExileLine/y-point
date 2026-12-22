# @Time    : 2026-12-10 16:08:00
# @Author  : yangyuexiong
# @File    : artifact_toolset.py

import csv
import hashlib
from io import BytesIO, StringIO
from pathlib import Path
import re
from typing import Any

import shortuuid
from sqlalchemy import select

from app.core.enums import ArtifactKind, ArtifactState, ArtifactStorageType
from app.db.session import AsyncSessionLocal
from app.models.runs.run_artifact import RunArtifact
from app.runtime.events import ag_ui_mapper
from app.runtime.events.event_bus import run_event_bus

XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_ARTIFACT_MIME_BY_EXT: dict[str, str] = {
    ".xlsx": XLSX_MIME_TYPE,
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".pdf": "application/pdf",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".html": "text/html",
    ".htm": "text/html",
    ".json": "application/json",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".py": "text/x-python",
    ".zip": "application/zip",
}

_SHEET_INVALID_CHARS_RE = re.compile(r"[\\/*?:\[\]]")

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_ARTIFACT_STORAGE_ROOT = _PROJECT_ROOT / "storage" / "artifacts"


def resolve_artifact_file_path(storage_uri: str | None) -> Path | None:
    """安全解析落盘二进制产物的本地路径，严防路径穿越。"""
    if not storage_uri:
        return None
    root = _ARTIFACT_STORAGE_ROOT.resolve()
    target = (root / storage_uri).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target if target.is_file() else None


def _serialize_artifact(row: RunArtifact) -> dict[str, Any]:
    """序列化产物元数据用于 AG-UI 状态同步。"""
    return {
        "artifact_uid": row.artifact_uid,
        "run_uid": row.run_uid,
        "root_run_uid": row.root_run_uid,
        "message_uid": row.message_uid,
        "name": row.name,
        "kind": row.kind,
        "mime_type": row.mime_type,
        "size_bytes": row.size_bytes,
        "state": row.state,
    }


async def create_run_artifact(
    *,
    session_uid: str,
    root_run_uid: str,
    run_uid: str,
    name: str,
    content_text: str,
    kind: ArtifactKind = ArtifactKind.MARKDOWN,
    mime_type: str = "text/markdown",
    message_uid: str | None = None,
    tool_invocation_uid: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """创建运行产物并向 AG-UI 共享状态同步产物列表。"""
    raw_bytes = content_text.encode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    artifact_uid = f"art_{shortuuid.uuid()[:14]}"

    async with AsyncSessionLocal() as db:
        row = RunArtifact(
            artifact_uid=artifact_uid,
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            message_uid=message_uid,
            tool_invocation_uid=tool_invocation_uid,
            name=name,
            kind=kind.value,
            mime_type=mime_type,
            storage_type=ArtifactStorageType.INLINE_DB,
            content_text=content_text,
            size_bytes=len(raw_bytes),
            sha256=digest,
            state=ArtifactState.READY,
            metadata_json=metadata or {},
        )
        db.add(row)
        await db.commit()
        rows = (
            await db.execute(
                select(RunArtifact)
                .where(RunArtifact.root_run_uid == root_run_uid, RunArtifact.is_deleted == 0)
                .order_by(RunArtifact.id.asc())
            )
        ).scalars().all()

    artifacts = [_serialize_artifact(r) for r in rows]
    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        payload=ag_ui_mapper.state_delta(
            [
                {
                    "op": "add",
                    "path": "/artifacts",
                    "value": artifacts,
                },
            ]
        ),
    )
    return _serialize_artifact(row)


async def create_binary_run_artifact(
    *,
    session_uid: str,
    root_run_uid: str,
    run_uid: str,
    name: str,
    raw_bytes: bytes,
    kind: ArtifactKind = ArtifactKind.FILE,
    mime_type: str = "application/octet-stream",
    message_uid: str | None = None,
    tool_invocation_uid: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """将二进制产物（如渲染后的 .docx）落盘至 storage/artifacts 并同步至 AG-UI 产物列表。"""
    digest = hashlib.sha256(raw_bytes).hexdigest()
    artifact_uid = f"art_{shortuuid.uuid()[:14]}"
    ext = Path(name or "").suffix.lower()
    if not ext or len(ext) > 12 or not ext.startswith("."):
        ext = ".bin"
    rel_filename = f"{artifact_uid}{ext}"

    _ARTIFACT_STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
    disk_path = (_ARTIFACT_STORAGE_ROOT / rel_filename).resolve()
    disk_path.write_bytes(raw_bytes)

    async with AsyncSessionLocal() as db:
        row = RunArtifact(
            artifact_uid=artifact_uid,
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            message_uid=message_uid,
            tool_invocation_uid=tool_invocation_uid,
            name=name,
            kind=kind.value,
            mime_type=mime_type,
            storage_type=ArtifactStorageType.LOCAL_FS,
            content_text=None,
            storage_uri=rel_filename,
            size_bytes=len(raw_bytes),
            sha256=digest,
            state=ArtifactState.READY,
            metadata_json=metadata or {},
        )
        db.add(row)
        await db.commit()
        rows = (
            await db.execute(
                select(RunArtifact)
                .where(RunArtifact.root_run_uid == root_run_uid, RunArtifact.is_deleted == 0)
                .order_by(RunArtifact.id.asc())
            )
        ).scalars().all()

    artifacts = [_serialize_artifact(r) for r in rows]
    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        payload=ag_ui_mapper.state_delta(
            [
                {
                    "op": "add",
                    "path": "/artifacts",
                    "value": artifacts,
                },
            ]
        ),
    )
    return _serialize_artifact(row)


def guess_artifact_mime_type(filename: str) -> str:
    """根据文件名后缀推断产物 MIME 类型。"""
    ext = Path(str(filename or "").strip()).suffix.lower()
    return _ARTIFACT_MIME_BY_EXT.get(ext, "application/octet-stream")


def sanitize_excel_sheet_name(name: str, fallback: str = "Sheet1") -> str:
    """清洗工作表名称，符合 Excel 不超过 31 字符且不含非法字符的约束。"""
    cleaned = _SHEET_INVALID_CHARS_RE.sub("_", str(name or "")).strip().strip("'")
    if not cleaned:
        cleaned = fallback
    return cleaned[:31]


def _normalize_excel_cell(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    import json

    return json.dumps(value, ensure_ascii=False, default=str)


def _display_char_width(text: str) -> int:
    width = 0
    for ch in text:
        width += 2 if ord(ch) > 127 else 1
    return width


def build_xlsx_bytes(sheets: list[dict[str, Any]]) -> tuple[bytes, int, int]:
    """根据结构化工作表定义使用 openpyxl 构建真实 OOXML .xlsx 字节流，返回 (bytes, sheet_count, total_rows)。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    if not sheets:
        raise ValueError("至少需要提供 1 个工作表（sheets）")

    wb = Workbook()
    default_ws = wb.active
    wb.remove(default_ws)

    used_names: set[str] = set()
    total_rows = 0
    header_font = Font(bold=True, color="1E293B")
    header_fill = PatternFill(fill_type="solid", start_color="EEF2FF", end_color="EEF2FF")
    header_align = Alignment(vertical="center")

    for idx, raw_sheet in enumerate(sheets, start=1):
        if not isinstance(raw_sheet, dict):
            raise ValueError(f"第 {idx} 个工作表配置必须是对象")

        base_name = sanitize_excel_sheet_name(str(raw_sheet.get("name") or f"Sheet{idx}"), fallback=f"Sheet{idx}")
        sheet_name = base_name
        suffix_idx = 2
        while sheet_name.lower() in used_names:
            suffix_str = f"_{suffix_idx}"
            sheet_name = f"{base_name[: 31 - len(suffix_str)]}{suffix_str}"
            suffix_idx += 1
        used_names.add(sheet_name.lower())

        ws = wb.create_sheet(title=sheet_name)
        raw_headers = raw_sheet.get("headers")
        raw_rows = raw_sheet.get("rows")
        rows_list = list(raw_rows) if isinstance(raw_rows, (list, tuple)) else []

        headers: list[str] | None = None
        if isinstance(raw_headers, (list, tuple)) and len(raw_headers) > 0:
            headers = [str(h) for h in raw_headers]
        elif rows_list and all(isinstance(r, dict) for r in rows_list):
            derived_keys: list[str] = []
            seen_keys: set[str] = set()
            for r in rows_list:
                for k in r.keys():
                    sk = str(k)
                    if sk not in seen_keys:
                        seen_keys.add(sk)
                        derived_keys.append(sk)
            headers = derived_keys

        col_widths: dict[int, int] = {}
        row_cursor = 1

        if headers:
            for c_idx, h_val in enumerate(headers, start=1):
                cell = ws.cell(row=1, column=c_idx, value=h_val)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = header_align
                col_widths[c_idx] = max(col_widths.get(c_idx, 8), _display_char_width(h_val) + 4)
            ws.freeze_panes = "A2"
            row_cursor = 2

        for r in rows_list:
            if isinstance(r, dict):
                row_keys = headers or [str(k) for k in r.keys()]
                row_values = [_normalize_excel_cell(r.get(k)) for k in row_keys]
            elif isinstance(r, (list, tuple)):
                row_values = [_normalize_excel_cell(v) for v in r]
            else:
                row_values = [_normalize_excel_cell(r)]

            for c_idx, cell_val in enumerate(row_values, start=1):
                ws.cell(row=row_cursor, column=c_idx, value=cell_val)
                text_val = "" if cell_val is None else str(cell_val)
                first_line = text_val.splitlines()[0] if text_val else ""
                col_widths[c_idx] = max(col_widths.get(c_idx, 8), _display_char_width(first_line) + 3)
            row_cursor += 1
            total_rows += 1

        for c_idx, width in col_widths.items():
            ws.column_dimensions[get_column_letter(c_idx)].width = min(max(width, 10), 48)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue(), len(wb.worksheets), total_rows


def _parse_markdown_tables(text: str, default_sheet_name: str) -> list[dict[str, Any]]:
    """从 Markdown 文本中提取一个或多个管道表格为结构化工作表。"""
    tables: list[dict[str, Any]] = []
    lines = text.splitlines()
    current_heading = default_sheet_name
    i = 0
    sep_re = re.compile(r"^\s*\|?[\s:\-]+\|[\s|:\-]*$")

    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("#"):
            heading_txt = stripped.lstrip("#").strip()
            if heading_txt:
                current_heading = heading_txt
            i += 1
            continue

        if "|" in stripped and i + 1 < len(lines) and sep_re.match(lines[i + 1].strip()):
            def _split_row(line: str) -> list[str]:
                inner = line.strip()
                if inner.startswith("|"):
                    inner = inner[1:]
                if inner.endswith("|"):
                    inner = inner[:-1]
                return [cell.strip() for cell in inner.split("|")]

            headers = _split_row(stripped)
            i += 2
            rows: list[list[Any]] = []
            while i < len(lines):
                row_line = lines[i].strip()
                if not row_line or "|" not in row_line or row_line.startswith("#"):
                    break
                if sep_re.match(row_line):
                    i += 1
                    continue
                rows.append(_split_row(row_line))
                i += 1
            tables.append({"name": current_heading or f"Sheet{len(tables) + 1}", "headers": headers, "rows": rows})
            current_heading = f"Sheet{len(tables) + 1}"
            continue
        i += 1

    return tables


def build_xlsx_bytes_from_text(content: str, default_sheet_name: str = "Sheet1") -> tuple[bytes, int, int]:
    """将 JSON、Markdown 表格或 CSV 文本智能解析并转为真实 .xlsx 字节流。"""
    import json

    raw = (content or "").strip()
    if not raw:
        raise ValueError("Excel 文本内容为空，无法生成 .xlsx 文件")

    # 剥离最外层代码块围栏
    fence_match = re.match(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n```\s*$", raw, re.DOTALL)
    if fence_match:
        raw = fence_match.group(1).strip()

    if raw.startswith("{") or raw.startswith("["):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                if isinstance(parsed.get("sheets"), list) and parsed["sheets"]:
                    return build_xlsx_bytes(parsed["sheets"])
                return build_xlsx_bytes([{"name": default_sheet_name, "rows": [parsed]}])
            if isinstance(parsed, list):
                if not parsed:
                    raise ValueError("JSON 数据列表为空，无法生成 .xlsx 文件")
                if all(isinstance(item, dict) for item in parsed):
                    return build_xlsx_bytes([{"name": default_sheet_name, "rows": parsed}])
                if all(isinstance(item, (list, tuple)) for item in parsed):
                    if len(parsed) > 1:
                        return build_xlsx_bytes([{"name": default_sheet_name, "headers": list(parsed[0]), "rows": list(parsed[1:])}])
                    return build_xlsx_bytes([{"name": default_sheet_name, "rows": list(parsed)}])
        except json.JSONDecodeError:
            pass

    md_tables = _parse_markdown_tables(raw, default_sheet_name=default_sheet_name)
    if md_tables:
        return build_xlsx_bytes(md_tables)

    csv_rows = [row for row in csv.reader(StringIO(raw)) if any(cell.strip() for cell in row)]
    if not csv_rows:
        raise ValueError("未解析出有效的表格行，请使用 save_excel_artifact 传入结构化 sheets")
    if len(csv_rows) > 1:
        return build_xlsx_bytes([{"name": default_sheet_name, "headers": csv_rows[0], "rows": csv_rows[1:]}])
    return build_xlsx_bytes([{"name": default_sheet_name, "rows": csv_rows}])
