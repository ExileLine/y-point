# -*- coding: utf-8 -*-
# @Time    : 2026-10-27 16:48:10
# @Author  : yangyuexiong
# @File    : attachment_text.py

"""从已授权的上传文件中提取有界的模型参考文本。"""

import io
from html.parser import HTMLParser

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.core.config import get_config
from app.services.knowledge.knowledge_formats import PPTX_MEDIA_TYPE
from app.services.knowledge.knowledge_slides import parse_pptx_knowledge


def context_max_bytes() -> int:
    """读取附件正文及元数据的合计字节预算。"""
    return get_config().ATTACHMENT_CONTEXT_MAX_BYTES


CONTEXT_MEDIA_TYPES = frozenset(
    {
        "text/plain",
        "text/markdown",
        "application/pdf",
        PPTX_MEDIA_TYPE,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    },
)
GENERATED_CONTEXT_MEDIA_TYPES = CONTEXT_MEDIA_TYPES | frozenset({"text/markdown", "text/html", "text/csv", "application/json"})


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        """初始化 HTML 文本收集器和脚本样式跳过计数。"""
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        """跳过脚本与样式内容，并为块级 HTML 标签追加换行。"""
        if tag in {"script", "style"}:
            self.skip += 1
        elif tag in {"p", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.lines.append("\n")

    def handle_endtag(self, tag: str) -> None:
        """结束脚本或样式跳过区间，并保留块级标签换行。"""
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1
        elif tag in {"p", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.lines.append("\n")

    def handle_data(self, data: str) -> None:
        """收集脚本和样式区间之外的 HTML 文本。"""
        if not self.skip:
            self.lines.append(data)


def _bounded_text(lines, max_bytes: int) -> str:
    """收集文档非空行，拒绝空文本、过多行或超过字节上限的内容。"""
    collected = []
    size = 0
    for index, line in enumerate(lines):
        if index >= 5000:
            raise ValueError("文档内容超过行数上限")
        line = line.strip()
        if not line:
            continue
        size += len(line.encode("utf-8")) + (1 if collected else 0)
        if size > max_bytes:
            raise ValueError(f"文档提取文本超过 {max_bytes / (1024 * 1024):g} MiB 上限")
        collected.append(line)
    if not collected:
        raise ValueError("文档没有可提取的文本")
    return "\n".join(collected)


def extract_context_text(content: bytes, media_type: str, *, max_bytes: int | None = None) -> str:
    """提取有界文本上下文；不默默截断未读完的文档。"""
    byte_limit = max_bytes if max_bytes is not None else context_max_bytes()
    if media_type in {"text/plain", "text/markdown", "text/csv", "application/json"}:
        return _bounded_text(content.decode("utf-8").splitlines(), byte_limit)
    if media_type == "text/html":
        parser = _HTMLText()
        parser.feed(content.decode("utf-8"))
        return _bounded_text("".join(parser.lines).splitlines(), byte_limit)
    if media_type == PPTX_MEDIA_TYPE:
        parsed = parse_pptx_knowledge(content)

        def slide_lines():
            """按页码和正文、备注身份标记可见文字，保留表格的行列标签。"""
            yield "PPTX 内容提取：按对象顺序读取可见页；图片、图表及嵌入对象未作语义识别。"
            if parsed.metadata.get("hidden_slides"):
                yield "隐藏幻灯片已排除。"
            heading = None
            for block in parsed.blocks:
                if block["heading"] != heading:
                    heading = block["heading"]
                    yield heading
                yield from parsed.text[block["start"] : block["end"]].splitlines()

        return _bounded_text(slide_lines(), byte_limit)
    if media_type == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(content), strict=True)
        except PdfReadError as exc:
            raise ValueError("PDF 文件无法解析") from exc
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 50:
            raise ValueError("PDF 已加密、为空或超过 50 页")
        try:
            lines = (line for page in reader.pages for line in (page.extract_text() or "").splitlines())
            return _bounded_text(lines, byte_limit)
        except PdfReadError as exc:
            raise ValueError("PDF 文件无法提取文本") from exc
    if media_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        document = Document(io.BytesIO(content))

        def document_lines():
            """按 DOCX 段落和表格顺序产出可供模型读取的文本行。"""
            for block in document.iter_inner_content():
                if isinstance(block, Paragraph):
                    yield block.text
                elif isinstance(block, Table):
                    for row in block.rows:
                        yield "\t".join(cell.text for cell in row.cells)

        return _bounded_text(document_lines(), byte_limit)
    if media_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
        try:
            if not 1 <= len(workbook.worksheets) <= 5:
                raise ValueError("工作表数量超过限制")

            def workbook_lines():
                """按工作表和行遍历 XLSX 内容并产出带表名的文本行。"""
                for sheet in workbook.worksheets:
                    if sheet.max_row > 1000 or sheet.max_column > 100:
                        raise ValueError("工作表行列数超过限制")
                    yield f"[工作表: {sheet.title}]"
                    for row in sheet.iter_rows(values_only=True):
                        yield "\t".join("" if value is None else str(value) for value in row)

            return _bounded_text(workbook_lines(), byte_limit)
        finally:
            workbook.close()
    raise ValueError("附件格式不能作为模型文本上下文")
