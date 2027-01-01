"""The mapping of the slides of the ``docling`` child (M07-5 decisions 4 to 8; it reads the log
records of Docling).

Nothing of Docling is imported here: the child hands over what it walked, says which items are
tables, and passes the PowerPoint backend to build on. Docling's labels and content layers are
compared by their values.

A chart is a picture that carries the data Docling read from the file (M07-19 decision 3): it is
a table at the slide. Docling reports a cut of that data by its own bounds in its log only, and a
table that was cut can have the size of one that fits, so the log records tell them apart.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any

from brain.extraction.anchor_calc import anchor_text, parse_anchor
from brain.extraction.anchors import MAX_SLIDE, SlideAnchor
from brain.extraction.docling_blocks_calc import LOST_TABLE_MARK, Block, Lost, lost_table
from brain.extraction.document import PartFailure
from brain.extraction.document_policy import MAX_TABLE_CELLS
from brain.extraction.textless_slides_calc import with_textless_slides

CHART_LOGGER = "docling.backend.utils.charts"
"""Where Docling says that it dropped a part of a chart's data."""


class _Warned(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.seen = False

    def emit(self, record: logging.LogRecord) -> None:
        self.seen = True


def marking_charts(backend: type[Any]) -> type[Any]:
    """``backend``, Docling's PowerPoint backend, leaving a mark at the slide of a chart whose data
    it did not give (``unsupported``) or gave a part of (``too_large``)."""
    warned = _Warned()
    logging.getLogger(CHART_LOGGER).addHandler(warned)

    class MarkingCharts(backend):  # type: ignore[misc]
        def _add_chart_picture(
            self,
            shape: Any,
            content: Any,
            image_ref: Any,
            parent_slide: Any,
            slide_ind: int,
            doc: Any,
            slide_size: Any,
        ) -> None:
            super()._add_chart_picture(
                shape, content, image_ref, parent_slide, slide_ind, doc, slide_size
            )
            for reason, lost in (
                ("unsupported", content.table is None),
                ("too_large", warned.seen),
            ):
                if lost:
                    doc.add_group(name=LOST_TABLE_MARK + reason, parent=parent_slide)
            warned.seen = False

    return MarkingCharts


def table_rows(data: Any) -> tuple[tuple[str, ...], ...] | None:
    """The rows of Docling's table data, or ``None`` if its grid is over the cell bound."""
    if data.num_rows * data.num_cols > MAX_TABLE_CELLS:
        return None
    return tuple(tuple(cell.text for cell in row) for row in data.grid)


def slide_blocks(
    walked: Iterable[tuple[Any, Any, str]], table_of: Callable[[Any], Any]
) -> Iterator[Block | Lost]:
    """The blocks of ``(item, enclosing named group, text)``; ``table_of`` gives an item's table
    data, or ``None`` if it is no table."""
    for item, group, text in walked:
        if item.content_layer == "furniture":
            continue
        # Docling's page number is the slide's place in the slide list.
        place = getattr(item, "prov", None)  # a mark has none
        number = place[0].page_no if place else int(group.name.rsplit("-", 1)[1]) + 1
        notes = item.content_layer == "notes"
        anchor = anchor_text(SlideAnchor(min(number, MAX_SLIDE), notes))
        if (reason := lost_table(item)) is not None:
            yield Lost(anchor, reason)
        elif (data := table_of(item)) is not None:
            rows = table_rows(data)
            if rows is None:
                yield Lost(anchor, "too_large")
            else:
                yield Block("table", anchor, None, None, "", rows)
        elif notes:
            yield Block("notes", anchor, None, None, text)
        elif item.label == "title":
            yield Block("heading", anchor, None, 1, text)
        else:
            yield Block("text", anchor, None, None, text)


def textless_slides(
    blocks: Sequence[Block], lost: Sequence[Lost], slides: int, cut: str | None
) -> list[Lost]:
    """``lost`` and the slides of the deck from which no block came; ``cut`` is the anchor where
    reading stopped."""
    filled = {
        anchor.number
        for block in blocks
        if isinstance(anchor := parse_anchor(block.anchor), SlideAnchor) and not anchor.notes
    }
    stopped = None if cut is None else parse_anchor(cut)
    found = with_textless_slides(
        filled,
        [PartFailure(parse_anchor(part.anchor), part.reason) for part in lost],
        slides,
        stopped.number if isinstance(stopped, SlideAnchor) else None,
    )
    return [Lost(anchor_text(part.anchor), part.reason) for part in found]
