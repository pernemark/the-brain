"""The child process of the ``docling`` adapter (M07-5 decisions 4 to 8; I/O).

Run as ``python -P -s -m brain.extraction.docling_child <essence>``: the content on stdin, one JSON
answer (``docling_wire``) on stdout. Before Docling is imported the process confines itself
(``docling_sandbox``): resource limits and no connections. The connection guard is at the Python
level only and is defence in depth, not a network boundary. Only this module and ``docling_word``,
which it alone imports, import Docling or its format libraries.

No picture is decoded: the output holds nothing of one, so Pillow's ``Image.open`` is replaced
with one that refuses every image, and no image decoder reads the content.

The mapping: Word headings give section paths (``section=0`` before the first); headers, footers,
footnotes, comments, hidden text and pictures are not body content and are left out. Slide *n* is
the *n*-th of the slide list, hidden slides and hidden shapes included, with its speaker notes.
A sheet element is a table region Docling found (or the section label it split off one), with the
cell range Docling gives as its position; values are the cached ones as Excel displays them.
Merged cells are repeated in each row and column they span. A Word table Docling cannot read is
a part failure.
"""

from __future__ import annotations

import io
import os
import sys
from collections.abc import Iterator
from typing import Any, NoReturn

from brain.extraction.anchor_calc import SectionNumbering, anchor_text
from brain.extraction.anchors import MAX_SLIDE, SectionAnchor, SheetAnchor, SlideAnchor
from brain.extraction.docling_blocks_calc import Block, Lost, bounded, lost_table
from brain.extraction.docling_sandbox import confine, memory_exhausted
from brain.extraction.docling_wire import (
    DOCX,
    MEDIA_TYPES,
    PPTX,
    encode_document,
    encode_failure,
)
from brain.extraction.document import PREAMBLE
from brain.extraction.document_policy import MAX_HEADING_LEVEL, MAX_TABLE_CELLS
from brain.extraction.errors import InvalidAnchor

_TOO_LARGE = encode_failure("too_large")  # made before there may be no memory to make it


class _Failed(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _reason_of(error: BaseException) -> str:
    """``too_large`` for a failure that memory or Docling's archive bounds caused."""
    from docling.backend.utils.archive_limits import ArchiveLimitError

    seen: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, MemoryError | ArchiveLimitError):
            return "too_large"
        cause = cause.__cause__ or cause.__context__
    return "corrupt"


def _refuse_images() -> None:
    """Every picture reads as one Pillow cannot identify, which Docling and openpyxl skip."""
    from PIL import Image, UnidentifiedImageError

    def refuse(*args: object, **kwargs: object) -> NoReturn:
        raise UnidentifiedImageError("the extraction child decodes no image")

    Image.open = refuse


def _convert(essence: str, content: bytes) -> Any:
    """The ``DoclingDocument`` of the content, with no fetch and no chart parsing."""
    from docling.datamodel.backend_options import (
        MsExcelBackendOptions,
        MsPowerpointBackendOptions,
        MsWordBackendOptions,
    )
    from docling.datamodel.base_models import ConversionStatus, DocumentStream, InputFormat
    from docling.document_converter import (
        DocumentConverter,
        ExcelFormatOption,
        PowerpointFormatOption,
        WordFormatOption,
    )

    from brain.extraction.docling_word import MarkingWordBackend

    _refuse_images()
    shut = {"enable_remote_fetch": False, "enable_local_fetch": False}
    word = MsWordBackendOptions.model_validate(shut)
    powerpoint = MsPowerpointBackendOptions.model_validate(shut)
    excel = MsExcelBackendOptions.model_validate({**shut, "parse_charts": False})
    converter = DocumentConverter(
        allowed_formats=[InputFormat.DOCX, InputFormat.PPTX, InputFormat.XLSX],
        format_options={
            InputFormat.DOCX: WordFormatOption(backend=MarkingWordBackend, backend_options=word),
            InputFormat.PPTX: PowerpointFormatOption(backend_options=powerpoint),
            InputFormat.XLSX: ExcelFormatOption(backend_options=excel),
        },
    )
    name = "input." + {DOCX: "docx", PPTX: "pptx"}.get(essence, "xlsx")
    try:
        result = converter.convert(DocumentStream(name=name, stream=io.BytesIO(content)))
    except MemoryError:
        raise
    except Exception as error:
        raise _Failed(_reason_of(error)) from error
    if result.status != ConversionStatus.SUCCESS:
        raise _Failed("corrupt")
    return result.document


def _walk(document: Any, node: Any, group: Any, pictures: bool) -> Iterator[tuple[Any, Any, str]]:
    """``(item, enclosing named group, text)`` in document order. A table gives no children but
    the marks of tables lost in its cells, the runs of an inline group are one text, comments are
    skipped."""
    from docling_core.types.doc.items.group import GroupItem, InlineGroup
    from docling_core.types.doc.items.picture.picture import PictureItem
    from docling_core.types.doc.items.table.table import TableItem
    from docling_core.types.doc.labels import GroupLabel

    for reference in node.children:
        item = reference.resolve(document)
        if isinstance(item, InlineGroup):
            runs = list(_walk(document, item, group, pictures))
            if runs:
                yield runs[0][0], group, "".join(text for _, _, text in runs)
            continue
        if isinstance(item, GroupItem) and not lost_table(item):
            if item.label != GroupLabel.COMMENT_SECTION:
                named = item.label in (GroupLabel.SHEET, GroupLabel.CHAPTER)
                yield from _walk(document, item, item if named else group, pictures)
            continue
        if isinstance(item, PictureItem) and not pictures:
            continue
        if not isinstance(item, PictureItem):
            yield item, group, getattr(item, "text", "")
        below = _walk(document, item, group, pictures)
        if isinstance(item, TableItem):  # its cells hold their text
            below = (found for found in below if lost_table(found[0]))
        yield from below


