# @Time    : 2026-12-12 15:40:00
# @Author  : yangyuexiong
# @File    : document_indexer.py

"""大附件与长文档结构化解析、章节/页码目录索引、全文检索及可插拔 Vision LLM OCR 引擎。"""

import asyncio
import csv
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
from typing import Any, Awaitable, Callable
import xml.etree.ElementTree as ET
import zipfile
import zlib

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import ModelProviderType
from app.models.llm.model_config import ModelConfig
from app.models.sessions.attachment import Attachment

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_UPLOAD_ROOT = _PROJECT_ROOT / "storage" / "uploads"

_DB_PREVIEW_CHARS = 60_000
LONG_DOCUMENT_THRESHOLD_CHARS = 16_000
_DEFAULT_CHUNK_CHARS = 8_000
_MAX_SECTION_READ_CHARS = 20_000
_SCANNED_PAGE_CHAR_THRESHOLD = 30

_PDF_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
_PDF_PAREN_TEXT_RE = re.compile(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)")

_MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_CN_CHAPTER_RE = re.compile(r"^(第[一二三四五六七八九十百零\d]+[章节篇部卷]\s*[^\n]{0,80})$")
_CN_MAJOR_RE = re.compile(r"^([一二三四五六七八九十]+、\s*[^\n]{1,60})$")
_NUM_HEADING_RE = re.compile(r"^(\d+(?:\.\d+){0,2})\s+([^\n]{2,70})$")

_OCR_SYSTEM_PROMPT = (
    "你是一名严谨的工程文档 OCR 转录助手。请逐字忠实转录图片中的全部可见文字、章节标题、编号、技术参数、公式与表格。"
    "表格请使用标准 Markdown 管道表格输出；看不清或被遮挡处标注「[字迹不清]」；不要总结、不要改写、不要编造未出现的内容。"
)

OcrPageCallback = Callable[[int, bytes], Awaitable[str]]


def _resolve_upload_disk_path(storage_rel_path: str) -> Path:
    """将附件相对路径安全解析为磁盘绝对路径。"""
    target = (_UPLOAD_ROOT / storage_rel_path).resolve()
    root = _UPLOAD_ROOT.resolve()
    if root not in target.parents and target != root:
        raise CustomException(status_code=400, detail="非法附件存储路径", custom_code=10005)
    return target


def _full_text_sidecar_path(disk_path: Path) -> Path:
    return disk_path.with_name(f"{disk_path.name}.full.txt")


def _index_sidecar_path(disk_path: Path) -> Path:
    return disk_path.with_name(f"{disk_path.name}.index.json")


def decode_text_bytes(raw_bytes: bytes) -> str:
    """按常见编码顺序尝试解码纯文本文档。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _docx_heading_level(style_name: str) -> int:
    """从 Word 段落样式名称识别 1-4 级标题，非标题返回 0。"""
    low = (style_name or "").strip().lower()
    if not low:
        return 0
    if low == "title" or low == "标题":
        return 1
    m = re.search(r"(?:heading|标题)\s*(\d)", low)
    if m:
        return max(1, min(4, int(m.group(1))))
    return 0


def _table_to_markdown(rows: list[list[str]]) -> str:
    """将二维单元格数组渲染为紧凑 Markdown 管道表格。"""
    clean_rows = [[cell.replace("\n", " ").replace("|", "\\|").strip() for cell in r] for r in rows]
    clean_rows = [r for r in clean_rows if any(r)]
    if not clean_rows:
        return ""
    col_count = max(len(r) for r in clean_rows)
    norm_rows = [r + [""] * (col_count - len(r)) for r in clean_rows]
    header = norm_rows[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * col_count) + " |",
    ]
    for row in norm_rows[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _extract_docx_xml_fallback(raw_bytes: bytes) -> str:
    """标准库 XML 降级提取 DOCX 文本。"""
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for p in root.iter():
        if p.tag.endswith("}p") or p.tag == "p":
            texts = [node.text for node in p.iter() if (node.tag.endswith("}t") or node.tag == "t") and node.text]
            if texts:
                paragraphs.append("".join(texts))
    return "\n".join(paragraphs).strip()


def extract_docx_structured(raw_bytes: bytes) -> dict[str, Any]:
    """使用 python-docx 按正文原始顺序提取段落、标题层级与 Markdown 表格。"""
    try:
        from docx import Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        doc = Document(io.BytesIO(raw_bytes))
        blocks: list[str] = []
        for child in doc.element.body.iterchildren():
            if isinstance(child, CT_P):
                para = Paragraph(child, doc)
                text = (para.text or "").strip()
                if not text:
                    continue
                level = _docx_heading_level(para.style.name if para.style else "")
                if level > 0:
                    blocks.append(f"{'#' * level} {text}")
                else:
                    blocks.append(text)
            elif isinstance(child, CT_Tbl):
                tbl = Table(child, doc)
                rows = [[(c.text or "").strip() for c in row.cells] for row in tbl.rows]
                md_tbl = _table_to_markdown(rows)
                if md_tbl:
                    blocks.append(md_tbl)
        full_text = "\n\n".join(blocks).strip()
        if full_text:
            return {"full_text": full_text, "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}
    except Exception:
        pass

    fallback = _extract_docx_xml_fallback(raw_bytes)
    return {"full_text": fallback, "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}


def _extract_pdf_stdlib_fallback(raw_bytes: bytes) -> str:
    """纯标准库 PDF 内容流降级提取（仅用于未安装 PyMuPDF 时兜底）。"""
    chunks: list[str] = []
    for match in _PDF_STREAM_RE.finditer(raw_bytes):
        raw_stream = match.group(1)
        data = raw_stream
        try:
            data = zlib.decompress(raw_stream)
        except Exception:
            pass
        if b"BT" not in data and b"Tj" not in data and b"TJ" not in data:
            continue
        for t_match in _PDF_PAREN_TEXT_RE.finditer(data):
            token = t_match.group(1)
            token = token.replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\").replace(rb"\n", b"\n")
            try:
                decoded = token.decode("utf-8")
            except UnicodeDecodeError:
                decoded = token.decode("latin-1", errors="ignore")
            cleaned = "".join(ch for ch in decoded if ch.isprintable() or ch in "\n\t ")
            if cleaned.strip():
                chunks.append(cleaned)
    return " ".join(chunks).strip()


def extract_pdf_structured(raw_bytes: bytes) -> dict[str, Any]:
    """使用 PyMuPDF 逐页提取 PDF 文本、目录书签并检测扫描图像页。"""
    try:
        import pymupdf  # type: ignore[import-not-found]

        doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
        try:
            page_count = int(doc.page_count)
            raw_toc = doc.get_toc(simple=True) or []
            pdf_toc = [
                {"level": max(1, min(4, int(item[0]))), "title": str(item[1]).strip(), "page": int(item[2])}
                for item in raw_toc
                if len(item) >= 3 and str(item[1]).strip() and int(item[2]) >= 1
            ]

            parts: list[str] = []
            pages_meta: list[dict[str, Any]] = []
            scanned_pages: list[int] = []
            cursor = 0

            for idx in range(page_count):
                page_no = idx + 1
                page = doc.load_page(idx)
                page_text = (page.get_text("text") or "").strip()
                has_images = len(page.get_images(full=False)) > 0
                is_scanned = len(page_text) < _SCANNED_PAGE_CHAR_THRESHOLD and has_images
                if is_scanned:
                    scanned_pages.append(page_no)
                    block = f"[第 {page_no} 页]\n[扫描图像页，尚未执行 OCR 识别]"
                elif page_text:
                    block = f"[第 {page_no} 页]\n{page_text}"
                else:
                    block = f"[第 {page_no} 页]"

                if parts:
                    cursor += 2  # "\n\n"
                start_char = cursor
                parts.append(block)
                cursor += len(block)
                pages_meta.append(
                    {
                        "page": page_no,
                        "start_char": start_char,
                        "end_char": cursor,
                        "chars": len(page_text),
                        "is_scanned": is_scanned,
                        "ocr_done": False,
                    }
                )

            full_text = "\n\n".join(parts).strip()
            return {
                "full_text": full_text,
                "page_count": page_count,
                "pages": pages_meta,
                "pdf_toc": pdf_toc,
                "scanned_pages": scanned_pages,
            }
        finally:
            doc.close()
    except Exception as exc:
        logger.debug(f"PyMuPDF 解析降级: {type(exc).__name__}: {exc}")

    fallback = _extract_pdf_stdlib_fallback(raw_bytes)
    return {"full_text": fallback, "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}


def _pptx_slide_number(name: str) -> int:
    m = re.search(r"slide(\d+)\.xml$", name)
    return int(m.group(1)) if m else 0


def extract_pptx_structured(raw_bytes: bytes) -> dict[str, Any]:
    """纯标准库解析 OOXML .pptx 幻灯片（标题、正文、Markdown 表格与演讲者备注）。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile:
        return {"full_text": "", "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}

    ns_a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    ns_p = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
    parts: list[str] = []
    pages_meta: list[dict[str, Any]] = []
    cursor = 0

    with zf:
        slide_names = sorted(
            [n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)],
            key=_pptx_slide_number,
        )[:200]

        for idx, slide_name in enumerate(slide_names, start=1):
            try:
                root = ET.fromstring(zf.read(slide_name))
            except Exception:
                continue

            title = ""
            paragraphs: list[str] = []
            tables_md: list[str] = []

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
                md_tbl = _table_to_markdown(tbl_rows[:100])
                if md_tbl:
                    tables_md.append(md_tbl)

            if not title and paragraphs:
                title = paragraphs.pop(0)

            slide_num = _pptx_slide_number(slide_name) or idx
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

            sec_lines = [f"## 第 {idx} 页：{title or f'幻灯片 {idx}'}"]
            if paragraphs:
                sec_lines.extend(paragraphs)
            if tables_md:
                sec_lines.extend(tables_md)
            if notes_text:
                sec_lines.append(f"> 演讲者备注：{notes_text}")

            block = "\n\n".join(sec_lines)
            if parts:
                cursor += 2
            start_char = cursor
            parts.append(block)
            cursor += len(block)
            pages_meta.append(
                {
                    "page": idx,
                    "start_char": start_char,
                    "end_char": cursor,
                    "chars": len(block),
                    "is_scanned": False,
                    "ocr_done": False,
                }
            )

    return {
        "full_text": "\n\n".join(parts).strip(),
        "page_count": len(pages_meta),
        "pages": pages_meta,
        "pdf_toc": [],
        "scanned_pages": [],
    }


