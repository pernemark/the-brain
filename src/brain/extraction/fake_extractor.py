"""A deterministic fake extractor over a small synthetic text format.

It is the adapter fake of spec D7: it builds a document of every layout, element kind and anchor
kind, part failures, every adapter failure, and three faults for the guard tests. It takes bytes of
media type ``text/x-brain-fake`` only, and its output is a pure function of the bytes: no clock, no
random number, no ``id()``, no set or dict iteration, no I/O, no state between calls. Bytes it
cannot parse (invalid UTF-8, an unknown command, an element the model refuses) are
``ExtractionFailure("corrupt")``, never an exception.

The format is UTF-8 text in lines separated by ``\\n``. An empty line and a line starting with
``//`` are ignored. The first other line is one of:

- ``layout <paged|slides|sections|lines|sheets>``: a document follows;
- ``fail <reason>``: the adapter failure ``unsupported_media_type``, ``too_large``, ``encrypted``
  or ``corrupt``;
- ``fault raise`` (raises an exception), ``fault hang`` (waits forever) or ``fault invalid``
  (returns a value that is not a result).

After ``layout`` come commands, in document order (the text after the first space is kept as it
is, no normalisation):

- ``at <anchor text>``: the anchor of the elements that follow (``page=3``, ``slide=2``,
  ``lines=10-24``, ``sheet=Sales!A1:C3``); not used in ``sections`` layout, where a heading's
  section path (from ``anchor_calc.section_paths``) is the anchor of it and of what follows it.
  The one exception is ``at section=0``, the text before the first heading: it holds up to the
  next heading, and an element at it after a heading is refused by the model;
- ``h1 <text>`` to ``h6 <text>``: a heading; ``text <text>``: a text block;
- ``table <rows>`` and ``sheet <rows>``: rows separated by ``;``, cells by ``|`` (ragged rows are
  allowed); ``notes <text>``: the speaker notes of the current slide;
- ``lost <reason>``: a part failure (``unreadable``, ``ocr_unreadable``, ``unsupported`` or
  ``too_large``) at the current anchor.

Example, a two-page document whose second page could not be read::

    layout paged
    at page=1
    h1 Report
    text First paragraph.
    table a|b;c|d
    at page=2
    lost unreadable
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import cast

from brain.extraction.anchor_calc import parse_anchor, section_paths
from brain.extraction.anchors import Anchor, SectionAnchor, SlideAnchor
from brain.extraction.document import Document, Element, PartFailure
from brain.extraction.document_policy import ADAPTER_REASONS, LAYOUTS
from brain.extraction.errors import DocumentTooLarge, ExtractionError
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.result import ExtractionFailure

FAKE_MEDIA_TYPE = "text/x-brain-fake"
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


class _Corrupt(Exception):
    """The input is not valid fake format."""


@dataclass(frozen=True, slots=True)
class _Entry:
    """One command, with the anchor in force when it was read (in ``sections``: ``section=0``
    after ``at section=0``, else ``None``, meaning the current heading's)."""

    command: str
    text: str
    anchor: Anchor | None


def _rows(text: str) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(row.split("|")) for row in text.split(";"))


def _entries(lines: list[str], layout: str) -> list[_Entry]:
    entries: list[_Entry] = []
    anchor: Anchor | None = None
    for line in lines:
        command, _, text = line.partition(" ")
        if command == "at" and (layout != "sections" or text == "section=0"):
            anchor = parse_anchor(text)
            continue
        if layout == "sections" and command in _HEADINGS:
            anchor = None
        if command in _HEADINGS or command in ("text", "table", "notes", "sheet", "lost"):
            entries.append(_Entry(command, text, anchor))
        else:
            raise _Corrupt
    return entries


def _notes_anchor(anchor: Anchor | None) -> SlideAnchor:
    if type(anchor) is not SlideAnchor:
        raise _Corrupt
    return SlideAnchor(anchor.number, True)


def _document(layout: str, entries: list[_Entry]) -> Document:
    levels = tuple(int(e.command[1]) for e in entries if e.command in _HEADINGS)
    paths = iter(section_paths(levels))
    section: SectionAnchor | None = None
    elements: list[Element] = []
    failures: list[PartFailure] = []
    for entry in entries:
        command = entry.command
        if command in _HEADINGS:
            section = SectionAnchor(next(paths))
        place, under = entry.anchor, section
        if layout == "sections":
            if place is None:
                place = section
            else:  # section=0, which has no section
                under = None
        if place is None:
            raise _Corrupt
        if command == "lost":
            failures.append(PartFailure(place, entry.text))
        elif command in _HEADINGS:
            elements.append(Element("heading", place, under, entry.text, int(command[1])))
        elif command == "text":
            elements.append(Element("text", place, under, entry.text))
        elif command == "notes":
            elements.append(Element("notes", _notes_anchor(entry.anchor), under, entry.text))
        else:  # table or sheet
            elements.append(Element(command, place, under, "", None, _rows(entry.text)))
    return Document(layout, tuple(elements), tuple(failures))


def _extract(text: str) -> Document | ExtractionFailure:
    lines = [line for line in text.split("\n") if line != "" and not line.startswith("//")]
    if not lines:
        raise _Corrupt
    head, _, argument = lines[0].partition(" ")
    if head == "fail" and argument in ADAPTER_REASONS:
        return ExtractionFailure(argument)
    if head != "layout" or argument not in LAYOUTS:
        raise _Corrupt
    return _document(argument, _entries(lines[1:], argument))


class FakeExtractor:
    """The fake adapter (family ``fake``). See the module docstring for the format."""

    name = "fake"
    version = "1"
    family = "fake"
    media_types = frozenset({FAKE_MEDIA_TYPE})

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        try:
            text = request.content.decode("utf-8")
        except UnicodeDecodeError:
            return ExtractionFailure("corrupt")
        if text.startswith("fault "):
            return await self._fault(text[6:].strip())
        try:
            return _extract(text)
        except DocumentTooLarge:
            raise
        except (_Corrupt, ExtractionError):
            return ExtractionFailure("corrupt")

    async def _fault(self, kind: str) -> Document | ExtractionFailure:
        if kind == "raise":
            raise RuntimeError("fake fault")
        if kind == "hang":
            await asyncio.Event().wait()
        if kind == "invalid":
            return cast(Document, "not a result")
        return ExtractionFailure("corrupt")
