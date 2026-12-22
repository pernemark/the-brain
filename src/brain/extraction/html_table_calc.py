"""One HTML table as it is gathered (M07-3 decision 9; pure: no I/O)."""

from __future__ import annotations

from brain.extraction.document_policy import MAX_TABLE_CELLS
from brain.extraction.html_text_calc import Text
from brain.extraction.line_blocks_calc import Builder


class Table:
    """The rows and cells of the outermost open table. A table with more than
    ``MAX_TABLE_CELLS`` cells goes on as another element, so nothing of it is cut."""

    def __init__(self, builder: Builder) -> None:
        self._builder = builder
        self.cell: Text | None = None
        self._start()

    def _start(self) -> None:
        self._rows: list[tuple[str, ...]] = []
        self._row: list[str] = []
        self._cells = 0
        self._first: int | None = None
        self._last = 0

    def new_cell(self) -> None:
        self.end_cell()
        self.cell = Text()

    def end_cell(self) -> None:
        cell, self.cell = self.cell, None
        if cell is None:
            return
        if self._cells >= MAX_TABLE_CELLS:
            self.close()
        self._row.append(cell.value())
        self._cells += 1
        if cell.first is not None:
            self._first = cell.first if self._first is None else min(self._first, cell.first)
            self._last = max(self._last, cell.last)

    def new_row(self) -> None:
        self.end_cell()
        if self._row:
            self._rows.append(tuple(self._row))
            self._row = []

    def close(self) -> None:
        """Add the table; one with no non-empty cell is left out."""
        self.new_row()
        if self._first is not None and any(cell for row in self._rows for cell in row):
            self._builder.add("table", self._first, self._last, "", tuple(self._rows))
        self._start()
