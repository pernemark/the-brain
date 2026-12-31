"""The mapping of the slides of the ``docling`` child (M07-5 decisions 4 to 8; pure: no I/O).

Nothing of Docling is imported here: the child hands over what it walked, and says which items are
tables. Docling's labels and content layers are compared by their values.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from typing import Any

from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import MAX_SLIDE, SlideAnchor
from brain.extraction.docling_blocks_calc import Block, Lost
from brain.extraction.document_policy import MAX_TABLE_CELLS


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
        number = item.prov[0].page_no if item.prov else int(group.name.rsplit("-", 1)[1]) + 1
        notes = item.content_layer == "notes"
        anchor = anchor_text(SlideAnchor(min(number, MAX_SLIDE), notes))
        if (data := table_of(item)) is not None:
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
