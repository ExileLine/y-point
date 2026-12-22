# @Time    : 2026-12-12 13:25:00
# @Author  : yangyuexiong
# @File    : artifact_preview_service.py

import csv
from io import BytesIO, StringIO
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote
import xml.etree.ElementTree as ET
import zipfile

from fastapi.responses import Response

from app.core.custom_exception import CustomException
from app.core.enums import ArtifactStorageType
from app.models.runs.run_artifact import RunArtifact
from app.runtime.harness.artifact_toolset import resolve_artifact_file_path

_MAX_TEXT_PREVIEW_BYTES = 256 * 1024  # 256 KB text/html/code preview cap
_MAX_TABLE_SHEETS = 8
_MAX_TABLE_ROWS = 200
_MAX_TABLE_COLS = 30
_MAX_PPTX_SLIDES = 80

_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp"})
_CODE_EXT_LANG: dict[str, str] = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".py": "python",
    ".sh": "bash",
    ".bash": "bash",
    ".sql": "sql",
    ".js": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".css": "css",
    ".xml": "xml",
    ".toml": "toml",
    ".ini": "ini",
}


def _read_artifact_bytes(art: RunArtifact) -> bytes:
    """读取运行产物原始字节（同时兼容 LOCAL_FS 落盘文件与 INLINE_DB 文本）。"""
    if art.storage_type == ArtifactStorageType.LOCAL_FS and art.storage_uri:
        disk_path = resolve_artifact_file_path(art.storage_uri)
        if not disk_path:
            raise CustomException(status_code=404, detail="产物文件不存在或已被清理", custom_code=10002)
        return disk_path.read_bytes()
    return (art.content_text or "").encode("utf-8")


def _parse_docx_blocks(raw: bytes) -> list[dict[str, Any]]:
    """使用 python-docx 提取 Word 文档的段落与表格结构（供 API 返回及前端降级渲染）。"""
    try:
        from docx import Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError:
        return []

    try:
        doc = Document(BytesIO(raw))
    except Exception:
        return []

    blocks: list[dict[str, Any]] = []
    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = (para.text or "").strip()
            if not text:
                continue
            style_name = str(getattr(para.style, "name", "") or "")
            level = 0
            m = re.match(r"Heading\s+(\d+)", style_name, re.IGNORECASE)
            if m:
                level = min(int(m.group(1)), 4)
            blocks.append({"type": "heading" if level else "paragraph", "level": level, "text": text})
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            rows = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
            if rows:
                blocks.append({"type": "table", "rows": rows[:_MAX_TABLE_ROWS]})
    return blocks


def _extract_pptx_slide_num(name: str) -> int:
    m = re.search(r"slide(\d+)\.xml$", name)
    return int(m.group(1)) if m else 0


