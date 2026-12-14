# @Time    : 2026-12-14 23:30:00
# @Author  : yangyuexiong
# @File    : text_sanitizer.py

"""清洗大模型流式与终态文本中泄漏的底层工具调用/思考/轮次协议标签，同时完整保留 Markdown 代码块与行内代码内容。"""

import re

PROTOCOL_TAGS: tuple[str, ...] = (
    "<tool_call>",
    "</tool_call>",
    "<tool_calls>",
    "</tool_calls>",
    "<|tool_call|>",
    "<|/tool_call|>",
    "<|tool_call_start|>",
    "<|tool_call_end|>",
    "<|tool_calls_section_begin|>",
    "<|tool_calls_section_end|>",
    "<｜tool▁call▁begin｜>",
    "<｜tool▁call▁end｜>",
    "<｜tool▁calls▁begin｜>",
    "<｜tool▁calls▁end｜>",
    "<tool_response>",
    "</tool_response>",
    "<|tool_response|>",
    "<|/tool_response|>",
    "<function_calls>",
    "</function_calls>",
    "</function>",
    "</parameter>",
    "</invoke>",
    "<think>",
    "</think>",
    "<thought>",
    "</thought>",
    "<|im_end|>",
    "<|im_start|>",
    "<|endoftext|>",
    "<|eot_id|>",
    "<|end_of_text|>",
    "<｜end▁of▁sentence｜>",
    "<｜begin▁of▁sentence｜>",
)

_PROTOCOL_TAGS_LOWER: tuple[str, ...] = tuple(t.lower() for t in PROTOCOL_TAGS)
_PROTOCOL_TAG_SET: frozenset[str] = frozenset(_PROTOCOL_TAGS_LOWER)

_CODE_SEGMENT_RE = re.compile(
    r"^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?\n[ \t]{0,3}\1[ \t]*(?=\r?\n|$)|`[^`\n]+`",
    flags=re.MULTILINE,
)

_EMPTY_THINK_BLOCK_RE = re.compile(
    r"<(?:think|thought)>\s*</(?:think|thought)>[ \t]*\r?\n?",
    flags=re.IGNORECASE,
)
_COMPLETE_TOOL_CALL_BLOCK_RE = re.compile(
    r"<tool_call>\s*(?:\{[\s\S]*?\}|<function=[\s\S]*?</function>)\s*</tool_call>[ \t]*\r?\n?",
    flags=re.IGNORECASE,
)
_COMPLETE_TOOL_CALLS_BLOCK_RE = re.compile(
    r"<tool_calls>\s*\[[\s\S]*?\]\s*</tool_calls>[ \t]*\r?\n?",
    flags=re.IGNORECASE,
)
_COMPLETE_XML_FUNCTION_BLOCK_RE = re.compile(
    r"<function=[^>\n]+>[\s\S]*?</function>[ \t]*\r?\n?",
    flags=re.IGNORECASE,
)
_COMPLETE_XML_INVOKE_BLOCK_RE = re.compile(
    r"<invoke\b[^>\n]*>[\s\S]*?</invoke>[ \t]*\r?\n?",
    flags=re.IGNORECASE,
)
_ORPHAN_PROTOCOL_TAG_RE = re.compile(
    r"(?:"
    + "|".join(re.escape(tag) for tag in PROTOCOL_TAGS)
    + r")[ \t]*\r?\n?",
    flags=re.IGNORECASE,
)
_MULTI_BLANK_LINES_RE = re.compile(r"\n{3,}")


def _is_protocol_tag_prefix(candidate_lower: str) -> bool:
    """判断小写候选串是否为任意已知协议标签的前缀。"""
    return any(tag.startswith(candidate_lower) for tag in _PROTOCOL_TAGS_LOWER)


