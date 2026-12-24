"""Docling's Word backend, with a table it cannot read marked instead of dropped (M07-11).

``MsWordDocumentBackend`` calls its table step inside ``except Exception`` and only writes a debug
line, so the table would be missing from the document with nothing to say so. The subclass catches
in the table step itself and leaves an empty group with a name of its own at the table's place,
which the child reads back as a part failure (``docling_blocks_calc.lost_table``).

``_handle_tables`` is private to Docling: ``tests/extraction/test_docling_lost_tables.py`` fails
if an upgrade no longer calls it. Only the child imports this module, after it has confined itself.
"""

from __future__ import annotations

from typing import Any

from docling.backend.msword_backend import MsWordDocumentBackend
from docling_core.types.doc.labels import GroupLabel
from pydantic import ValidationError

from brain.extraction.docling_blocks_calc import LOST_TABLE_MARK


def _reason_of(error: Exception) -> str:
    """``too_large`` when memory or Docling's own grid bound refused the table."""
    refused_for_size = isinstance(error, MemoryError) or (
        isinstance(error, ValidationError)
        and error.title == "TableData"
        and "exceeds the limit" in str(error)
    )
    return "too_large" if refused_for_size else "unsupported"


class MarkingWordBackend(MsWordDocumentBackend):
    """A failed table leaves a mark; whatever it had already added stays."""

    def _handle_tables(self, element: Any, doc: Any) -> Any:
        try:
            return super()._handle_tables(element, doc)
        except Exception as error:
            mark = doc.add_group(
                label=GroupLabel.UNSPECIFIED,
                name=LOST_TABLE_MARK + _reason_of(error),
                parent=self.parents[self._get_level() - 1],
                content_layer=self.content_layer,
            )
            if isinstance(error, MemoryError):
                # It goes on up: Docling swallows it, and the child's ``memory_exhausted`` check
                # answers for a process at its limit. Below that limit the mark reports the loss.
                raise
            return [mark.get_ref()]  # so a cell or container takes the mark with it