def _parse_pptx_slides(raw: bytes) -> list[dict[str, Any]]:
    """纯标准库解析 OOXML .pptx 幻灯片（标题、正文段落、表格与演讲者备注）。"""
    slides: list[dict[str, Any]] = []
    try:
        zf = zipfile.ZipFile(BytesIO(raw))
    except zipfile.BadZipFile:
        return slides

    ns_a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    ns_p = "{http://schemas.openxmlformats.org/presentationml/2006/main}"

    with zf:
        slide_names = sorted(
            [n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)],
            key=_extract_pptx_slide_num,
        )[:_MAX_PPTX_SLIDES]

        for idx, slide_name in enumerate(slide_names, start=1):
            try:
                root = ET.fromstring(zf.read(slide_name))
            except Exception:
                continue

            title = ""
            paragraphs: list[str] = []
            tables: list[list[list[str]]] = []

            # 解析文本框形状
            for sp in root.iter(f"{ns_p}sp"):
                ph = sp.find(f".//{ns_p}ph")
                ph_type = (ph.attrib.get("type", "") if ph is not None else "").lower()
                sp_lines: list[str] = []
                for p_el in sp.iter(f"{ns_a}p"):
                    line = "".join((t.text or "") for t in p_el.iter(f"{ns_a}t")).strip()
                    if line:
                        sp_lines.append(line)
                if not sp_lines:
                    continue
                if ph_type in {"title", "ctrtitle"} and not title:
                    title = " ".join(sp_lines)
                else:
                    paragraphs.extend(sp_lines)

            # 解析幻灯片内表格
            for tbl_el in root.iter(f"{ns_a}tbl"):
                tbl_rows: list[list[str]] = []
                for tr in tbl_el.findall(f"{ns_a}tr"):
                    cells: list[str] = []
                    for tc in tr.findall(f"{ns_a}tc"):
                        cell_txt = " ".join(
                            "".join((t.text or "") for t in p_el.iter(f"{ns_a}t")).strip()
                            for p_el in tc.iter(f"{ns_a}p")
                        ).strip()
                        cells.append(cell_txt)
                    if any(cells):
                        tbl_rows.append(cells)
                if tbl_rows:
                    tables.append(tbl_rows[:50])

            if not title and paragraphs:
                title = paragraphs.pop(0)

            # 尝试读取对应演讲者备注
            slide_num = _extract_pptx_slide_num(slide_name) or idx
            notes_path = f"ppt/notesSlides/notesSlide{slide_num}.xml"
            notes_text = ""
            if notes_path in zf.namelist():
                try:
                    n_root = ET.fromstring(zf.read(notes_path))
                    note_lines = [
                        "".join((t.text or "") for t in p_el.iter(f"{ns_a}t")).strip()
                        for p_el in n_root.iter(f"{ns_a}p")
                    ]
                    notes_text = "\n".join(ln for ln in note_lines if ln and not ln.isdigit())
                except Exception:
                    notes_text = ""

            slides.append(
                {
                    "index": idx,
                    "title": title or f"第 {idx} 页",
                    "paragraphs": paragraphs[:60],
                    "tables": tables,
                    "notes": notes_text,
                }
            )
    return slides


def _col_ref_to_index(cell_ref: str) -> int:
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _parse_xlsx_sheets(raw: bytes) -> list[dict[str, Any]]:
    """纯标准库解析 OOXML .xlsx 工作簿（支持多 Sheet 与共享字符串表）。"""
    sheets: list[dict[str, Any]] = []
    try:
        zf = zipfile.ZipFile(BytesIO(raw))
    except zipfile.BadZipFile:
        return sheets

    ns_main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    ns_rel = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

    with zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            try:
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.findall(f"{ns_main}si"):
                    shared_strings.append("".join((t.text or "") for t in si.iter(f"{ns_main}t")))
            except Exception:
                shared_strings = []

        # 解析工作表名称与路径映射
        sheet_targets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in zf.namelist() and "xl/_rels/workbook.xml.rels" in zf.namelist():
            try:
                rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                rel_map = {r.attrib.get("Id", ""): r.attrib.get("Target", "") for r in rels_root}
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                for sh in wb_root.findall(f".//{ns_main}sheet"):
                    name = sh.attrib.get("name") or "Sheet"
                    rid = sh.attrib.get(f"{ns_rel}id", "")
                    target = rel_map.get(rid, "").lstrip("/")
                    if target and not target.startswith("xl/"):
                        target = f"xl/{target}"
                    if target in zf.namelist():
                        sheet_targets.append((name, target))
            except Exception:
                sheet_targets = []

        if not sheet_targets:
            for n in sorted(zf.namelist()):
                if re.match(r"^xl/worksheets/sheet\d+\.xml$", n):
                    sheet_targets.append((Path(n).stem, n))

        for name, target in sheet_targets[:_MAX_TABLE_SHEETS]:
            try:
                sh_root = ET.fromstring(zf.read(target))
            except Exception:
                continue
            parsed_rows: list[list[str]] = []
            truncated = False
            for r_idx, row_el in enumerate(sh_root.findall(f".//{ns_main}row")):
                if r_idx >= _MAX_TABLE_ROWS + 1:
                    truncated = True
                    break
                row_vals: dict[int, str] = {}
                max_c = -1
                for c_el in row_el.findall(f"{ns_main}c"):
                    col_i = _col_ref_to_index(c_el.attrib.get("r", "A1"))
                    if col_i >= _MAX_TABLE_COLS:
                        continue
                    c_type = c_el.attrib.get("t", "")
                    val = ""
                    if c_type == "inlineStr":
                        val = "".join((t.text or "") for t in c_el.iter(f"{ns_main}t"))
                    else:
                        v_el = c_el.find(f"{ns_main}v")
                        if v_el is not None and v_el.text is not None:
                            if c_type == "s":
                                try:
                                    val = shared_strings[int(v_el.text)]
                                except Exception:
                                    val = v_el.text
                            else:
                                val = v_el.text
                        else:
                            f_el = c_el.find(f"{ns_main}f")
                            if f_el is not None and f_el.text:
                                val = f"={f_el.text}"
                    row_vals[col_i] = val
                    max_c = max(max_c, col_i)
                if max_c >= 0:
                    parsed_rows.append([row_vals.get(i, "") for i in range(max_c + 1)])

            headers = parsed_rows[0] if parsed_rows else []
            data_rows = parsed_rows[1:] if len(parsed_rows) > 1 else []
            sheets.append({"name": name, "headers": headers, "rows": data_rows, "truncated": truncated})
    return sheets


