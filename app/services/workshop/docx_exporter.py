# @Time    : 2026-12-23 09:44:00
# @Author  : yangyuexiong
# @File    : docx_exporter.py

"""长文工坊字数统计、滚动摘要提取、全书 Markdown 合稿与 Word (.docx) 规范排版导出器。"""

from io import BytesIO
import re

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from app.models.base import shanghai_now
from app.models.workshop.workshop_project import WorkshopProject
from app.models.workshop.workshop_section import WorkshopSection

DOCX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_DOC_TYPE_LABELS: dict[str, str] = {
    "book": "技术专著 / 长篇书籍",
    "whitepaper": "企业架构白皮书",
    "handbook": "工程实战手册 / SOP",
    "batch_report": "批量专题研究报告",
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INLINE_TOKEN_RE = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`)")
_ORDERED_LIST_RE = re.compile(r"^\s*\d+[.)]\s+(.+)$")


def _clean_xml_text(text: str) -> str:
    """移除 Word XML 不允许的控制字符，确保 python-docx 序列化永不因非法字符崩溃。"""
    return _XML_CTRL_RE.sub("", text or "")


def count_effective_words(text: str | None) -> int:
    """按中英文混排口径统计有效字词数（每个汉字计 1，每个英文/数字词块计 1）。"""
    if not text:
        return 0
    cjk_count = len(_CJK_RE.findall(text))
    latin_count = len(_LATIN_WORD_RE.findall(text))
    return cjk_count + latin_count


def strip_duplicate_leading_heading(content: str, section_title: str) -> str:
    """若模型输出首行重复写了本节标题（# / ## 标题），则自动去除避免合稿双标题。"""
    clean = (content or "").strip()
    if not clean:
        return ""
    lines = clean.splitlines()
    first = lines[0].strip()
    if first.startswith("#"):
        heading_text = first.lstrip("#").strip()
        norm_head = re.sub(r"[\s:：\-_]+", "", heading_text).lower()
        norm_title = re.sub(r"[\s:：\-_]+", "", (section_title or "").strip()).lower()
        if norm_head and norm_title and (norm_head == norm_title or norm_title in norm_head or norm_head in norm_title):
            return "\n".join(lines[1:]).strip()
    return clean


def build_extractive_section_summary(title: str, content_markdown: str, *, max_chars: int = 320) -> str:
    """从已完成小节正文中提炼紧凑的承上启下滚动记忆摘要（子标题骨架 + 核心论点 + 结尾过渡）。"""
    clean = (content_markdown or "").strip()
    if not clean:
        return f"《{title}》暂无正文。"

    sub_headings: list[str] = []
    paragraphs: list[str] = []
    in_code = False
    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not line:
            continue
        if line.startswith("#"):
            h = line.lstrip("#").strip()
            if h and h != title.strip():
                sub_headings.append(h)
            continue
        if line.startswith("|") or line.startswith("---"):
            continue
        plain = re.sub(r"[*_`>\[\]]+", "", line).strip()
        if len(plain) >= 12:
            paragraphs.append(plain)

    parts: list[str] = []
    if sub_headings:
        parts.append("涵盖要点：" + "、".join(sub_headings[:5]))
    if paragraphs:
        parts.append("核心论述：" + paragraphs[0][:140])
    if len(paragraphs) >= 2:
        parts.append("结尾衔接：" + paragraphs[-1][:110])

    summary = "；".join(parts).strip() or clean[:max_chars]
    if len(summary) > max_chars:
        summary = summary[: max_chars - 1].rstrip() + "…"
    return summary