class StreamingProtocolTagFilter:
    """面向 SSE 增量流的有状态协议标签过滤器。

    特性：
    1. 支持跨 chunk 切分（例如 `"<tool"` + `"_call>"`、`<think>` + `</think>`、`<|im_end|>`）精准识别并丢弃；
    2. 对未闭合孤立标签仅丢弃标签本身，绝不吞掉后续正常正文；
    3. 仅在遇到已知标签前缀时做最小缓冲，对 `"a < b"` / `"<div>"` 零丢失、近零延迟透传；
    4. 自动识别 3+ 反引号/波浪线围栏代码块与行内反引号代码，代码块内的协议示例原样保留；
    5. 首次可见正文输出前自动忽略前导纯空白，中段剔除标签后自动抑制多余三连空行。
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """重置过滤器内部状态（用于流式重试）。"""
        self._pending: str = ""
        self._has_emitted_visible: bool = False
        self._just_stripped_tag: bool = False
        self._absorbed_tag_newline: bool = False
        self._trailing_newlines: int = 0
        self._in_fence: bool = False
        self._fence_char: str = ""
        self._fence_len: int = 0
        self._in_fence_delimiter_run: bool = False
        self._in_inline_code: bool = False
        self._at_line_start: bool = True
        self._line_fence_buf: str = ""

    def _mark_tag_stripped(self) -> None:
        self._just_stripped_tag = True
        self._absorbed_tag_newline = False

    def _emit_char(self, ch: str, out: list[str]) -> None:
        """输出单字符并同步维护前导空白、连续空行抑制与 Markdown 代码上下文状态。"""
        if self._just_stripped_tag:
            if ch == "\r":
                return
            if ch == "\n":
                if not self._absorbed_tag_newline:
                    self._absorbed_tag_newline = True
                    return
                if self._trailing_newlines >= 2:
                    return
            elif ch in (" ", "\t") and not self._absorbed_tag_newline:
                return
            else:
                self._just_stripped_tag = False
                self._absorbed_tag_newline = False

        if not self._has_emitted_visible:
            if ch.isspace():
                return
            self._has_emitted_visible = True

        out.append(ch)
        if ch == "\n":
            self._trailing_newlines += 1
        elif ch != "\r":
            self._trailing_newlines = 0

        if ch == "\n":
            self._at_line_start = True
            self._line_fence_buf = ""
            self._in_fence_delimiter_run = False
            if not self._in_fence:
                self._in_inline_code = False
            return

        if self._in_fence_delimiter_run:
            if ch == self._fence_char:
                if self._in_fence:
                    self._fence_len += 1
                return
            self._in_fence_delimiter_run = False
            if not self._in_fence:
                self._fence_char = ""

        if self._at_line_start:
            if ch == " " and len(self._line_fence_buf) < 3 and not self._line_fence_buf.strip():
                self._line_fence_buf += ch
                return
            if ch in ("`", "~"):
                stripped_prev = self._line_fence_buf.lstrip(" ")
                if not stripped_prev or stripped_prev[0] == ch:
                    self._line_fence_buf += ch
                    stripped = self._line_fence_buf.lstrip(" ")
                    if not self._in_fence:
                        if len(stripped) == 3:
                            self._in_fence = True
                            self._fence_char = ch
                            self._fence_len = 3
                            self._in_fence_delimiter_run = True
                            self._in_inline_code = False
                            self._at_line_start = False
                            self._line_fence_buf = ""
                            return
                        if ch == "`":
                            self._in_inline_code = not self._in_inline_code
                        return
                    if ch == self._fence_char and len(stripped) >= self._fence_len:
                        self._in_fence = False
                        self._fence_len = 0
                        self._in_fence_delimiter_run = True
                        self._in_inline_code = False
                        self._at_line_start = False
                        self._line_fence_buf = ""
                        return
                    return
                self._at_line_start = False
                self._line_fence_buf = ""
            else:
                self._at_line_start = False
                self._line_fence_buf = ""

        if not self._in_fence and ch == "`":
            self._in_inline_code = not self._in_inline_code

    def _drain_non_prefix(self, out: list[str]) -> None:
        """当缓冲串不再匹配任何标签前缀时，将头部安全字符立即刷出，同时保留尾部可能的新前缀。"""
        while self._pending:
            low = self._pending.lower()
            if low in _PROTOCOL_TAG_SET:
                self._pending = ""
                self._mark_tag_stripped()
                return
            if _is_protocol_tag_prefix(low):
                return
            ch = self._pending[0]
            self._pending = self._pending[1:]
            self._emit_char(ch, out)

    def feed(self, chunk: str) -> str:
        """处理一段新增流式文本并返回可安全发送给前端的清洗后增量。"""
        if not chunk:
            return ""
        out: list[str] = []
        for ch in chunk:
            if self._in_fence or self._in_inline_code:
                if self._pending:
                    for p in self._pending:
                        self._emit_char(p, out)
                    self._pending = ""
                self._emit_char(ch, out)
                continue

            if self._pending or ch == "<":
                self._pending += ch
                low = self._pending.lower()
                if low in _PROTOCOL_TAG_SET:
                    self._pending = ""
                    self._mark_tag_stripped()
                elif not _is_protocol_tag_prefix(low):
                    self._drain_non_prefix(out)
                continue

            self._emit_char(ch, out)

        return "".join(out)

    def on_tool_call_boundary(self) -> str:
        """在结构化 ToolCallPart 启动边界调用：丢弃紧贴工具调用前的残缺协议标签前缀（如 "<tool"）。"""
        if not self._pending:
            return ""
        low = self._pending.lower()
        if _is_protocol_tag_prefix(low):
            self._pending = ""
            self._mark_tag_stripped()
            return ""
        return self.flush()

    def flush(self) -> str:
        """在流结束或分段边界刷出剩余非标签缓冲字符。"""
        if not self._pending:
            return ""
        low = self._pending.lower()
        if low in _PROTOCOL_TAG_SET:
            self._pending = ""
            return ""
        out: list[str] = []
        for ch in self._pending:
            self._emit_char(ch, out)
        self._pending = ""
        return "".join(out)


def _clean_prose_segment(seg: str) -> str:
    cleaned = _EMPTY_THINK_BLOCK_RE.sub("", seg)
    cleaned = _COMPLETE_TOOL_CALL_BLOCK_RE.sub("", cleaned)
    cleaned = _COMPLETE_TOOL_CALLS_BLOCK_RE.sub("", cleaned)
    cleaned = _COMPLETE_XML_FUNCTION_BLOCK_RE.sub("", cleaned)
    cleaned = _COMPLETE_XML_INVOKE_BLOCK_RE.sub("", cleaned)
    cleaned = _ORPHAN_PROTOCOL_TAG_RE.sub("", cleaned)
    return _MULTI_BLANK_LINES_RE.sub("\n\n", cleaned)


def sanitize_llm_output_text(text: str | None) -> str:
    """对完整助手文本或思考文本执行协议标签清洗，保留围栏代码块（含 4+ 反引号嵌套）与行内代码中的原始内容。"""
    if not text:
        return ""
    cleaned_parts: list[str] = []
    last_end = 0
    for match in _CODE_SEGMENT_RE.finditer(text):
        start, end = match.span()
        if start > last_end:
            cleaned_parts.append(_clean_prose_segment(text[last_end:start]))
        cleaned_parts.append(match.group(0))
        last_end = end
    if last_end < len(text):
        cleaned_parts.append(_clean_prose_segment(text[last_end:]))
    return "".join(cleaned_parts).lstrip("\r\n")