def _parse_csv_sheet(raw: bytes, *, delimiter: str = ",", sheet_name: str = "Sheet1") -> tuple[list[dict[str, Any]], str]:
    text = raw.decode("utf-8", errors="replace")
    reader = csv.reader(StringIO(text), delimiter=delimiter)
    all_rows: list[list[str]] = []
    truncated = False
    for idx, row in enumerate(reader):
        if idx >= _MAX_TABLE_ROWS + 1:
            truncated = True
            break
        all_rows.append([str(c) for c in row[:_MAX_TABLE_COLS]])
    headers = all_rows[0] if all_rows else []
    data_rows = all_rows[1:] if len(all_rows) > 1 else []
    return [{"name": sheet_name, "headers": headers, "rows": data_rows, "truncated": truncated}], text[:65536]


def build_artifact_preview(
    art: RunArtifact,
    *,
    download_url_override: str | None = None,
) -> dict[str, Any]:
    """根据产物格式生成统一的在线预览响应负载（覆盖 docx/pdf/pptx/html/xlsx/csv/image/md/code）。"""
    raw = _read_artifact_bytes(art)
    name = (art.name or "").strip()
    ext = Path(name).suffix.lower()
    mime = (art.mime_type or "").lower()
    kind = (art.kind or "").lower()

    base: dict[str, Any] = {
        "artifact_uid": art.artifact_uid,
        "name": name,
        "kind": art.kind,
        "mime_type": art.mime_type,
        "size_bytes": art.size_bytes or len(raw),
        "ext": ext,
        "download_url": download_url_override or f"/api/v1/artifacts/{art.artifact_uid}/download",
    }

    if ext == ".docx" or "wordprocessingml" in mime:
        return {**base, "preview_type": "docx", "blocks": _parse_docx_blocks(raw)}

    if ext == ".pdf" or mime == "application/pdf":
        return {**base, "preview_type": "pdf"}

    if ext == ".pptx" or "presentationml" in mime:
        slides = _parse_pptx_slides(raw)
        return {**base, "preview_type": "pptx", "slide_count": len(slides), "slides": slides}

    if ext == ".ppt" or mime == "application/vnd.ms-powerpoint":
        return {
            **base,
            "preview_type": "unsupported",
            "reason": "旧版二进制 .ppt 格式不支持浏览器直接解析，请点击右上角下载到本地使用 PowerPoint / WPS 打开，或导出为 .pptx 格式。",
        }

    if ext in {".html", ".htm"} or kind == "html" or "text/html" in mime:
        truncated = len(raw) > _MAX_TEXT_PREVIEW_BYTES
        content = raw[:_MAX_TEXT_PREVIEW_BYTES].decode("utf-8", errors="replace")
        return {**base, "preview_type": "html", "content": content, "truncated": truncated}

    if ext == ".xlsx" or "spreadsheetml" in mime:
        sheets = _parse_xlsx_sheets(raw)
        return {**base, "preview_type": "table", "sheets": sheets}

    if ext in {".csv", ".tsv"} or mime in {"text/csv", "text/tab-separated-values"}:
        delim = "\t" if ext == ".tsv" else ","
        sheets, raw_text = _parse_csv_sheet(raw, delimiter=delim, sheet_name=Path(name).stem or "Data")
        return {**base, "preview_type": "table", "sheets": sheets, "raw_text": raw_text}

    if ext in _IMAGE_EXTS or kind == "image" or mime.startswith("image/"):
        return {**base, "preview_type": "image"}

    if ext in {".md", ".markdown"} or kind == "markdown" or "markdown" in mime:
        truncated = len(raw) > _MAX_TEXT_PREVIEW_BYTES
        content = raw[:_MAX_TEXT_PREVIEW_BYTES].decode("utf-8", errors="replace")
        return {**base, "preview_type": "markdown", "content": content, "truncated": truncated}

    if ext in _CODE_EXT_LANG or kind in {"json", "code"} or "json" in mime:
        truncated = len(raw) > _MAX_TEXT_PREVIEW_BYTES
        content = raw[:_MAX_TEXT_PREVIEW_BYTES].decode("utf-8", errors="replace")
        lang = _CODE_EXT_LANG.get(ext) or ("json" if kind == "json" or "json" in mime else "text")
        return {**base, "preview_type": "code", "language": lang, "content": content, "truncated": truncated}

    # 兜底检测是否为可读纯文本
    if b"\x00" not in raw[:4096]:
        truncated = len(raw) > _MAX_TEXT_PREVIEW_BYTES
        content = raw[:_MAX_TEXT_PREVIEW_BYTES].decode("utf-8", errors="replace")
        return {**base, "preview_type": "text", "content": content, "truncated": truncated}

    return {
        **base,
        "preview_type": "unsupported",
        "reason": f"当前文件格式（{ext or mime or 'binary'}）暂不支持在线渲染预览，请点击右上角下载到本地查看。",
    }