def compile_project_markdown(project: WorkshopProject, sections: list[WorkshopSection]) -> str:
    """将工程元数据、目录、全局术语表与有序章节正文合稿为结构化 Markdown。"""
    ordered = sorted(sections, key=lambda s: (int(s.section_index or 0), int(s.id or 0)))
    completed_list = [s for s in ordered if (s.content_markdown or "").strip()]
    total_words = sum(count_effective_words(s.content_markdown) for s in completed_list)
    doc_label = _DOC_TYPE_LABELS.get(project.doc_type, project.doc_type)
    now_str = shanghai_now(naive=True).strftime("%Y-%m-%d %H:%M")

    lines: list[str] = [
        f"# {project.title}",
        "",
        f"> 文档类型：{doc_label} ｜ 已完成小节：{len(completed_list)}/{len(ordered)} ｜ 累计字数：约 {total_words:,} 字 ｜ 合稿时间：{now_str}",
        "",
    ]

    if (project.style_guide or "").strip():
        lines.extend(["## 编写定位与规范", "", project.style_guide.strip(), ""])

    lines.append("## 目录")
    lines.append("")
    seen_toc_chapters: set[tuple[int, str]] = set()
    for sec in ordered:
        ch_key = (int(sec.chapter_index or 1), sec.chapter_title)
        if ch_key not in seen_toc_chapters:
            seen_toc_chapters.add(ch_key)
            lines.append(f"- **{sec.chapter_title}**")
        wc = count_effective_words(sec.content_markdown)
        mark = f"（约 {wc:,} 字）" if wc > 0 else "（待撰写）"
        lines.append(f"  - {sec.title} {mark}")
    lines.append("")

    glossary = project.glossary_json if isinstance(project.glossary_json, dict) else {}
    if glossary:
        lines.extend(
            [
                "## 核心术语与规范对照表",
                "",
                "| 术语 / 概念 | 统一定义与约束 |",
                "| --- | --- |",
            ]
        )
        for term, desc in glossary.items():
            safe_term = str(term).replace("|", "\\|").strip()
            safe_desc = str(desc).replace("|", "\\|").replace("\n", " ").strip()
            if safe_term:
                lines.append(f"| {safe_term} | {safe_desc} |")
        lines.append("")

    last_chapter_key: tuple[int, str] | None = None
    for sec in ordered:
        body = strip_duplicate_leading_heading(sec.content_markdown or "", sec.title)
        if not body:
            continue
        ch_key = (int(sec.chapter_index or 1), sec.chapter_title)
        if ch_key != last_chapter_key:
            last_chapter_key = ch_key
            lines.extend(["---", "", f"# {sec.chapter_title}", ""])
        lines.extend([f"## {sec.title}", "", body, ""])

    return "\n".join(lines).strip() + "\n"


def _apply_east_asia_font(run, font_name: str = "PingFang SC") -> None:
    """为 Word Run 补全东亚中文字体映射，避免跨平台打开乱码或退回宋体。"""
    run.font.name = font_name
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        from docx.oxml import OxmlElement

        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), font_name)


def _add_inline_formatted_runs(paragraph, text: str) -> None:
    """解析行内 **加粗** 与 `行内代码` 片段并添加到 Word 段落。"""
    cleaned = _clean_xml_text(text)
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(cleaned):
        if match.start() > pos:
            r = paragraph.add_run(cleaned[pos : match.start()])
            _apply_east_asia_font(r)
        token = match.group(0)
        if token.startswith("**") and token.endswith("**"):
            r = paragraph.add_run(token[2:-2])
            r.bold = True
            _apply_east_asia_font(r)
        elif token.startswith("`") and token.endswith("`"):
            r = paragraph.add_run(token[1:-1])
            r.font.name = "Consolas"
            r.font.size = Pt(9.5)
            r.font.color.rgb = RGBColor(0x1E, 0x3A, 0x8A)
        pos = match.end()
    if pos < len(cleaned):
        r = paragraph.add_run(cleaned[pos:])
        _apply_east_asia_font(r)


def _parse_pipe_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _parse_pipe_row(line)
    if not cells:
        return False
    return all(bool(re.match(r"^:?-{2,}:?$", c.replace(" ", ""))) for c in cells)


