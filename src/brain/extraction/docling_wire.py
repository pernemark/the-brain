"""The ``docling`` adapter's constants and the wire between its child and its parent (M07-5
decisions 1, 3 and 4; pure: no I/O).

The child answers one JSON object: ``{"failure": reason}``, or ``{"layout", "elements",
"failures"}`` with each anchor as its canonical text. The parent builds the result here with the
M07-1 constructors, which validate every value: the child's answer is not trusted, and anything
malformed raises (the guard records ``extractor_error``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from brain.extraction.anchor_calc import parse_anchor
from brain.extraction.anchors import SectionAnchor
from brain.extraction.docling_blocks_calc import Block, Lost, over_cell_bound
from brain.extraction.document import Document, Element, PartFailure
from brain.extraction.errors import ExtractionError
from brain.extraction.result import ExtractionFailure

DOCLING_VERSION = "2.159.1"
VERSION = f"2/docling-{DOCLING_VERSION}"
"""The adapter version: its own (the leading number) and the pinned Docling's."""

_OOXML = "application/vnd.openxmlformats-officedocument."
DOCX = f"{_OOXML}wordprocessingml.document"
PPTX = f"{_OOXML}presentationml.presentation"
XLSX = f"{_OOXML}spreadsheetml.sheet"
MEDIA_TYPES = frozenset({DOCX, PPTX, XLSX})

DOCLING_MEMORY_BYTES = 768 * 1024 * 1024
"""The child's address-space limit (decision 10): a 100 000-cell workbook peaks at about 540 MiB,
and the worker's ``mem_limit`` in ``compose.yaml`` holds this and the worker's own memory."""
CPU_SECONDS = 330
"""The child's CPU limit, a little over the job's extraction time-out."""
OPEN_FILES = 64

# Between the worker and the service of M07-16.
EXTRACT_PATH = "/extract"
HEALTH_PATH = "/healthz"
CHILD_FAILED_STATUS = 422
"""The service's answer for a child that ended without one: a failure of that file."""
MAX_BODY_BYTES = 256 * 1024 * 1024
"""The largest file the service takes; the worker says ``too_large`` itself above it. The child
reads the whole file and at this size already answers ``too_large``."""

_ELEMENT_KEYS = frozenset({"kind", "anchor", "section", "level", "text", "rows"})
_FAILURE_KEYS = frozenset({"anchor", "reason"})
_DOCUMENT_KEYS = frozenset({"layout", "elements", "failures"})


def encode_failure(reason: str) -> bytes:
    return json.dumps({"failure": reason}).encode("ascii")


def encode_document(layout: str, blocks: Sequence[Block], lost: Sequence[Lost]) -> bytes:
    answer = {
        "layout": layout,
        "elements": [
            {
                "kind": block.kind,
                "anchor": block.anchor,
                "section": block.section,
                "level": block.level,
                "text": block.text,
                "rows": block.rows,
            }
            for block in blocks
        ],
        "failures": [{"anchor": part.anchor, "reason": part.reason} for part in lost],
    }
    return json.dumps(answer, separators=(",", ":")).encode("ascii")


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("duplicate key")
    return found


def _object(value: object, keys: frozenset[str]) -> dict[str, Any]:
    if type(value) is not dict or value.keys() != keys:
        raise ExtractionError("the Docling child's answer is malformed")
    return value


def _list(value: object) -> list[Any]:
    if type(value) is not list:
        raise ExtractionError("the Docling child's answer is malformed")
    return value


def _rows_of(rows: object) -> list[list[Any]]:
    """An element's rows as lists, for the cell count; none for an element without a table."""
    return [] if rows is None else [_list(row) for row in _list(rows)]


def _section(text: object) -> SectionAnchor | None:
    if text is None:
        return None
    anchor = parse_anchor(text)  # type: ignore[arg-type]  # it refuses what is not a str
    if type(anchor) is not SectionAnchor:
        raise ExtractionError("the Docling child's answer is malformed")
    return anchor


def _element(value: object) -> Element:
    found = _object(value, _ELEMENT_KEYS)
    rows = found["rows"]
    return Element(
        found["kind"],
        parse_anchor(found["anchor"]),
        _section(found["section"]),
        found["text"],
        found["level"],
        None if rows is None else tuple(tuple(row) for row in _rows_of(rows)),
    )


def _part(value: object) -> PartFailure:
    found = _object(value, _FAILURE_KEYS)
    return PartFailure(parse_anchor(found["anchor"]), found["reason"])


def decode_answer(answer: bytes) -> Document | ExtractionFailure:
    """The document or failure the child answered; raises for anything else."""
    parsed = json.loads(answer.decode("ascii"), object_pairs_hook=_no_duplicates)
    if type(parsed) is dict and parsed.keys() == {"failure"}:
        return ExtractionFailure(parsed["failure"])
    found = _object(parsed, _DOCUMENT_KEYS)
    elements = [_object(item, _ELEMENT_KEYS) for item in _list(found["elements"])]
    if over_cell_bound(_rows_of(item["rows"]) for item in elements):
        raise ExtractionError("the Docling child's answer has too many cells")
    return Document(
        found["layout"],
        tuple(_element(item) for item in elements),
        tuple(_part(item) for item in _list(found["failures"])),
    )
