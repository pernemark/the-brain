"""The parser target of ``tika_xhtml``: the blocks of the body and where each was (M07-4 decisions 6
and 7; pure: no I/O, no parser).

It is fed elements and character data in document order and collects one :class:`Block` for each
heading, paragraph or table, with the page, slide and notes it was in. ``head``, ``script``,
``style`` and ``object`` are dropped. No tree is built.
"""

from __future__ import annotations

from collections.abc import Mapping

from brain.extraction.document_policy import MAX_DOCUMENT_CHARS, MAX_ELEMENTS
from brain.extraction.tika_block_calc import Block
from brain.extraction.tika_table_calc import BLOCKS, HEADINGS, Buffer, Table

MAX_DEPTH = 256
"""Elements nested deeper than this add text but no structure."""
_SKIPPED = frozenset({"head", "script", "style", "object"})
_SLIDE_CLASSES = frozenset({"slide", "slide-content"})
_NOTES_CLASSES = frozenset({"notes", "slide-notes"})
# A ``div`` with the text of the slide master, and the ``p`` of the slide's header and footer:
# Tika writes them into every slide of a ``.ppt`` (M07-20).
_MASTER_CLASSES = frozenset({"slide-master-content", "slide-header", "slide-footer"})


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
        self.ocr_pages: set[int] = set()  # pages the engine read, with text or without
        self.slides = 0
        self._characters = 0
        self._page: int | None = None
        self._slide: int | None = None
        self._notes = False
        self._master = False
        self._skip = 0
        self._depth = 0
        self._frames: list[tuple[str, object]] = []
        self._kinds: list[int | None] = []  # the heading level of each open block, else None
        self._text = Buffer()
        self._table: Table | None = None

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
            self._table = Table()
            return "table"
        if name in ("div", "p") and self._opens_master(attrib):
            self._flush()
            self._kinds.append(None)
            self._master = True
            return "master"
        if name == "div":
            classes = set(attrib.get("class", "").split())
            if "ocr" in classes and self._page is not None:
                self.ocr_pages.add(self._page)
            role = self._open_container(classes, attrib)
            if role is not None:
                return role
        if name in BLOCKS:
            self._flush()
            self._kinds.append(HEADINGS.get(name))
            return "block"
        return None

    def _opens_master(self, attrib: Mapping[str, str]) -> bool:
        """Text of the master in a slide of the document itself, not in its notes."""
        inside = self._slide is not None and not (self._notes or self._master)
        own = not self._embedded and not self._attached
        return inside and own and not _MASTER_CLASSES.isdisjoint(attrib.get("class", "").split())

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
        elif role == "master":
            self._kinds.pop()
            self._master = False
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

    def _close_table(self, table: Table) -> None:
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
        where = (self._page, self.pages, self._slide, self.slides)
        block = Block(text, level, rows, *where, self._notes, self._master)
        if len(self.blocks) >= MAX_ELEMENTS or self._characters + characters > MAX_DOCUMENT_CHARS:
            self.cut = block
            return
        self.blocks.append(block)
        self._characters += characters