def _render_markdown_table(doc: Document, table_lines: list[str]) -> None:
    """将 Markdown 管道表格转换为原生 Word 表格。"""
    if len(table_lines) < 2:
        for ln in table_lines:
            p = doc.add_paragraph()
            _add_inline_formatted_runs(p, ln)
        return

    headers = _parse_pipe_row(table_lines[0])
    body_start = 2 if _is_table_separator(table_lines[1]) else 1
    rows_data = [_parse_pipe_row(ln) for ln in table_lines[body_start:] if ln.strip()]
    col_count = max(len(headers), max((len(r) for r in rows_data), default=0))
    if col_count <= 0:
        return

    table = doc.add_table(rows=1 + len(rows_data), cols=col_count)
    table.style = "Table Grid"
    for c_idx in range(col_count):
        cell_text = _clean_xml_text(headers[c_idx]) if c_idx < len(headers) else ""
        p = table.rows[0].cells[c_idx].paragraphs[0]
        r = p.add_run(cell_text)
        r.bold = True
        r.font.size = Pt(9.5)
        _apply_east_asia_font(r)

    for r_idx, row_vals in enumerate(rows_data, start=1):
        for c_idx in range(col_count):
            cell_text = _clean_xml_text(row_vals[c_idx]) if c_idx < len(row_vals) else ""
            p = table.rows[r_idx].cells[c_idx].paragraphs[0]
            r = p.add_run(cell_text)
            r.font.size = Pt(9.5)
            _apply_east_asia_font(r)


def _render_section_markdown_to_docx(doc: Document, markdown_text: str) -> None:
    """将单个小节 Markdown 内容结构化渲染至 Word 文档对象。"""
    lines = (markdown_text or "").replace("\r\n", "\n").splitlines()
    idx = 0
    total = len(lines)
    while idx < total:
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped:
            idx += 1
            continue

        # 围栏代码块
        if stripped.startswith("```"):
            code_lines: list[str] = []
            idx += 1
            while idx < total and not lines[idx].strip().startswith("```"):
                code_lines.append(_clean_xml_text(lines[idx]))
                idx += 1
            if idx < total:
                idx += 1
            code_p = doc.add_paragraph()
            code_p.paragraph_format.left_indent = Pt(14)
            code_p.paragraph_format.space_before = Pt(4)
            code_p.paragraph_format.space_after = Pt(6)
            run = code_p.add_run("\n".join(code_lines))
            run.font.name = "Consolas"
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x1F, 0x29, 0x37)
            continue

        # Markdown 管道表格
        if stripped.startswith("|") and idx + 1 < total and lines[idx + 1].strip().startswith("|"):
            tbl_lines: list[str] = []
            while idx < total and lines[idx].strip().startswith("|"):
                tbl_lines.append(lines[idx])
                idx += 1
            _render_markdown_table(doc, tbl_lines)
            continue

        # 子标题（### -> Heading 3，#### 及以下 -> Heading 4）
        if stripped.startswith("#"):
            hashes = len(stripped) - len(stripped.lstrip("#"))
            title_txt = _clean_xml_text(stripped.lstrip("#").strip())
            level = min(max(hashes, 3), 4)
            doc.add_heading(title_txt, level=level)
            idx += 1
            continue

        # 分割线
        if re.match(r"^[-*_]{3,}$", stripped):
            idx += 1
            continue

        # 引用块
        if stripped.startswith(">"):
            quote_text = stripped.lstrip(">").strip()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Pt(16)
            _add_inline_formatted_runs(p, quote_text)
            idx += 1
            continue

        # 无序列表
        if stripped.startswith("- ") or stripped.startswith("* "):
            p = doc.add_paragraph(style="List Bullet")
            _add_inline_formatted_runs(p, stripped[2:].strip())
            idx += 1
            continue

        # 有序列表
        ord_m = _ORDERED_LIST_RE.match(stripped)
        if ord_m:
            p = doc.add_paragraph(style="List Number")
            _add_inline_formatted_runs(p, ord_m.group(1).strip())
            idx += 1
            continue

        # 普通正文段落
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        _add_inline_formatted_runs(p, stripped)
        idx += 1