def _xlsx_col_ref_to_index(cell_ref: str) -> int:
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def extract_xlsx_structured(raw_bytes: bytes) -> dict[str, Any]:
    """纯标准库解析 OOXML .xlsx 工作簿，按工作表转为 Markdown 管道表格。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile:
        return {"full_text": "", "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}

    ns_main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    ns_rel = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    blocks: list[str] = []

    with zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            try:
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.findall(f"{ns_main}si"):
                    shared_strings.append("".join((t.text or "") for t in si.iter(f"{ns_main}t")))
            except Exception:
                shared_strings = []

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
            for idx, name in enumerate(sorted(n for n in zf.namelist() if re.match(r"^xl/worksheets/sheet\d+\.xml$", n)), start=1):
                sheet_targets.append((f"Sheet{idx}", name))

        for sheet_name, target in sheet_targets[:30]:
            try:
                root = ET.fromstring(zf.read(target))
            except Exception:
                continue
            raw_rows: list[list[str]] = []
            for row_el in root.findall(f".//{ns_main}sheetData/{ns_main}row"):
                row_vals: list[str] = []
                for c_el in row_el.findall(f"{ns_main}c"):
                    ref = c_el.attrib.get("r", "")
                    col_idx = _xlsx_col_ref_to_index(ref) if ref else len(row_vals)
                    while len(row_vals) <= col_idx:
                        row_vals.append("")
                    c_type = c_el.attrib.get("t", "")
                    val = ""
                    if c_type == "inlineStr":
                        val = "".join((t.text or "") for t in c_el.iter(f"{ns_main}t"))
                    else:
                        v_el = c_el.find(f"{ns_main}v")
                        if v_el is not None and v_el.text is not None:
                            raw_v = v_el.text
                            if c_type == "s":
                                try:
                                    val = shared_strings[int(raw_v)]
                                except Exception:
                                    val = raw_v
                            elif c_type == "b":
                                val = "TRUE" if raw_v == "1" else "FALSE"
                            else:
                                val = raw_v
                    row_vals[col_idx] = val.strip()
                if any(row_vals):
                    raw_rows.append(row_vals)
                if len(raw_rows) >= 500:
                    break

            md_tbl = _table_to_markdown(raw_rows)
            if md_tbl:
                blocks.append(f"## 工作表：{sheet_name}\n\n{md_tbl}")

    return {"full_text": "\n\n".join(blocks).strip(), "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}


def extract_delimited_structured(raw_bytes: bytes, *, delimiter: str = ",") -> dict[str, Any]:
    """解析 CSV / TSV 表格为结构化 Markdown 管道表格（保留表头上下文）。"""
    text = decode_text_bytes(raw_bytes).strip()
    if not text:
        return {"full_text": "", "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}
    try:
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        rows = [row for row in reader if any(cell.strip() for cell in row)][:1000]
        if len(rows) >= 2 and 2 <= max(len(r) for r in rows) <= 24:
            md = _table_to_markdown(rows)
            if md:
                return {"full_text": md, "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}
    except Exception:
        pass
    return {"full_text": text, "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}


class _HtmlToMarkdownParser(HTMLParser):
    """轻量标准库 HTML -> 结构化 Markdown 解析器（剥离脚本样式，保留标题/列表/表格）。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._blocks: list[str] = []
        self._buf: list[str] = []
        self._heading_level = 0
        self._in_li = False
        self._in_table = False
        self._table_rows: list[list[str]] = []
        self._cur_row: list[str] = []
        self._in_cell = False
        self._cell_buf: list[str] = []

    def _flush_buf(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf.clear()
        if not text:
            return
        if self._heading_level > 0:
            self._blocks.append(f"{'#' * self._heading_level} {text}")
        elif self._in_li:
            self._blocks.append(f"- {text}")
        else:
            self._blocks.append(text)

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in {"script", "style", "noscript", "svg"}:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in {"h1", "h2", "h3", "h4"}:
            self._flush_buf()
            self._heading_level = int(t[1])
        elif t in {"p", "div", "section", "article", "blockquote"}:
            self._flush_buf()
        elif t == "li":
            self._flush_buf()
            self._in_li = True
        elif t == "br":
            if self._in_cell:
                self._cell_buf.append(" ")
            else:
                self._buf.append("\n")
        elif t == "table":
            self._flush_buf()
            self._in_table = True
            self._table_rows = []
        elif t == "tr" and self._in_table:
            self._cur_row = []
        elif t in {"td", "th"} and self._in_table:
            self._in_cell = True
            self._cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"script", "style", "noscript", "svg"}:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in {"h1", "h2", "h3", "h4"}:
            self._flush_buf()
            self._heading_level = 0
        elif t in {"p", "div", "section", "article", "blockquote"}:
            self._flush_buf()
        elif t == "li":
            self._flush_buf()
            self._in_li = False
        elif t in {"td", "th"} and self._in_cell:
            self._cur_row.append(re.sub(r"\s+", " ", "".join(self._cell_buf)).strip())
            self._cell_buf.clear()
            self._in_cell = False
        elif t == "tr" and self._in_table:
            if any(self._cur_row):
                self._table_rows.append(self._cur_row)
            self._cur_row = []
        elif t == "table" and self._in_table:
            md_tbl = _table_to_markdown(self._table_rows)
            if md_tbl:
                self._blocks.append(md_tbl)
            self._table_rows = []
            self._in_table = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        if self._in_cell:
            self._cell_buf.append(data)
        else:
            self._buf.append(data)

    def to_markdown(self) -> str:
        self._flush_buf()
        return "\n\n".join(self._blocks).strip()