def build_artifact_download_response(art: RunArtifact) -> Response:
    """构建带完整安全响应头的产物下载/预览二进制响应（兼容中文文件名与活跃脚本强制下载）。"""
    clean_name = (art.name or "").replace("\r", "").replace("\n", "").replace('"', "").strip() or f"{art.artifact_uid}.txt"
    ascii_fallback = clean_name.encode("ascii", "ignore").decode("ascii").strip()
    if not ascii_fallback or ascii_fallback.startswith("."):
        ext = ascii_fallback if ascii_fallback.startswith(".") else ".txt"
        ascii_fallback = f"{art.artifact_uid}{ext}"
    encoded_name = quote(clean_name, safe="")

    if art.storage_type == ArtifactStorageType.LOCAL_FS and art.storage_uri:
        disk_path = resolve_artifact_file_path(art.storage_uri)
        if not disk_path:
            raise CustomException(status_code=404, detail="产物文件不存在或已被清理", custom_code=10002)
        return Response(
            content=disk_path.read_bytes(),
            media_type=art.mime_type or "application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded_name}',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'",
            },
        )

    content = art.content_text or ""
    media_type = art.mime_type or "text/plain; charset=utf-8"
    base_mime = media_type.split(";", 1)[0].strip().lower()
    lower_name = clean_name.lower()
    is_active = base_mime in {
        "text/html",
        "application/xhtml+xml",
        "image/svg+xml",
        "application/xml",
        "text/xml",
        "text/javascript",
        "application/javascript",
    } or lower_name.endswith((".html", ".htm", ".svg", ".xml", ".xhtml", ".js", ".mjs"))
    disposition = "attachment" if is_active else "inline"
    return Response(
        content=content.encode("utf-8"),
        media_type=media_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded_name}',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )
