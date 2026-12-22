"""The parser target of ``tika_xhtml``: the blocks of the body and where each was (M07-4 decisions 6
and 7; pure: no I/O, no parser).

It is fed elements and character data in document order and collects one :class:`Block` for each
heading, paragraph or table, with the page, slide and notes it was in. ``head``, ``script``,
``style`` and ``object`` are dropped. No tree is built.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from brain.extraction.document_policy import (
    MAX_DOCUMENT_CHARS,
    MAX_ELEMENT_CHARS,
    MAX_ELEMENTS,
    MAX_TABLE_CELLS,
)

MAX_DEPTH = 256
"""Elements nested deeper than this add text but no structure."""
_SKIPPED = frozenset({"head", "script", "style", "object"})
_HEADINGS = {f"h{level}": level for level in range(1, 7)}
_BLOCKS = frozenset({*_HEADINGS, "p", "li", "pre", "blockquote", "div", "dt", "dd"})
_SLIDE_CLASSES = frozenset({"slide", "slide-content"})
_NOTES_CLASSES = frozenset({"notes", "slide-notes"})
_SPACE = " \t\r\n"


@dataclass(frozen=True, slots=True)
class Block:
    """One block, with where it was. ``text`` is ``None`` for one over ``MAX_ELEMENT_CHARS``."""

    text: str | None
    level: int | None
    rows: tuple[tuple[str, ...], ...] | None
    page: int | None
    pages_seen: int
    slide: int | None
    slides_seen: int
    notes: bool


class _Buffer:
    """Character data of one block or cell, kept to a little over the element bound."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.size = 0
        self.over = False

    def add(self, data: str) -> None:
        if not self.parts:
            data = data.lstrip(_SPACE)
        if not data or self.over:
            return
        self.size += len(data)
        if self.size > MAX_ELEMENT_CHARS * 2:
            self.over = True
        else:
            self.parts.append(data)

    def take(self) -> str | None:
        """The stripped text (``""`` if blank), or ``None`` if it is over the bound."""
        text = "".join(self.parts).strip()
        over = self.over or len(text) > MAX_ELEMENT_CHARS
        self.parts, self.size, self.over = [], 0, False
        return None if over else text