def _rows(table: Any) -> tuple[tuple[str, ...], ...] | None:
    """The table's rows, or ``None`` if its grid is over the cell bound."""
    if table.data.num_rows * table.data.num_cols > MAX_TABLE_CELLS:
        return None
    return tuple(tuple(cell.text for cell in row) for row in table.data.grid)


def _word(document: Any) -> Iterator[Block | Lost]:
    from docling_core.types.doc.common.content_layer import ContentLayer
    from docling_core.types.doc.items.table.table import TableItem
    from docling_core.types.doc.labels import DocItemLabel

    numbering = SectionNumbering()
    section: str | None = None
    for item, _, text in _walk(document, document.body, None, True):
        if item.content_layer != ContentLayer.BODY:
            continue
        level = None
        if item.label in (DocItemLabel.TITLE, DocItemLabel.SECTION_HEADER) and text.strip():
            level = 1
            if item.label == DocItemLabel.SECTION_HEADER:
                level = min(max(item.level, 1), MAX_HEADING_LEVEL)
            section = anchor_text(SectionAnchor(numbering.path(level)))
        anchor = section or anchor_text(PREAMBLE)
        if (reason := lost_table(item)) is not None:
            yield Lost(anchor, reason)
        elif isinstance(item, TableItem):
            rows = _rows(item)
            if rows is None:
                yield Lost(anchor, "too_large")
            else:
                yield Block("table", anchor, section, None, "", rows)
        else:
            yield Block("heading" if level else "text", anchor, section, level, text)


def _slides(document: Any) -> Iterator[Block | Lost]:
    from docling_core.types.doc.common.content_layer import ContentLayer
    from docling_core.types.doc.items.table.table import TableItem
    from docling_core.types.doc.labels import DocItemLabel

    for item, group, text in _walk(document, document.body, None, True):
        if item.content_layer == ContentLayer.FURNITURE:
            continue
        # Docling's page number is the slide's place in the slide list.
        number = item.prov[0].page_no if item.prov else int(group.name.rsplit("-", 1)[1]) + 1
        notes = item.content_layer == ContentLayer.NOTES
        anchor = anchor_text(SlideAnchor(min(number, MAX_SLIDE), notes))
        if isinstance(item, TableItem):
            rows = _rows(item)
            if rows is None:
                yield Lost(anchor, "too_large")
            else:
                yield Block("table", anchor, None, None, "", rows)
        elif notes:
            yield Block("notes", anchor, None, None, text)
        elif item.label == DocItemLabel.TITLE:
            yield Block("heading", anchor, None, 1, text)
        else:
            yield Block("text", anchor, None, None, text)


def _cells(sheet: str, item: Any) -> str | None:
    """The canonical anchor of the cells Docling places the item in (0-based cell units, the
    far edge exclusive), or ``None`` if it gives no position or the anchor refuses it."""
    if not item.prov:
        return None
    box = item.prov[0].bbox
    try:
        return anchor_text(
            SheetAnchor(sheet, int(box.t) + 1, int(box.l) + 1, int(box.b), int(box.r))
        )
    except InvalidAnchor:
        return None


def _first_cell(sheet: str) -> str | None:
    try:
        return anchor_text(SheetAnchor(sheet, 1, 1, 1, 1))
    except InvalidAnchor:
        return None


def _sheets(document: Any) -> Iterator[Block | Lost]:
    from docling_core.types.doc.common.content_layer import ContentLayer
    from docling_core.types.doc.items.table.table import TableItem
    from docling_core.types.doc.labels import GroupLabel

    names = [group.name for group in document.groups if group.label == GroupLabel.SHEET]
    fallback = next((anchor for name in names if (anchor := _first_cell(name))), None)
    skipped = False
    for item, group, text in _walk(document, document.body, None, False):
        if item.content_layer == ContentLayer.NOTES:
            continue
        rows = _rows(item) if isinstance(item, TableItem) else ((text,),)
        anchor = _cells(group.name, item)
        if anchor is None:
            first = _first_cell(group.name)
            if first is None:
                skipped = True
            else:
                yield Lost(first, "unsupported")
        elif rows is None:
            yield Lost(anchor, "too_large")
        else:
            yield Block("sheet", anchor, None, None, "", rows)
    if skipped:
        if fallback is None:
            raise _Failed("corrupt")  # nothing can say what was lost
        yield Lost(fallback, "unsupported")


def _answer(essence: str, content: bytes) -> bytes:
    try:
        document = _convert(essence, content)
        if essence == DOCX:
            layout, items = "sections", _word(document)
        elif essence == PPTX:
            layout, items = "slides", _slides(document)
        else:
            layout, items = "sheets", _sheets(document)
        answer = encode_document(layout, *bounded(items))
    except Exception as error:
        if memory_exhausted():
            return _TOO_LARGE
        if isinstance(error, _Failed):
            return encode_failure(error.reason)
        raise
    return _TOO_LARGE if memory_exhausted() else answer


def main(arguments: list[str]) -> None:
    """Answer for the content on stdin. Anything unexpected ends the process with an error."""
    if len(arguments) != 1 or arguments[0] not in MEDIA_TYPES:
        raise SystemExit(2)
    # The answer keeps the real stdout; whatever a library prints goes nowhere.
    out = os.dup(1)
    os.dup2(2, 1)
    confine()
    try:
        answer = _answer(arguments[0], sys.stdin.buffer.read())
    except MemoryError:
        answer = _TOO_LARGE
    view = memoryview(answer)
    while view:
        view = view[os.write(out, view) :]


if __name__ == "__main__":
    main(sys.argv[1:])