def build_workshop_docx_bytes(project: WorkshopProject, sections: list[WorkshopSection]) -> bytes:
    """将长文工坊全部已完成章节编译为规范排版的 Word (.docx) 二进制字节流。"""
    ordered = sorted(sections, key=lambda s: (int(s.section_index or 0), int(s.id or 0)))
    completed_list = [s for s in ordered if (s.content_markdown or "").strip()]
    total_words = sum(count_effective_words(s.content_markdown) for s in completed_list)
    doc_label = _DOC_TYPE_LABELS.get(project.doc_type, project.doc_type)
    now_str = shanghai_now(naive=True).strftime("%Y-%m-%d %H:%M")

    doc = Document()
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "PingFang SC"
    normal_style.font.size = Pt(10.5)

    # 封面标题与元信息块
    title_h = doc.add_heading(_clean_xml_text(project.title), level=0)
    title_h.paragraph_format.space_after = Pt(10)

    meta_p = doc.add_paragraph()
    meta_run = meta_p.add_run(
        _clean_xml_text(
            f"文档类型：{doc_label}  |  已完成小节：{len(completed_list)}/{len(ordered)}  |  "
            f"累计字数：约 {total_words:,} 字  |  导出时间：{now_str}"
        )
    )
    meta_run.font.size = Pt(9.5)
    meta_run.font.color.rgb = RGBColor(0x4B, 0x55, 0x63)
    _apply_east_asia_font(meta_run)

    if (project.style_guide or "").strip():
        doc.add_heading("编写定位与规范", level=2)
        sg_p = doc.add_paragraph()
        _add_inline_formatted_runs(sg_p, project.style_guide.strip())

    # 目录概览表
    if ordered:
        doc.add_heading("目录总览", level=1)
        toc_table = doc.add_table(rows=1 + len(ordered), cols=3)
        toc_table.style = "Table Grid"
        for idx_col, header_txt in enumerate(["所属章节", "小节标题", "字数"]):
            r = toc_table.rows[0].cells[idx_col].paragraphs[0].add_run(header_txt)
            r.bold = True
            r.font.size = Pt(9.5)
            _apply_east_asia_font(r)
        for row_i, sec in enumerate(ordered, start=1):
            wc = count_effective_words(sec.content_markdown)
            vals = [sec.chapter_title, sec.title, f"{wc:,}" if wc > 0 else "待撰写"]
            for col_i, val in enumerate(vals):
                r = toc_table.rows[row_i].cells[col_i].paragraphs[0].add_run(_clean_xml_text(val))
                r.font.size = Pt(9.5)
                _apply_east_asia_font(r)

    # 全局术语对照表
    glossary = project.glossary_json if isinstance(project.glossary_json, dict) else {}
    if glossary:
        doc.add_heading("核心术语与规范对照表", level=1)
        g_items = [(str(k).strip(), str(v).strip()) for k, v in glossary.items() if str(k).strip()]
        if g_items:
            g_tbl = doc.add_table(rows=1 + len(g_items), cols=2)
            g_tbl.style = "Table Grid"
            for ci, h_txt in enumerate(["术语 / 概念", "统一定义与约束"]):
                r = g_tbl.rows[0].cells[ci].paragraphs[0].add_run(h_txt)
                r.bold = True
                r.font.size = Pt(9.5)
                _apply_east_asia_font(r)
            for ri, (term, desc) in enumerate(g_items, start=1):
                for ci, val in enumerate([term, desc]):
                    r = g_tbl.rows[ri].cells[ci].paragraphs[0].add_run(_clean_xml_text(val))
                    r.font.size = Pt(9.5)
                    _apply_east_asia_font(r)

    # 逐章逐节渲染正文
    last_chapter_key: tuple[int, str] | None = None
    for sec in ordered:
        body = strip_duplicate_leading_heading(sec.content_markdown or "", sec.title)
        if not body:
            continue
        ch_key = (int(sec.chapter_index or 1), sec.chapter_title)
        if ch_key != last_chapter_key:
            doc.add_page_break()
            last_chapter_key = ch_key
            doc.add_heading(_clean_xml_text(sec.chapter_title), level=1)
        doc.add_heading(_clean_xml_text(sec.title), level=2)
        _render_section_markdown_to_docx(doc, body)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()