class _Table:
    """The rows and cells of the outermost open table; a nested one joins its cell."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, ...]] = []
        self.row: list[str] | None = None
        self.cell: _Buffer | None = None
        self.cells = 0
        self.characters = 0
        self.over = False
        self.nested = 0

    def start(self, name: str) -> None:
        if name == "table":
            self.nested += 1
        elif not self.nested and name == "tr":
            self.end_row()
            self.row = []
        elif not self.nested and name in ("td", "th"):
            self.end_cell()
            self.cell = _Buffer()
        elif name in _BLOCKS or name in ("tr", "td", "th"):
            self.separate()

    def end(self, name: str) -> bool:
        """True when the outermost table is closed."""
        if name == "table":
            if not self.nested:
                self.end_row()
                return True
            self.nested -= 1
        elif not self.nested and name == "tr":
            self.end_row()
        elif not self.nested and name in ("td", "th"):
            self.end_cell()
        elif name in _BLOCKS:
            self.separate()
        return False

    def data(self, data: str) -> None:
        if self.cell is None:
            if not data.strip():
                return
            self.cell = _Buffer()  # text outside every cell gets a cell of its own
        self.cell.add(data)

    def separate(self) -> None:
        if self.cell is not None and self.cell.parts:
            self.cell.add("\n")

    def end_cell(self) -> None:
        if self.cell is None:
            return
        text = self.cell.take()
        self.cell = None
        self.cells += 1
        self.characters += len(text or "")
        limit = self.cells > MAX_TABLE_CELLS or self.characters > MAX_DOCUMENT_CHARS
        if text is None or limit:
            self.over = True
        if self.over:
            return
        if self.row is None:
            self.row = []
        self.row.append(text or "")

    def end_row(self) -> None:
        self.end_cell()
        if self.row:
            self.rows.append(tuple(self.row))
        self.row = None


class Reader:
    """The parser target: it collects the blocks of the body."""

    def __init__(self, numbered: str | None) -> None:
        """``numbered`` is ``paged`` or ``slides`` when the document has pages or slides of its
        own (``tika_policy.numbered_layout``); otherwise no ``div`` is read as one."""
        self._numbered = numbered
        self._embedded = 0  # open ``package-entry`` wrappers
        self._attached = False  # an attachment began: what follows is not the document's
        self.blocks: list[Block] = []
        self.cut: Block | None = None
        self.pages = 0
        self.slides = 0
        self._characters = 0
        self._page: int | None = None
        self._slide: int | None = None
        self._notes = False
        self._skip = 0
        self._depth = 0
        self._frames: list[tuple[str, object]] = []
        self._kinds: list[int | None] = []  # the heading level of each open block, else None
        self._text = _Buffer()
        self._table: _Table | None = None

    def start(self, tag: str, attrib: Mapping[str, str]) -> None:
        name = tag.rpartition("}")[2]
        if self._skip or name in _SKIPPED:
            self._skip += 1
            return
        self._depth += 1
        if self._depth > MAX_DEPTH:
            return
        if self._table is not None:
            self._table.start(name)
            self._frames.append((name, "table"))
            return
        self._frames.append((name, self._open(name, attrib)))

    def _open(self, name: str, attrib: Mapping[str, str]) -> object:
        """What closing this element has to undo."""
        if name == "table":
            self._flush()
            self._table = _Table()
            return "table"
        if name == "div":
            role = self._open_container(set(attrib.get("class", "").split()), attrib)
            if role is not None:
                return role
        if name in _BLOCKS:
            self._flush()
            self._kinds.append(_HEADINGS.get(name))
            return "block"
        return None

    def _open_container(self, classes: set[str], attrib: Mapping[str, str]) -> object:
        """A page, slide or notes ``div`` of the document itself. One inside a page or slide, or
        of an embedded document, is not one: its text is handled as the text around it."""
        outside = self._page is None and self._slide is None
        if "package-entry" in classes:
            self._flush()
            self._kinds.append(None)
            self._embedded += 1
            return "embedded"
        if "embedded" in classes and attrib.get("source") == "attachment" and outside:
            self._attached = True
        own = not self._embedded and not self._attached
        if self._numbered == "paged" and "page" in classes and own and self._page is None:
            self._flush()
            self.pages += 1
            self._page = self.pages
            return "page"
        if self._numbered != "slides":
            return None
        if classes & _SLIDE_CLASSES and own and self._slide is None:
            self._flush()
            self.slides += 1
            self._slide = self.slides
            return "slide"
        if classes & _NOTES_CLASSES and own and self.slides and not self._notes:
            self._flush()
            outer, self._slide = self._slide, self._slide or self.slides
            self._notes = True
            return ("notes", outer)
        return None

    def end(self, tag: str) -> None:
        if self._skip:
            self._skip -= 1
            return
        self._depth -= 1
        if self._depth >= MAX_DEPTH:
            return
        name, role = self._frames.pop()
        if role == "table":
            assert self._table is not None
            if self._table.end(name):
                self._close_table(self._table)
            return
        if role is None:
            return
        self._flush()
        if role == "block":
            self._kinds.pop()
        elif role == "embedded":
            self._kinds.pop()
            self._embedded -= 1
        elif role == "page":
            self._page = None
        elif role == "slide":
            self._slide = None
        elif type(role) is tuple:
            self._slide, self._notes = role[1], False

    def data(self, data: str) -> None:
        if self._skip:
            return
        if self._table is not None:
            self._table.data(data)
        else:
            self._text.add(data)

    def close(self) -> None:
        self._flush()

    def _close_table(self, table: _Table) -> None:
        self._table = None
        if table.over:
            self._add(None, None, None, 0)
        elif any(cell for row in table.rows for cell in row):
            self._add("", None, tuple(table.rows), table.characters)

    def _flush(self) -> None:
        text = self._text.take()
        if text != "":
            level = self._kinds[-1] if self._kinds else None
            self._add(text, level, None, len(text or ""))

    def _add(
        self,
        text: str | None,
        level: int | None,
        rows: tuple[tuple[str, ...], ...] | None,
        characters: int,
    ) -> None:
        if self.cut is not None:
            return
        block = Block(
            text, level, rows, self._page, self.pages, self._slide, self.slides, self._notes
        )
        if len(self.blocks) >= MAX_ELEMENTS or self._characters + characters > MAX_DOCUMENT_CHARS:
            self.cut = block
            return
        self.blocks.append(block)
        self._characters += characters