def extract_html_structured(raw_bytes: bytes) -> dict[str, Any]:
    """将 HTML 页面清洗并转换为保留标题、列表与表格的结构化 Markdown。"""
    raw_text = decode_text_bytes(raw_bytes)
    parser = _HtmlToMarkdownParser()
    try:
        parser.feed(raw_text)
        parser.close()
        md = parser.to_markdown()
    except Exception:
        md = re.sub(r"<[^>]+>", " ", raw_text).strip()
    return {"full_text": md, "page_count": 0, "pages": [], "pdf_toc": [], "scanned_pages": []}


def _char_to_page(char_pos: int, pages: list[dict[str, Any]]) -> int | None:
    """根据字符偏移定位对应的 PDF 页码。"""
    if not pages:
        return None
    for p in pages:
        if int(p["start_char"]) <= char_pos <= int(p["end_char"]):
            return int(p["page"])
    return int(pages[-1]["page"]) if char_pos >= int(pages[-1]["start_char"]) else int(pages[0]["page"])


def _detect_heading_line(line: str) -> tuple[int, str] | None:
    """从单行文本识别 Markdown 或中文工程章节标题。"""
    stripped = line.strip()
    if not stripped or len(stripped) > 100 or stripped.startswith("|") or stripped.startswith("[第 "):
        return None
    m = _MD_HEADING_RE.match(stripped)
    if m:
        return len(m.group(1)), m.group(2).strip()
    m = _CN_CHAPTER_RE.match(stripped)
    if m:
        return 1, m.group(1).strip()
    m = _CN_MAJOR_RE.match(stripped)
    if m and not stripped.endswith(("。", "；", ";")):
        return 2, m.group(1).strip()
    m = _NUM_HEADING_RE.match(stripped)
    if m and not stripped.endswith(("。", "；", ";", "，", ",")):
        num_part, title_part = m.group(1), m.group(2).strip()
        if len(title_part) <= 50 and not re.match(r"^\d+(\.\d+)?[%‰°℃]?$", title_part):
            depth = min(3, num_part.count(".") + 1)
            return depth, f"{num_part} {title_part}"
    return None


