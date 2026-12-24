"""A Word table that Docling cannot read is reported as lost (M07-11, issue #492).

Every document is synthetic and built here. Every extraction runs the real child process; the
tests of the private method Docling is hooked at convert in this process.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

import docx
import pytest
from docling.backend.msword_backend import MsWordDocumentBackend
from docling.datamodel.base_models import DocumentStream, InputFormat
from docling.document_converter import DocumentConverter, WordFormatOption
from docling_core.types.doc.document import DoclingDocument
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

from brain.extraction import Document
from brain.extraction import docling_wire as wire
from brain.extraction.docling_blocks_calc import lost_table
from brain.extraction.docling_extractor import DoclingExtractor
from brain.extraction.docling_word import MarkingWordBackend
from tests.extraction.adapter_support import encoded, lost, rows, texts
from tests.extraction.test_docling_extractor import document_of, outcome_of, stubbed

pytestmark = pytest.mark.anyio

OVER = "1000001"  # over Docling's own bound on a table's grid
NO_NUMBER = "x"
GOOD_ROWS = (("g0", "g1"), ("g2", "g3"))


async def document_of_child(adapter: DoclingExtractor, content: bytes) -> Document:
    outcome = await outcome_of(content, wire.DOCX, adapter)
    assert type(outcome) is Document, outcome
    return outcome


def _saved(made: Any) -> bytes:
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def _table(holder: Any, word: str) -> Any:
    table = holder.add_table(rows=2, cols=2)
    for number, cell in enumerate(cell for row in table.rows for cell in row.cells):
        cell.text = f"{word}{number}"
    return table


def _span(table: Any, value: str) -> None:
    properties = table.rows[0].cells[0]._tc.get_or_add_tcPr()
    properties.append(properties.makeelement(qn("w:gridSpan"), {qn("w:val"): value}))


def _broken(holder: Any, value: str = NO_NUMBER) -> None:
    _span(_table(holder, "broken"), value)


def _between(fill: Callable[[Any], None], heading: bool = True) -> bytes:
    made = docx.Document()
    if heading:
        made.add_heading("First", 1)
    made.add_paragraph("before")
    fill(made)
    made.add_paragraph("after")
    return _saved(made)


@pytest.mark.parametrize(("span", "reason"), [(OVER, "too_large"), (NO_NUMBER, "unsupported")])
async def test_a_broken_table_is_one_part_failure_at_its_section(span: str, reason: str) -> None:
    document = await document_of(_between(lambda made: _broken(made, span)), wire.DOCX)

    assert texts(document) == ["First", "before", "after"]
    assert lost(document) == [("section=1", reason)]


async def test_before_any_heading_it_is_at_section_zero() -> None:
    document = await document_of(_between(_broken, heading=False), wire.DOCX)

    assert texts(document) == ["before", "after"]
    assert lost(document) == [("section=0", "unsupported")]


def _in_a_cell(made: Any, *, single: bool = False) -> None:
    if single:  # Docling reads a table of one cell as if its content were in the body
        cell = made.add_table(rows=1, cols=1).rows[0].cells[0]
        cell.text = "solo"
        _broken(cell)
        return
    cell = _table(made, "g").rows[1].cells[1]
    _broken(cell)


async def test_a_broken_table_in_a_cell_of_a_good_table_is_reported() -> None:
    document = await document_of(_between(_in_a_cell), wire.DOCX)

    [table] = [row for row in rows(document) if row[0] == "table"]
    assert table[1] == "section=1"
    assert document.elements[2].rows is not None
    assert [cell.strip() for row in document.elements[2].rows for cell in row] == [
        "g0",
        "g1",
        "g2",
        "g3",
    ]
    assert texts(document) == ["First", "before", "", "after"]
    assert lost(document) == [("section=1", "unsupported")]


async def test_a_broken_table_in_a_table_of_one_cell_is_reported() -> None:
    document = await document_of(_between(lambda made: _in_a_cell(made, single=True)), wire.DOCX)

    assert texts(document) == ["First", "before", "solo", "after"]
    assert lost(document) == [("section=1", "unsupported")]


def _text_box(made: Any) -> None:
    cells = (
        f'<w:tc><w:tcPr><w:gridSpan w:val="{NO_NUMBER}"/></w:tcPr>'
        "<w:p><w:r><w:t>boxed0</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>boxed1</w:t></w:r></w:p></w:tc>"
    )
    made.element.body[-1].addprevious(
        parse_xml(
            f'<w:p {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml"><w:r><w:pict>'
            "<v:shape><v:textbox><w:txbxContent>"
            f"<w:tbl><w:tr>{cells}</w:tr></w:tbl><w:p/>"
            "</w:txbxContent></v:textbox></v:shape></w:pict></w:r></w:p>"
        )
    )


async def test_a_table_in_a_text_box_loses_nothing() -> None:
    """Docling reads a text box paragraph by paragraph and never takes a table step there, so the
    same broken table gives all its text and no failure."""
    document = await document_of(_between(_text_box), wire.DOCX)

    assert texts(document) == ["First", "before", "boxed0", "boxed1", "after"]
    assert lost(document) == []


async def test_two_broken_tables_around_a_good_one_are_reported_in_document_order() -> None:
    made = docx.Document()
    made.add_heading("One", 1)
    _broken(made, OVER)
    made.add_heading("Two", 1)
    _table(made, "g")
    made.add_heading("Three", 1)
    _broken(made, NO_NUMBER)

    document = await document_of(_saved(made), wire.DOCX)

    assert [(row[0], row[1]) for row in rows(document)] == [
        ("heading", "section=1"),
        ("heading", "section=2"),
        ("table", "section=2"),
        ("heading", "section=3"),
    ]
    assert document.elements[2].rows == GOOD_ROWS
    assert lost(document) == [("section=1", "too_large"), ("section=3", "unsupported")]


async def test_a_table_that_fails_part_way_keeps_what_was_read_and_is_reported() -> None:
    def fill(made: Any) -> None:
        run = _table(made, "g").rows[1].cells[1].paragraphs[0].runs[0]._r
        properties = run.get_or_add_rPr()
        properties.append(properties.makeelement(qn("w:b"), {qn("w:val"): "bogus"}))

    document = await document_of(_between(fill), wire.DOCX)

    assert document.elements[2].rows == (("g0", "g1"), ("g2", ""))
    assert lost(document) == [("section=1", "unsupported")]


async def test_a_broken_table_in_a_header_is_no_body_content() -> None:
    def fill(made: Any) -> None:
        table = made.sections[0].header.add_table(rows=2, cols=2, width=1_000_000)
        _span(table, NO_NUMBER)

    assert lost(await document_of(_between(fill), wire.DOCX)) == []


def _good() -> bytes:
    made = docx.Document()
    made.add_heading("First", 1)
    made.add_paragraph("item", style="List Bullet")
    outer = _table(made, "g")
    _table(outer.rows[0].cells[0], "inner")
    one = made.add_table(rows=1, cols=1).rows[0].cells[0]
    one.text = "solo"
    _table(one, "deep")
    _text_box(made)
    return _saved(made)


async def test_a_good_document_gives_what_docling_s_own_backend_gives(tmp_path: Path) -> None:
    before = stubbed(
        tmp_path,
        "from docling.backend.msword_backend import MsWordDocumentBackend\n"
        "from brain.extraction import docling_word\n"
        "docling_word.MarkingWordBackend = MsWordDocumentBackend",
    )
    content = _good()

    made = await encoded(DoclingExtractor(), content, wire.DOCX)

    assert lost(await document_of(content, wire.DOCX)) == []
    assert made == await encoded(before, content, wire.DOCX)


async def test_a_memory_error_below_the_limit_is_still_reported(tmp_path: Path) -> None:
    adapter = stubbed(
        tmp_path,
        "from docling.backend.msword_backend import MsWordDocumentBackend\n"
        "def fail(self, element, doc):\n"
        "    raise MemoryError\n"
        "MsWordDocumentBackend._handle_tables = fail",
    )

    made = await document_of_child(adapter, _between(lambda made: _table(made, "g")))

    assert texts(made) == ["First", "before", "after"]
    assert lost(made) == [("section=1", "too_large")]


def test_a_memory_error_leaves_the_table_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """M07-11 decision 2: it goes on up to Docling and the child, and the mark is already there."""

    def fail(self: object, element: object, doc: object) -> NoReturn:
        raise MemoryError

    monkeypatch.setattr(MsWordDocumentBackend, "_handle_tables", fail)
    backend: Any = MarkingWordBackend.__new__(MarkingWordBackend)  # the step alone, no package
    backend.parents, backend.content_layer = {-1: None}, None
    monkeypatch.setattr(backend, "_get_level", lambda: 0, raising=False)
    made = DoclingDocument(name="input")

    with pytest.raises(MemoryError):
        backend._handle_tables(None, made)

    assert [lost_table(group) for group in made.groups] == ["too_large"]


def test_docling_still_calls_the_method_that_is_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Decision 3: the method is private to Docling. A failure is put where it is replaced; if
    Docling calls another name for a table, or the backend overrides another, no mark appears."""

    def fail(self: object, element: object, doc: object) -> NoReturn:
        raise ValueError("synthetic")

    monkeypatch.setattr(MsWordDocumentBackend, "_handle_tables", fail)
    converter = DocumentConverter(
        allowed_formats=[InputFormat.DOCX],
        format_options={InputFormat.DOCX: WordFormatOption(backend=MarkingWordBackend)},
    )
    content = _between(lambda made: _table(made, "g"))

    result = converter.convert(DocumentStream(name="input.docx", stream=io.BytesIO(content)))

    assert [reason for group in result.document.groups if (reason := lost_table(group))] == [
        "unsupported"
    ]
