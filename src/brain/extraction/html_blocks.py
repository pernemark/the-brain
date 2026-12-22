"""HTML tokens become blocks, headings and tables (M07-3 decision 9; pure: no I/O).

A skipped or raw-text element with no end tag loses the rest of the file, and a part failure
names its lines.

Skipped with their content: ``head``, the raw-text elements other than ``textarea``, and
``template``, ``noscript``, ``object``, ``svg`` and ``math``. Nothing is fetched or run, no
attribute is read, and the ``hidden`` attribute and CSS are not interpreted, so text a browser
would hide is kept as data (spec D11).

The structure stack holds at most ``MAX_DEPTH`` elements; a tag beyond that adds its text but no
structure. Unclosed and stray tags close at the next boundary.
"""

from __future__ import annotations

from brain.extraction import line_blocks_calc
from brain.extraction.document import Document
from brain.extraction.document_policy import MAX_ELEMENT_CHARS
from brain.extraction.html_table_calc import Table
from brain.extraction.html_text_calc import Text
from brain.extraction.html_tokens_calc import (
    DATA,
    END,
    RAW,
    SKIP,
    START,
    UNCLOSED,
    Token,
    Tokens,
    unescape,
)
from brain.extraction.line_blocks_calc import Builder, line_count

MAX_TAGS = 1_000_000
MAX_DEPTH = 256

_HEADINGS = {f"h{level}": level for level in range(1, 7)}
_BLOCKS = frozenset(
    (
        *("p", "div", "section", "article", "main", "header", "footer", "nav", "aside"),
        *("ul", "ol", "li", "dl", "dt", "dd", "blockquote", "pre", "figure", "figcaption"),
        *("address", "details", "summary", "form", "fieldset", "table"),
        *_HEADINGS,
    )
)
_STRUCTURE = _BLOCKS | {"tr", "td", "th"}
_NESTING = frozenset({"template", "noscript", "object", "svg", "math"})
_FOREIGN = frozenset({"svg", "math"})
_IN_HEAD = frozenset(("title", "base", "link", "meta", "style", "script", "noscript", "template"))
_SPACES = " \t\n\f\r"
# The open elements a start tag closes while they are innermost.
_CLOSES: dict[str, frozenset[str]] = {
    "li": frozenset({"p", "li"}),
    "dt": frozenset({"p", "dt", "dd"}),
    "dd": frozenset({"p", "dt", "dd"}),
    "tr": frozenset({"p", "td", "th", "tr"}),
    "td": frozenset({"p", "td", "th"}),
    "th": frozenset({"p", "td", "th"}),
    **{name: frozenset({"p", *_HEADINGS}) for name in _HEADINGS},
}
_PARAGRAPH = frozenset({"p"})