def build_sections_index(
    text: str,
    *,
    pages: list[dict[str, Any]] | None = None,
    pdf_toc: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """为文档构建结构化章节/分段目录索引，保证长文档始终可按节读取。"""
    total_len = len(text)
    if total_len == 0:
        return []

    pages_list = pages or []
    raw_anchors: list[tuple[int, int, str]] = []  # (start_char, level, title)

    # 1. 优先使用 PDF 书签目录
    if pdf_toc and pages_list:
        page_map = {int(p["page"]): int(p["start_char"]) for p in pages_list}
        for item in pdf_toc:
            pg = int(item.get("page") or 0)
            if pg in page_map:
                raw_anchors.append((page_map[pg], int(item.get("level") or 1), str(item.get("title") or f"第 {pg} 页")[:90]))

    # 2. 否则扫描文本中的 Markdown / 中文工程章节标题
    if not raw_anchors:
        offset = 0
        for line in text.splitlines(keepends=True):
            hit = _detect_heading_line(line)
            if hit:
                lvl, title = hit
                raw_anchors.append((offset, lvl, title[:90]))
            offset += len(line)

    # 去重并按位置排序
    anchors: list[tuple[int, int, str]] = []
    seen_pos: set[int] = set()
    for pos, lvl, title in sorted(raw_anchors, key=lambda x: x[0]):
        if pos in seen_pos or pos >= total_len:
            continue
        seen_pos.add(pos)
        anchors.append((pos, lvl, title))

    sections: list[dict[str, Any]] = []
    if anchors:
        if anchors[0][0] > 200:
            anchors.insert(0, (0, 1, "前言 / 文档开头"))
        for idx, (start_pos, lvl, title) in enumerate(anchors):
            end_pos = anchors[idx + 1][0] if idx + 1 < len(anchors) else total_len
            if end_pos <= start_pos:
                continue
            sections.append(
                {
                    "section_id": f"S{len(sections) + 1:02d}",
                    "title": title,
                    "level": lvl,
                    "start_char": start_pos,
                    "end_char": end_pos,
                    "char_count": end_pos - start_pos,
                    "page_start": _char_to_page(start_pos, pages_list),
                    "page_end": _char_to_page(max(start_pos, end_pos - 1), pages_list),
                }
            )
    else:
        # 3. 无显式标题时：PDF 按页组切分，纯文本按约 8000 字切分
        if pages_list and len(pages_list) > 1:
            group_size = max(1, min(5, (len(pages_list) + 9) // 10))
            for i in range(0, len(pages_list), group_size):
                grp = pages_list[i : i + group_size]
                start_pos = int(grp[0]["start_char"])
                end_pos = int(grp[-1]["end_char"])
                p1, p2 = int(grp[0]["page"]), int(grp[-1]["page"])
                title = f"第 {p1} 页" if p1 == p2 else f"第 {p1}-{p2} 页"
                sections.append(
                    {
                        "section_id": f"S{len(sections) + 1:02d}",
                        "title": title,
                        "level": 1,
                        "start_char": start_pos,
                        "end_char": end_pos,
                        "char_count": max(0, end_pos - start_pos),
                        "page_start": p1,
                        "page_end": p2,
                    }
                )
        else:
            step = _DEFAULT_CHUNK_CHARS
            pos = 0
            while pos < total_len:
                end_pos = min(total_len, pos + step)
                if end_pos < total_len:
                    nl = text.rfind("\n", pos + step // 2, end_pos)
                    if nl > pos:
                        end_pos = nl + 1
                sections.append(
                    {
                        "section_id": f"S{len(sections) + 1:02d}",
                        "title": f"分段 {len(sections) + 1}",
                        "level": 1,
                        "start_char": pos,
                        "end_char": end_pos,
                        "char_count": end_pos - pos,
                        "page_start": _char_to_page(pos, pages_list),
                        "page_end": _char_to_page(max(pos, end_pos - 1), pages_list),
                    }
                )
                pos = end_pos

    return sections


def parse_document_structured(raw_bytes: bytes, filename: str, mime_type: str) -> dict[str, Any]:
    """统一入口：解析文档正文、构建目录索引并判定解析状态。"""
    conf = get_config()
    max_full_chars = max(60_000, int(conf.ATTACHMENT_MAX_FULL_CHARS or 500_000))
    ext = Path(filename).suffix.lower()
    is_pdf = ext == ".pdf" or mime_type == "application/pdf"
    is_docx = ext == ".docx" or mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    is_pptx = ext == ".pptx" or mime_type == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    is_xlsx = ext == ".xlsx" or mime_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    is_html = ext in {".html", ".htm"} or mime_type == "text/html"

    try:
        if is_docx:
            extracted = extract_docx_structured(raw_bytes)
        elif is_pdf:
            extracted = extract_pdf_structured(raw_bytes)
        elif is_pptx:
            extracted = extract_pptx_structured(raw_bytes)
        elif is_xlsx:
            extracted = extract_xlsx_structured(raw_bytes)
        elif ext == ".csv" or mime_type == "text/csv":
            extracted = extract_delimited_structured(raw_bytes, delimiter=",")
        elif ext == ".tsv" or mime_type == "text/tab-separated-values":
            extracted = extract_delimited_structured(raw_bytes, delimiter="\t")
        elif is_html:
            extracted = extract_html_structured(raw_bytes)
        else:
            extracted = {
                "full_text": decode_text_bytes(raw_bytes).strip(),
                "page_count": 0,
                "pages": [],
                "pdf_toc": [],
                "scanned_pages": [],
            }
    except Exception:
        return {
            "full_text": "",
            "db_preview_text": None,
            "total_chars": 0,
            "parse_status": "failed",
            "index": None,
        }

    full_text = str(extracted.get("full_text") or "").strip()
    pages = list(extracted.get("pages") or [])
    pdf_toc = list(extracted.get("pdf_toc") or [])
    scanned_pages = list(extracted.get("scanned_pages") or [])
    page_count = int(extracted.get("page_count") or 0)

    truncated = False
    if len(full_text) > max_full_chars:
        full_text = full_text[:max_full_chars]
        truncated = True
        for p in pages:
            p["start_char"] = min(int(p["start_char"]), max_full_chars)
            p["end_char"] = min(int(p["end_char"]), max_full_chars)

    real_text_chars = sum(int(p.get("chars") or 0) for p in pages) if pages else len(full_text)
    if is_pdf and scanned_pages:
        if real_text_chars < _SCANNED_PAGE_CHAR_THRESHOLD * max(1, page_count - len(scanned_pages) + 1) and len(scanned_pages) == page_count:
            parse_status = "needs_ocr"
        elif real_text_chars < 80:
            parse_status = "needs_ocr"
        else:
            parse_status = "partial_ocr"
    elif not full_text:
        parse_status = "unsupported"
    else:
        parse_status = "parsed"

    sections = build_sections_index(full_text, pages=pages, pdf_toc=pdf_toc) if full_text else []
    total_chars = len(full_text)
    db_preview_text: str | None = None
    if full_text:
        db_preview_text = full_text[:_DB_PREVIEW_CHARS]
        if total_chars > _DB_PREVIEW_CHARS:
            db_preview_text += "\n...[正文较长，完整内容已存入分段索引]"

    index_data = {
        "total_chars": total_chars,
        "page_count": page_count,
        "section_count": len(sections),
        "is_long_document": total_chars > LONG_DOCUMENT_THRESHOLD_CHARS,
        "is_scanned_pdf": bool(is_pdf and scanned_pages),
        "scanned_pages": scanned_pages,
        "ocr_pages": [],
        "truncated": truncated,
        "sections": sections,
        "pages": pages,
        "pdf_toc": pdf_toc,
    }
    return {
        "full_text": full_text,
        "db_preview_text": db_preview_text,
        "total_chars": total_chars,
        "parse_status": parse_status,
        "index": index_data,
    }


def write_attachment_sidecars(disk_path: Path, full_text: str, index_data: dict[str, Any] | None) -> None:
    """将长文档完整正文与目录索引写入磁盘 sidecar 文件。"""
    if full_text:
        _full_text_sidecar_path(disk_path).write_text(full_text, encoding="utf-8")
    if index_data is not None:
        _index_sidecar_path(disk_path).write_text(json.dumps(index_data, ensure_ascii=False), encoding="utf-8")


def cleanup_attachment_sidecars(disk_path: Path) -> None:
    """删除附件关联的 .full.txt 与 .index.json sidecar 文件。"""
    for sidecar in (_full_text_sidecar_path(disk_path), _index_sidecar_path(disk_path)):
        try:
            if sidecar.exists():
                sidecar.unlink()
        except Exception:
            pass


def read_attachment_full_text(att: Attachment) -> str:
    """优先读取完整 sidecar 正文，缺失时回退数据库 extracted_text。"""
    try:
        disk_path = _resolve_upload_disk_path(att.storage_rel_path)
        full_file = _full_text_sidecar_path(disk_path)
        if full_file.is_file():
            return full_file.read_text(encoding="utf-8")
    except Exception:
        pass
    return (att.extracted_text or "").strip()


def read_attachment_index(att: Attachment) -> dict[str, Any]:
    """读取附件结构化索引；对历史无 sidecar 附件动态生成分段索引。"""
    try:
        disk_path = _resolve_upload_disk_path(att.storage_rel_path)
        idx_file = _index_sidecar_path(disk_path)
        if idx_file.is_file():
            loaded = json.loads(idx_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
    except Exception:
        pass

    fallback_text = (att.extracted_text or "").strip()
    sections = build_sections_index(fallback_text) if fallback_text else []
    total_chars = len(fallback_text)
    return {
        "total_chars": total_chars,
        "page_count": 0,
        "section_count": len(sections),
        "is_long_document": total_chars > LONG_DOCUMENT_THRESHOLD_CHARS,
        "is_scanned_pdf": False,
        "scanned_pages": [],
        "ocr_pages": [],
        "truncated": False,
        "sections": sections,
        "pages": [],
        "pdf_toc": [],
    }


def get_attachment_outline(att: Attachment) -> dict[str, Any]:
    """返回附件文档概览、完整章节目录与扫描页统计。"""
    idx = read_attachment_index(att)
    sections = list(idx.get("sections") or [])
    scanned_pages = list(idx.get("scanned_pages") or [])
    ocr_pages = list(idx.get("ocr_pages") or [])
    return {
        "attachment_uid": att.attachment_uid,
        "filename": att.filename,
        "mime_type": att.mime_type,
        "size_bytes": att.size_bytes,
        "parse_status": att.parse_status,
        "total_chars": int(idx.get("total_chars") or att.extracted_chars or 0),
        "page_count": int(idx.get("page_count") or 0),
        "section_count": len(sections),
        "is_long_document": bool(idx.get("is_long_document")),
        "is_scanned_pdf": bool(idx.get("is_scanned_pdf")),
        "scanned_pages": scanned_pages,
        "ocr_pages": ocr_pages,
        "truncated": bool(idx.get("truncated")),
        "sections": sections,
    }


def read_attachment_section(
    att: Attachment,
    *,
    section_id: str | None = None,
    start_page: int | None = None,
    end_page: int | None = None,
    start_char: int | None = None,
    max_chars: int = 12_000,
) -> dict[str, Any]:
    """按章节 ID、PDF 页码范围或字符偏移窗口分段读取长文档正文。"""
    full_text = read_attachment_full_text(att)
    idx = read_attachment_index(att)
    total_chars = len(full_text)
    safe_limit = max(500, min(int(max_chars or 12_000), _MAX_SECTION_READ_CHARS))

    if total_chars == 0:
        return {
            "ok": False,
            "attachment_uid": att.attachment_uid,
            "filename": att.filename,
            "error": f"当前附件暂无可读文本（parse_status={att.parse_status}）",
            "scanned_pages": idx.get("scanned_pages") or [],
        }

    range_start = 0
    range_end = total_chars
    matched_section: dict[str, Any] | None = None

    if section_id:
        sec_key = str(section_id).strip().upper()
        matched_section = next(
            (s for s in (idx.get("sections") or []) if str(s.get("section_id") or "").upper() == sec_key),
            None,
        )
        if not matched_section:
            return {
                "ok": False,
                "attachment_uid": att.attachment_uid,
                "error": f"未找到章节 {section_id}，请先调用 get_attachment_outline 查看有效 section_id",
            }
        range_start = int(matched_section["start_char"])
        range_end = int(matched_section["end_char"])
    elif start_page is not None:
        pages = list(idx.get("pages") or [])
        if not pages:
            return {
                "ok": False,
                "attachment_uid": att.attachment_uid,
                "error": "当前附件不是分页 PDF，请改用 section_id 或 start_char 读取",
            }
        p1 = max(1, int(start_page))
        p2 = max(p1, int(end_page or p1))
        selected = [p for p in pages if p1 <= int(p["page"]) <= p2]
        if not selected:
            return {
                "ok": False,
                "attachment_uid": att.attachment_uid,
                "error": f"页码范围 {p1}-{p2} 超出文档总页数 {len(pages)}",
            }
        range_start = int(selected[0]["start_char"])
        range_end = int(selected[-1]["end_char"])
    elif start_char is not None:
        range_start = max(0, min(int(start_char), total_chars))
        range_end = total_chars

    slice_end = min(range_end, range_start + safe_limit)
    content = full_text[range_start:slice_end]
    has_more = slice_end < range_end
    return {
        "ok": True,
        "attachment_uid": att.attachment_uid,
        "filename": att.filename,
        "section_id": matched_section["section_id"] if matched_section else None,
        "section_title": matched_section["title"] if matched_section else None,
        "start_char": range_start,
        "end_char": slice_end,
        "total_chars": total_chars,
        "has_more": has_more,
        "next_start_char": slice_end if has_more else None,
        "content": content,
    }


def search_attachment_text(att: Attachment, query: str, *, max_hits: int = 10) -> dict[str, Any]:
    """在完整文档正文中执行多关键词检索，返回章节、页码与上下文片段。"""
    clean_q = str(query or "").strip()
    if not clean_q:
        return {"ok": False, "attachment_uid": att.attachment_uid, "error": "检索关键词不能为空", "hits": []}

    full_text = read_attachment_full_text(att)
    idx = read_attachment_index(att)
    if not full_text:
        return {
            "ok": False,
            "attachment_uid": att.attachment_uid,
            "error": f"文档暂无可检索文本（parse_status={att.parse_status}）",
            "hits": [],
        }

    terms = [t for t in re.split(r"\s+", clean_q) if t]
    lower_text = full_text.lower()
    sections = list(idx.get("sections") or [])
    pages = list(idx.get("pages") or [])
    limit = max(1, min(int(max_hits or 10), 25))

    def _find_section(pos: int) -> tuple[str | None, str | None]:
        for s in sections:
            if int(s["start_char"]) <= pos < int(s["end_char"]):
                return str(s["section_id"]), str(s["title"])
        return None, None

    hits: list[dict[str, Any]] = []
    seen_buckets: set[int] = set()

    # 先按完整短语检索，再补充拆词检索
    search_patterns = [clean_q.lower()]
    if len(terms) > 1:
        search_patterns.extend(t.lower() for t in terms if len(t) >= 2)

    for pat in search_patterns:
        start = 0
        while len(hits) < limit:
            pos = lower_text.find(pat, start)
            if pos == -1:
                break
            start = pos + max(1, len(pat))
            bucket = pos // 180
            if bucket in seen_buckets:
                continue
            seen_buckets.add(bucket)
            snip_start = max(0, pos - 160)
            snip_end = min(len(full_text), pos + len(pat) + 160)
            sec_id, sec_title = _find_section(pos)
            hits.append(
                {
                    "section_id": sec_id,
                    "section_title": sec_title,
                    "page": _char_to_page(pos, pages),
                    "char_offset": pos,
                    "matched_term": pat,
                    "snippet": full_text[snip_start:snip_end].strip(),
                }
            )
        if len(hits) >= limit:
            break

    # 若精确完整短语命中不足且含中文/混合复合词，启用分词窗口召回以兼容非连续多词检索（如“水泥杆登杆高风险隐患”）
    if len(hits) < limit:
        from app.runtime.engine.mcp_matcher import _extract_tokens

        raw_tokens = _extract_tokens(clean_q)
        for t in terms:
            tl = t.lower()
            if len(tl) >= 2:
                raw_tokens.add(tl)
        # 优先保留长词（3-gram/复合词/英文词），按长度降序减少重复碎片
        cjk_tri = [tok for tok in raw_tokens if len(tok) >= 3 and all("\u4e00" <= c <= "\u9fff" for c in tok)]
        token_list = sorted(
            [
                tok
                for tok in raw_tokens
                if not (len(tok) == 2 and all("\u4e00" <= c <= "\u9fff" for c in tok) and any(tok in tri for tri in cjk_tri))
            ],
            key=lambda x: (-len(x), x),
        )
        if not token_list and raw_tokens:
            token_list = sorted(raw_tokens, key=lambda x: (-len(x), x))

        if token_list:
            # 将全文按约 280 字的滑窗切块打分，优先召回共现词元最多的段落
            win_size = 280
            step = 180
            min_required = 2 if len(token_list) >= 2 else 1
            scored_windows: list[tuple[int, int, int, list[str]]] = []
            text_len = len(lower_text)
            for w_start in range(0, text_len, step):
                w_end = min(text_len, w_start + win_size)
                chunk_l = lower_text[w_start:w_end]
                matched_toks = [tok for tok in token_list if tok in chunk_l]
                if len(matched_toks) < min_required:
                    continue
                best_tok = matched_toks[0]
                rel_pos = chunk_l.find(best_tok)
                abs_pos = w_start + (rel_pos if rel_pos >= 0 else 0)
                bucket = abs_pos // 180
                if bucket in seen_buckets:
                    continue
                scored_windows.append((len(matched_toks), max(len(t) for t in matched_toks), abs_pos, matched_toks))

            scored_windows.sort(key=lambda item: (-item[0], -item[1], item[2]))
            for _cnt, _max_len, abs_pos, matched_toks in scored_windows:
                if len(hits) >= limit:
                    break
                bucket = abs_pos // 180
                if bucket in seen_buckets:
                    continue
                seen_buckets.add(bucket)
                snip_start = max(0, abs_pos - 160)
                snip_end = min(len(full_text), abs_pos + 220)
                sec_id, sec_title = _find_section(abs_pos)
                hits.append(
                    {
                        "section_id": sec_id,
                        "section_title": sec_title,
                        "page": _char_to_page(abs_pos, pages),
                        "char_offset": abs_pos,
                        "matched_term": " / ".join(matched_toks[:4]),
                        "snippet": full_text[snip_start:snip_end].strip(),
                    }
                )

    return {
        "ok": True,
        "attachment_uid": att.attachment_uid,
        "filename": att.filename,
        "query": clean_q,
        "total_hits": len(hits),
        "hits": hits,
    }


async def _resolve_vision_model_cfg(
    db: AsyncSession,
    preferred_model_cfg: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """解析可用于 OCR 的视觉模型配置（优先当前运行模型，其次平台已启用的视觉模型）。"""
    if preferred_model_cfg and preferred_model_cfg.get("supports_vision") and preferred_model_cfg.get("provider_uid"):
        return preferred_model_cfg
    row = (
        await db.execute(
            select(ModelConfig)
            .where(
                ModelConfig.is_deleted == 0,
                ModelConfig.is_enabled.is_(True),
                ModelConfig.supports_vision.is_(True),
            )
            .order_by(ModelConfig.is_default.desc(), ModelConfig.id.asc())
            .limit(1)
        )
    ).scalars().first()
    if not row:
        return None
    return {
        "model_uid": row.model_uid,
        "provider_uid": row.provider_uid,
        "model_code": row.model_code,
        "display_name": row.display_name,
        "supports_vision": True,
    }


_ATTACHMENT_OCR_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


def _get_attachment_ocr_lock(attachment_uid: str) -> asyncio.Lock:
    """获取当前事件循环下指定附件的 OCR sidecar 写入锁，避免并发 OCR 互相覆盖。"""
    key = (id(asyncio.get_running_loop()), attachment_uid)
    lock = _ATTACHMENT_OCR_LOCKS.get(key)
    if lock is None:
        if len(_ATTACHMENT_OCR_LOCKS) > 512:
            for old_key, old_lock in list(_ATTACHMENT_OCR_LOCKS.items()):
                if not old_lock.locked():
                    _ATTACHMENT_OCR_LOCKS.pop(old_key, None)
                    if len(_ATTACHMENT_OCR_LOCKS) <= 256:
                        break
        lock = asyncio.Lock()
        _ATTACHMENT_OCR_LOCKS[key] = lock
    return lock


async def _default_vision_ocr_page(
    model_cfg: dict[str, Any],
    page_no: int,
    png_bytes: bytes,
) -> str:
    """使用平台视觉模型对单页 PDF PNG 图像执行高保真 OCR 转录。"""
    from pydantic_ai import Agent, BinaryContent

    from app.runtime.engine.agent_factory import (
        build_pydantic_ai_model,
        close_pydantic_ai_model,
        resolve_provider_runtime_config,
    )

    provider_uid = str(model_cfg.get("provider_uid") or "")
    model_code = str(model_cfg.get("model_code") or "")
    provider_cfg = await resolve_provider_runtime_config(provider_uid)
    if not provider_cfg:
        raise CustomException(status_code=400, detail="视觉模型所属提供商不可用，无法执行 OCR", custom_code=10005)
    provider_type = str(provider_cfg["provider_type"])
    api_key = str(provider_cfg.get("api_key") or "")
    base_url = provider_cfg.get("base_url")
    allow_keyless = provider_type == ModelProviderType.OPENAI_COMPATIBLE and bool(base_url)
    if not api_key and not allow_keyless:
        raise CustomException(status_code=400, detail="视觉模型所属提供商未配置有效 API Key，无法执行 OCR", custom_code=10005)

    model_obj = build_pydantic_ai_model(
        provider_type=provider_type,
        model_code=model_code,
        api_key=api_key,
        base_url=base_url,
        timeout_seconds=int(provider_cfg.get("timeout_seconds") or 90),
        max_retries=int(provider_cfg.get("max_retries") or 1),
        extra_headers=provider_cfg.get("extra_headers") or {},
    )
    try:
        ag = Agent(model=model_obj, instructions=_OCR_SYSTEM_PROMPT)
        res = await ag.run(
            [
                f"请完整转录这份文档第 {page_no} 页的图像内容：",
                BinaryContent(data=png_bytes, media_type="image/png"),
            ]
        )
        return str(res.output or "").strip()
    finally:
        await close_pydantic_ai_model(model_obj)


async def _invoke_ocr_page_with_timeout(
    page_no: int,
    png_bytes: bytes,
    *,
    model_cfg: dict[str, Any] | None,
    ocr_page_fn: OcrPageCallback | None,
    timeout_seconds: float = 90.0,
) -> str:
    """执行单页视觉 OCR 并强制施加超时护栏，防止单页卡死阻塞整份文档。"""
    if ocr_page_fn is not None:
        coro = ocr_page_fn(page_no, png_bytes)
    else:
        assert model_cfg is not None
        coro = _default_vision_ocr_page(model_cfg, page_no, png_bytes)
    txt = await asyncio.wait_for(coro, timeout=max(1.0, float(timeout_seconds)))
    return (txt or "").strip()


async def ocr_pdf_attachment_pages(
    db: AsyncSession,
    att: Attachment,
    *,
    start_page: int = 1,
    end_page: int = 5,
    max_pages: int = 5,
    preferred_model_cfg: dict[str, Any] | None = None,
    ocr_page_fn: OcrPageCallback | None = None,
) -> dict[str, Any]:
    """将 PDF 指定页码渲染为 PNG 并执行视觉 OCR，合并写回 sidecar 与数据库状态。"""
    conf = get_config()
    if not conf.ATTACHMENT_OCR_ENABLED:
        raise CustomException(status_code=400, detail="服务端未开启附件 OCR 功能（ATTACHMENT_OCR_ENABLED=False）", custom_code=10005)

    ext = Path(att.filename).suffix.lower()
    if ext != ".pdf" and att.mime_type != "application/pdf":
        raise CustomException(status_code=400, detail="仅支持对 PDF 附件执行分页 OCR 识别", custom_code=10005)

    disk_path = _resolve_upload_disk_path(att.storage_rel_path)
    if not disk_path.is_file():
        raise CustomException(status_code=404, detail="附件源文件不存在", custom_code=10002)

    try:
        import pymupdf  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CustomException(status_code=500, detail="服务端未安装 PyMuPDF，无法渲染 PDF 页面", custom_code=10005) from exc

    model_cfg: dict[str, Any] | None = None
    if ocr_page_fn is None:
        model_cfg = await _resolve_vision_model_cfg(db, preferred_model_cfg=preferred_model_cfg)
        if not model_cfg:
            raise CustomException(
                status_code=400,
                detail="未找到已启用的视觉模型（Vision），请先在「模型管理」启用一个支持视觉理解的模型后再执行 OCR",
                custom_code=10005,
            )

    raw_bytes = disk_path.read_bytes()
    doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
    try:
        total_pages = int(doc.page_count)
        if total_pages <= 0:
            raise CustomException(status_code=400, detail="PDF 文档为空（0 页）", custom_code=10005)
        p1 = max(1, min(int(start_page or 1), total_pages))
        p2 = max(p1, min(int(end_page or p1), total_pages))
        if (p2 - p1 + 1) > max_pages:
            p2 = p1 + max_pages - 1

        rendered_pages: list[tuple[int, bytes]] = []
        for page_no in range(p1, p2 + 1):
            page = doc.load_page(page_no - 1)
            pix = page.get_pixmap(dpi=150)
            rendered_pages.append((page_no, pix.tobytes("png")))
    finally:
        doc.close()

    ocr_results: dict[int, str] = {}
    failed_pages: dict[int, str] = {}
    first_custom_exc: CustomException | None = None
    for page_no, png_bytes in rendered_pages:
        try:
            ocr_results[page_no] = await _invoke_ocr_page_with_timeout(
                page_no,
                png_bytes,
                model_cfg=model_cfg,
                ocr_page_fn=ocr_page_fn,
            )
        except CustomException as exc:
            if first_custom_exc is None:
                first_custom_exc = exc
            failed_pages[page_no] = f"CustomException: {str(exc.detail)[:160]}"
            logger.warning(f"附件 PDF 单页 OCR 失败: attachment_uid={att.attachment_uid}, page={page_no}, err={exc.detail}")
        except Exception as exc:
            failed_pages[page_no] = f"{type(exc).__name__}: {str(exc)[:160]}"
            logger.warning(f"附件 PDF 单页 OCR 失败: attachment_uid={att.attachment_uid}, page={page_no}, err={type(exc).__name__}: {exc}")

    if not ocr_results and failed_pages:
        if first_custom_exc is not None:
            raise first_custom_exc
        raise CustomException(
            status_code=502,
            detail=f"所有目标页面 OCR 均失败（示例：{next(iter(failed_pages.values()))}）",
            custom_code=10005,
        )

    # 将新 OCR 文本合并回现有逐页结构并重建完整文本与目录索引（按附件加锁防并发覆盖）
    async with _get_attachment_ocr_lock(att.attachment_uid):
        old_full_text = read_attachment_full_text(att)
        idx = read_attachment_index(att)
        old_pages = list(idx.get("pages") or [])
        existing_ocr_pages = set(int(p) for p in (idx.get("ocr_pages") or []))
        existing_scanned_pages = set(int(p) for p in (idx.get("scanned_pages") or []))
        pdf_toc = list(idx.get("pdf_toc") or [])

        page_blocks_by_no: dict[int, str] = {}
        for p in old_pages:
            pno = int(p["page"])
            s, e = int(p["start_char"]), int(p["end_char"])
            page_blocks_by_no[pno] = old_full_text[s:e]

        for pno, ocr_text in ocr_results.items():
            page_blocks_by_no[pno] = f"[第 {pno} 页（OCR）]\n{ocr_text}" if ocr_text else f"[第 {pno} 页（OCR 无文字）]"
            existing_ocr_pages.add(pno)
            existing_scanned_pages.discard(pno)

        max_full_chars = max(60_000, int(conf.ATTACHMENT_MAX_FULL_CHARS or 500_000))
        rebuilt_parts: list[str] = []
        rebuilt_pages: list[dict[str, Any]] = []
        cursor = 0
        for pno in range(1, total_pages + 1):
            blk = page_blocks_by_no.get(pno) or f"[第 {pno} 页]"
            if rebuilt_parts:
                cursor += 2
            start_c = cursor
            rebuilt_parts.append(blk)
            cursor += len(blk)
            body_chars = max(0, len(blk.split("\n", 1)[1]) if "\n" in blk else 0)
            rebuilt_pages.append(
                {
                    "page": pno,
                    "start_char": start_c,
                    "end_char": cursor,
                    "chars": body_chars,
                    "is_scanned": pno in existing_scanned_pages,
                    "ocr_done": pno in existing_ocr_pages,
                }
            )

        new_full_text = "\n\n".join(rebuilt_parts).strip()
        truncated = False
        if len(new_full_text) > max_full_chars:
            new_full_text = new_full_text[:max_full_chars]
            truncated = True
            for p in rebuilt_pages:
                p["start_char"] = min(int(p["start_char"]), max_full_chars)
                p["end_char"] = min(int(p["end_char"]), max_full_chars)

        remaining_scanned = sorted(existing_scanned_pages)
        done_ocr = sorted(existing_ocr_pages)
        new_sections = build_sections_index(new_full_text, pages=rebuilt_pages, pdf_toc=pdf_toc)
        new_total_chars = len(new_full_text)
        new_status = "ocr_parsed" if not remaining_scanned else "partial_ocr"

        new_index = {
            "total_chars": new_total_chars,
            "page_count": total_pages,
            "section_count": len(new_sections),
            "is_long_document": new_total_chars > LONG_DOCUMENT_THRESHOLD_CHARS,
            "is_scanned_pdf": bool(remaining_scanned or done_ocr),
            "scanned_pages": remaining_scanned,
            "ocr_pages": done_ocr,
            "truncated": truncated,
            "sections": new_sections,
            "pages": rebuilt_pages,
            "pdf_toc": pdf_toc,
        }
        write_attachment_sidecars(disk_path, new_full_text, new_index)

        db_preview = new_full_text[:_DB_PREVIEW_CHARS]
        if new_total_chars > _DB_PREVIEW_CHARS:
            db_preview += "\n...[正文较长，完整内容已存入分段索引]"
        att.extracted_text = db_preview
        att.extracted_chars = new_total_chars
        att.parse_status = new_status
        await db.commit()
        await db.refresh(att)

    return {
        "ok": True,
        "attachment_uid": att.attachment_uid,
        "filename": att.filename,
        "processed_pages": sorted(ocr_results.keys()),
        "failed_pages": {str(k): v for k, v in failed_pages.items()},
        "remaining_scanned_pages": remaining_scanned,
        "ocr_pages": done_ocr,
        "parse_status": new_status,
        "total_chars": new_total_chars,
        "page_texts": {str(k): v for k, v in ocr_results.items()},
    }


async def ocr_pdf_bytes_pages(
    db: AsyncSession,
    raw_bytes: bytes,
    *,
    page_numbers: list[int],
    max_pages: int = 10,
    preferred_model_cfg: dict[str, Any] | None = None,
    ocr_page_fn: OcrPageCallback | None = None,
) -> dict[int, str]:
    """直接对内存中的 PDF 指定页码列表执行视觉 OCR（供知识库上传扫描件复用）。"""
    conf = get_config()
    if not conf.ATTACHMENT_OCR_ENABLED:
        raise CustomException(status_code=400, detail="服务端未开启视觉 OCR 功能（ATTACHMENT_OCR_ENABLED=False）", custom_code=10005)
    try:
        import pymupdf  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CustomException(status_code=500, detail="服务端未安装 PyMuPDF，无法渲染 PDF 页面", custom_code=10005) from exc

    model_cfg: dict[str, Any] | None = None
    if ocr_page_fn is None:
        model_cfg = await _resolve_vision_model_cfg(db, preferred_model_cfg=preferred_model_cfg)
        if not model_cfg:
            raise CustomException(
                status_code=400,
                detail="未找到已启用的视觉模型（Vision），请先在「模型管理」启用一个支持视觉理解的模型后再开启扫描件 OCR",
                custom_code=10005,
            )

    doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
    try:
        total_pages = int(doc.page_count)
        targets = [p for p in sorted(set(int(x) for x in page_numbers)) if 1 <= p <= total_pages][: max(1, int(max_pages))]
        rendered: list[tuple[int, bytes]] = []
        for pno in targets:
            pix = doc.load_page(pno - 1).get_pixmap(dpi=150)
            rendered.append((pno, pix.tobytes("png")))
    finally:
        doc.close()

    results: dict[int, str] = {}
    failed_pages: dict[int, str] = {}
    first_custom_exc: CustomException | None = None
    for pno, png_bytes in rendered:
        try:
            results[pno] = await _invoke_ocr_page_with_timeout(
                pno,
                png_bytes,
                model_cfg=model_cfg,
                ocr_page_fn=ocr_page_fn,
            )
        except CustomException as exc:
            if first_custom_exc is None:
                first_custom_exc = exc
            failed_pages[pno] = f"CustomException: {str(exc.detail)[:160]}"
            logger.warning(f"知识库 PDF 单页 OCR 失败: page={pno}, err={exc.detail}")
        except Exception as exc:
            failed_pages[pno] = f"{type(exc).__name__}: {str(exc)[:160]}"
            logger.warning(f"知识库 PDF 单页 OCR 失败: page={pno}, err={type(exc).__name__}: {exc}")

    if not results and failed_pages:
        if first_custom_exc is not None:
            raise first_custom_exc
        raise CustomException(
            status_code=502,
            detail=f"所有目标页面 OCR 均失败（示例：{next(iter(failed_pages.values()))}）",
            custom_code=10005,
        )
    return results
