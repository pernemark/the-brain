"""The text of one block and the rows of one table of an answer of Tika, as ``tika_blocks_calc``
collects them (M07-4 decision 6; pure: no I/O)."""

from __future__ import annotations

from brain.extraction.document_policy import (
    MAX_DOCUMENT_CHARS,
    MAX_ELEMENT_CHARS,
    MAX_TABLE_CELLS,
)

HEADINGS = {f"h{level}": level for level in range(1, 7)}
BLOCKS = frozenset({*HEADINGS, "p", "li", "pre", "blockquote", "div", "dt", "dd"})
_SPACE = " \t\r\n"


class Buffer:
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


class Table:
    """The rows and cells of the outermost open table; a nested one joins its cell."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, ...]] = []
        self.row: list[str] | None = None
        self.cell: Buffer | None = None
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
            self.cell = Buffer()
        elif name in BLOCKS or name in ("tr", "td", "th"):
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
        elif name in BLOCKS:
            self.separate()
        return False

    def data(self, data: str) -> None:
        if self.cell is None:
            if not data.strip():
                return
            self.cell = Buffer()  # text outside every cell gets a cell of its own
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