class HtmlPage:
    """Feed it the tokens of one text in order, then finish it."""

    def __init__(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self._text = tokens.text
        self.builder = Builder(line_count(tokens.text))
        self._line = 1
        self._tags = 0
        self._stack: list[str] = []
        self._open: dict[str, int] = {}
        self._beyond: dict[str, int] = {}
        self._headings: list[int] = []
        self._block = Text()
        self._table = Table(self.builder)
        self._head = False
        self._body = False
        self._textarea = False
        self._skip = ""  # the name of the skipped element the page is in
        self._skip_depth = 0
        self._skip_line = 0
        self._tag_line = 0  # where the last start tag began
        self._unclosed = 0  # where a raw-text element without an end tag began

    def feed(self, token: Token) -> bool:
        """False once the document is full."""
        kind = token.kind
        if kind == DATA or (kind == RAW and self._textarea):
            self._data(token)
        elif kind in (START, END):
            self._tags += 1
            if self._tags > MAX_TAGS:
                self._close_all()
                self.builder.stop(self._line)
                return False
            if kind == START:
                self._tag_line = self._line
                self._start(token)
            else:
                self._end(token)
            self._tokens.foreign = self._skip in _FOREIGN
        elif kind == UNCLOSED:
            self._unclosed = self._tag_line
        elif kind not in (RAW, SKIP):
            raise AssertionError("unknown token")
        self._line += self._text.count("\n", token.start, token.end)
        return self.builder.stopped is None

    def finish(self) -> Document:
        if self.builder.stopped is None:
            self._close_all()
            lost = self._skip_line if self._skip else self._unclosed  # a skip began first
            if lost:
                self.builder.unreadable(lost)
        return self.builder.document()

    def _close_all(self) -> None:
        while self._stack:
            self._pop()
        self._flush()

    def _data(self, token: Token) -> None:
        if self._skip or self._head:
            return
        raw = self._text[token.start : token.end]
        text = unescape(raw)
        target = self._table.cell or self._block
        if target.size + len(text) > MAX_ELEMENT_CHARS:
            if target is self._block:
                self._flush()
                target = self._block
            else:
                self._table.new_cell()
                target = self._table.cell or self._block
        target.add(text, self._textarea or self._open.get("pre", 0) > 0)
        leading = len(raw) - len(raw.lstrip(_SPACES))
        if leading < len(raw):
            first = self._line + raw.count("\n", 0, leading)
            last = first + raw.count("\n", leading, len(raw.rstrip(_SPACES)))
            level = self._headings[-1] if self._headings and not self._open.get("table") else None
            target.stands(first, last, level)
            if last > line_blocks_calc.LINE_LIMIT:
                self.builder.stop(first)

    def _flush(self) -> None:
        block = self._block
        if not block.size:
            return
        self._block = Text()
        if block.first is None:
            return
        text = block.value()
        if not text.strip():
            return
        if block.level is None:
            self.builder.add("text", block.first, block.last, text)
        else:
            self.builder.heading(block.level, block.first, block.last, text)

    def _boundary(self) -> None:
        if self._table.cell is None:
            self._flush()
        else:
            self._table.cell.space()

    def _start(self, token: Token) -> None:
        name = token.name
        complete = token.self_closing and name in _FOREIGN
        if self._skip:
            if name == self._skip and not complete:
                self._skip_depth += 1
            return
        if self._head:
            if name in _IN_HEAD:
                if name in _NESTING:
                    self._enter_skip(name)
                return
            self._head, self._body = False, True
        if name == "head":
            self._head = not self._body
            return
        if name not in _IN_HEAD and name != "html":
            self._body = True
        if name in _NESTING:
            if not complete:
                self._enter_skip(name)
        elif name == "textarea":
            self._textarea = True
        elif name == "br":
            (self._table.cell or self._block).line_break()
        elif name == "hr":
            self._boundary()
        elif name in _STRUCTURE:
            self._push(name)

    def _enter_skip(self, name: str) -> None:
        self._skip, self._skip_depth, self._skip_line = name, 1, self._line

    def _end(self, token: Token) -> None:
        name = token.name
        if self._skip:
            if name == self._skip:
                self._skip_depth -= 1
                if not self._skip_depth:
                    self._skip = ""
        elif self._head:
            if name == "head":
                self._head, self._body = False, True
        elif name == "textarea":
            self._textarea = False
        elif name == "br":
            (self._table.cell or self._block).line_break()
        elif name in _HEADINGS and self._headings:
            while self._pop() not in _HEADINGS:
                pass
        elif name in _STRUCTURE:
            self._close(name)

    def _push(self, name: str) -> None:
        closes = _CLOSES.get(name, _PARAGRAPH)
        while self._stack and self._stack[-1] in closes:
            self._pop()
        if len(self._stack) >= MAX_DEPTH:
            self._beyond[name] = self._beyond.get(name, 0) + 1
            return
        self._boundary()
        self._stack.append(name)
        self._open[name] = self._open.get(name, 0) + 1
        if name in _HEADINGS:
            self._headings.append(_HEADINGS[name])
        elif self._open.get("table") == 1:
            if name == "tr":
                self._table.new_row()
            elif name in ("td", "th"):
                self._table.new_cell()

    def _pop(self) -> str:
        name = self._stack.pop()
        self._open[name] -= 1
        if name in ("td", "th") and self._open.get("table") == 1:
            self._table.end_cell()
            return name
        self._boundary()
        if name in _HEADINGS:
            self._headings.pop()
        elif name == "table" and not self._open[name]:
            self._table.close()
        return name

    def _close(self, name: str) -> None:
        if self._beyond.get(name):
            self._beyond[name] -= 1
        elif self._open.get(name):
            while self._pop() != name:
                pass
        else:
            self._boundary()
