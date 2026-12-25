"""Synthetic Office packages for the ``docling`` adapter tests, built here: no file is real.

Word and PowerPoint files are written with ``python-docx`` and ``python-pptx``; the workbook is
assembled by hand, so that formula cells carry the cached values a spreadsheet program would.
"""

from __future__ import annotations

import importlib
import io
import itertools
import zipfile
from typing import Any
from xml.sax.saxutils import escape

import docx
import pptx
from docx.shared import Pt
from pptx.util import Inches

HEADER_CANARY = "HEADER-CANARY"
FOOTER_CANARY = "FOOTER-CANARY"
_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_SHEET_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml"


def _saved(made: object) -> bytes:
    buffer = io.BytesIO()
    made.save(buffer)  # type: ignore[attr-defined]
    return buffer.getvalue()


def word() -> bytes:
    """A preamble, ``Heading 1``, ``Heading 2``, a list, a table and a second ``Heading 1``,
    with a header and a footer."""
    made = docx.Document()
    made.sections[0].header.paragraphs[0].text = HEADER_CANARY
    made.sections[0].footer.paragraphs[0].text = FOOTER_CANARY
    made.add_paragraph("Preamble words.")
    made.add_heading("First", 1)
    made.add_heading("Inner", 2)
    mixed = made.add_paragraph("Hello ")
    mixed.add_run("wor").bold = True
    mixed.add_run("ld, under").font.size = Pt(9)
    made.add_paragraph("item one", style="List Bullet")
    made.add_paragraph("item two", style="List Bullet")
    table = made.add_table(rows=2, cols=2)
    for row in range(2):
        for column in range(2):
            table.cell(row, column).text = f"c{row}{column}"
    made.add_heading("Second", 1)
    made.add_paragraph("Last words.")
    return _saved(made)


def large_word(pages: int) -> bytes:
    made = docx.Document()
    for page in range(pages):
        made.add_heading(f"Part {page}", 1)
        for _ in range(8):
            made.add_paragraph("lorem ipsum dolor sit amet consectetur " * 10)
        made.add_page_break()  # type: ignore[no-untyped-call]
    return _saved(made)


def _renamed(data: bytes, swap: tuple[str, str]) -> bytes:
    """The package with two part names exchanged, so their order in the package and the order
    of their numbers no longer is the order of the slide list."""
    first, second = swap

    def exchanged(text: str) -> str:
        return text.replace(first, "\x00").replace(second, first).replace("\x00", second)

    source = zipfile.ZipFile(io.BytesIO(data))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for name in sorted((i.filename for i in source.infolist()), key=exchanged):
            body = source.read(name)
            if name.endswith((".rels", "[Content_Types].xml")):
                body = exchanged(body.decode()).encode()
            target.writestr(exchanged(name), body)
    return buffer.getvalue()


def slides() -> bytes:
    """Three slides: notes on 1 and 3, the second hidden, a table on the third; the parts of
    slides 1 and 3 have each other's names."""
    made = pptx.Presentation()
    for number in (1, 2, 3):
        slide = made.slides.add_slide(made.slide_layouts[1])
        slide.shapes.title.text = f"Title {number}"
        slide.placeholders[1].text = f"Body {number}"
        if number != 2:
            frame = slide.notes_slide.notes_text_frame
            assert frame is not None
            frame.text = f"Say {number}"
        else:
            slide._element.set("show", "0")
        if number == 3:
            box = (Inches(1), Inches(4), Inches(4), Inches(1))
            table = slide.shapes.add_table(2, 2, *box).table
            table.cell(0, 0).text = "x"
            table.cell(1, 1).text = "y"
    return _renamed(_saved(made), ("slide1.xml", "slide3.xml"))


def large_slides(count: int) -> bytes:
    made = pptx.Presentation()
    for number in range(count):
        slide = made.slides.add_slide(made.slide_layouts[1])
        slide.shapes.title.text = f"T{number}"
        slide.placeholders[1].text = "\n".join(["a bullet line"] * 8)
        frame = slide.notes_slide.notes_text_frame
        assert frame is not None
        frame.text = "speaker words " * 10
    return _saved(made)


def linked_slides(address: str) -> bytes:
    made = pptx.Presentation()
    slide = made.slides.add_slide(made.slide_layouts[1])
    slide.shapes.title.text = "Linked"
    body = slide.placeholders[1]
    body.text = "a link"
    run = body.text_frame.paragraphs[0].runs[0]
    run.hyperlink.address = address
    return _saved(made)


def linked_word(address: str) -> bytes:
    """A document whose picture is an external link, never stored in the package."""
    made = docx.Document()
    made.add_paragraph("Before the picture.")
    made.add_picture(io.BytesIO(_PICTURE))
    source = zipfile.ZipFile(io.BytesIO(_saved(made)))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as target:
        for name in source.namelist():
            body = source.read(name)
            if name == "word/document.xml":
                body = body.replace(b"r:embed=", b"r:link=")
            if name == "word/_rels/document.xml.rels":
                text = body.decode()
                start = text.index('Target="media/')
                end = text.index('"', start + 8)
                text = text[:start] + f'Target="{address}" TargetMode="External' + text[end:]
                body = text.encode()
            if not name.startswith("word/media/"):
                target.writestr(name, body)
    return buffer.getvalue()


def _column(number: int) -> str:
    letters = ""
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def _cell(row: int, column: int, value: object) -> str:
    reference = f'r="{_column(column)}{row}"'
    if isinstance(value, tuple):  # (formula, cached value)
        return f"<c {reference}><f>{escape(value[0])}</f><v>{value[1]}</v></c>"
    if isinstance(value, int):
        return f"<c {reference}><v>{value}</v></c>"
    return f'<c {reference} t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'


def _shared(package: dict[str, str], word_: str) -> None:
    """Move the one inline string ``word_`` of the first sheet into the shared strings."""
    sheet = "xl/worksheets/sheet1.xml"
    inline = f't="inlineStr"><is><t>{word_}</t></is>'
    assert inline in package[sheet]
    package[sheet] = package[sheet].replace(inline, 't="s"><v>0</v>')
    package["xl/sharedStrings.xml"] = f'<sst xmlns="{_MAIN}"><si><t>{word_}</t></si></sst>'
    types = "[Content_Types].xml"
    package[types] = package[types].replace(
        "</Types>",
        f'<Override PartName="/xl/sharedStrings.xml" '
        f'ContentType="{_SHEET_TYPE}.sharedStrings+xml"/></Types>',
    )
    relations = "xl/_rels/workbook.xml.rels"
    package[relations] = package[relations].replace(
        "</Relationships>",
        f'<Relationship Id="rIdS" Type="{_REL}/sharedStrings" Target="sharedStrings.xml"/>'
        "</Relationships>",
    )


def workbook(
    sheets: list[tuple[str, dict[tuple[int, int], object], bool]], *, shared: str | None = None
) -> bytes:
    """A workbook of ``(name, {(row, column): value}, hidden)`` sheets; ``shared`` names a text
    of the first sheet to keep in the shared strings."""
    types = [f'<Override PartName="/xl/workbook.xml" ContentType="{_SHEET_TYPE}.sheet.main+xml"/>']
    entries, relations, parts = [], [], {}
    for index, (name, cells, hidden) in enumerate(sheets, start=1):
        state = ' state="hidden"' if hidden else ""
        entries.append(f'<sheet name="{escape(name)}" sheetId="{index}"{state} r:id="rId{index}"/>')
        relations.append(
            f'<Relationship Id="rId{index}" Type="{_REL}/worksheet" '
            f'Target="worksheets/sheet{index}.xml"/>'
        )
        types.append(
            f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
            f'ContentType="{_SHEET_TYPE}.worksheet+xml"/>'
        )
        rows = []
        # One sort and one pass: the time grows with the cells, not with the rows times them.
        for row, inside in itertools.groupby(sorted(cells.items()), key=lambda cell: cell[0][0]):
            written = "".join(_cell(r, c, value) for (r, c), value in inside)
            rows.append(f'<row r="{row}">{written}</row>')
        parts[f"xl/worksheets/sheet{index}.xml"] = (
            f'<worksheet xmlns="{_MAIN}"><sheetData>{"".join(rows)}</sheetData></worksheet>'
        )
    parts["[Content_Types].xml"] = (
        f'<Types xmlns="{_PACKAGE}/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Default Extension="xml" ContentType="application/xml"/>{"".join(types)}</Types>'
    )
    parts["_rels/.rels"] = (
        f'<Relationships xmlns="{_PACKAGE}/relationships"><Relationship Id="rId1" '
        f'Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    )
    parts["xl/workbook.xml"] = (
        f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><sheets>{"".join(entries)}</sheets></workbook>'
    )
    parts["xl/_rels/workbook.xml.rels"] = (
        f'<Relationships xmlns="{_PACKAGE}/relationships">{"".join(relations)}</Relationships>'
    )
    if shared is not None:
        _shared(parts, shared)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
        for part, text in parts.items():
            package.writestr(part, text)
    return buffer.getvalue()


def example_workbook() -> bytes:
    """``Data`` with a table at C5:E9 (a formula column), ``Två ark`` with one at A1:B2, and
    a hidden sheet."""
    data: dict[tuple[int, int], object] = {(5, 3): "name", (5, 4): "count", (5, 5): "double"}
    for row in range(6, 10):
        data[row, 3] = f"item {row}"
        data[row, 4] = row
        data[row, 5] = (f"D{row}*2", row * 2)
    second: dict[tuple[int, int], object] = {(1, 1): "a", (1, 2): "b", (2, 1): "c", (2, 2): "d"}
    hidden: dict[tuple[int, int], object] = {(2, 2): "hidden value", (2, 3): "x"}
    return workbook([("Data", data, False), ("Två ark", second, False), ("Secret", hidden, True)])


def large_workbook(rows: int, columns: int) -> bytes:
    cells: dict[tuple[int, int], object] = {
        (row, column): f"r{row}c{column}"
        for row in range(1, rows + 1)
        for column in range(1, columns + 1)
    }
    return workbook([("Big", cells, False)])


def bomb(mebibytes: int) -> bytes:
    """A Word package whose ``document.xml`` inflates to about ``mebibytes``."""
    source = zipfile.ZipFile(io.BytesIO(_saved(docx.Document())))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for name in source.namelist():
            body = source.read(name)
            if name != "word/document.xml":
                target.writestr(name, body)
                continue
            head, tail = body.split(b"<w:body>")
            paragraphs = b"<w:p><w:r><w:t>aaaaaaaaaaaaaaaaaaaa</w:t></w:r></w:p>" * 20_000
            with target.open(name, "w", force_zip64=True) as part:
                part.write(head + b"<w:body>")
                for _ in range(mebibytes * 1024 * 1024 // len(paragraphs) + 1):
                    part.write(paragraphs)
                part.write(tail)
    return buffer.getvalue()


def with_entity(media_type: str, declared: str | None, *, shared: bool = False) -> bytes:
    """A package whose main text part uses an entity declared as ``declared`` (an internal
    value or ``SYSTEM`` reference) where the word was; with ``None``, the word stays. A workbook
    holds the word inline in its sheet, or with ``shared`` in its shared strings."""
    word_, part = "PLAIN-WORD", ""
    if media_type.endswith("wordprocessingml.document"):
        made = docx.Document()
        made.add_paragraph(word_)
        content, part = _saved(made), "word/document.xml"
    elif media_type.endswith("presentationml.presentation"):
        deck = pptx.Presentation()
        deck.slides.add_slide(deck.slide_layouts[1]).shapes.title.text = word_
        content, part = _saved(deck), "ppt/slides/slide1.xml"
    else:
        content = workbook([("Data", {(1, 1): word_}, False)], shared=word_ if shared else None)
        part = "xl/sharedStrings.xml" if shared else "xl/worksheets/sheet1.xml"
    if declared is None:
        return content
    source = zipfile.ZipFile(io.BytesIO(content))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for name in source.namelist():
            body = source.read(name)
            if name == part:
                text = body.decode()
                start = text.index("?>") + 2 if text.startswith("<?xml") else 0
                root = text[start:].lstrip()[1:].split()[0].rstrip(">")
                doctype = f"<!DOCTYPE {root} [<!ENTITY e {declared}>]>"
                assert word_ in text
                body = (text[:start] + doctype + text[start:].replace(word_, "&e;")).encode()
            target.writestr(name, body)
    return buffer.getvalue()


_PICTURE = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00"
    b"\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe"
    b"\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


def pictured_word() -> bytes:
    made = docx.Document()
    made.add_paragraph("Before the picture.")
    made.add_picture(io.BytesIO(_PICTURE))
    return _saved(made)


def pictured_slides() -> bytes:
    made = pptx.Presentation()
    slide = made.slides.add_slide(made.slide_layouts[1])
    slide.shapes.title.text = "Before the picture."
    slide.shapes.add_picture(io.BytesIO(_PICTURE), Inches(1), Inches(3))
    return _saved(made)


def pictured_workbook() -> bytes:
    openpyxl: Any = importlib.import_module("openpyxl")  # untyped
    pictures: Any = importlib.import_module("openpyxl.drawing.image")
    made = openpyxl.Workbook()
    sheet = made.active
    sheet["A1"] = "Before the picture."
    sheet.add_image(pictures.Image(io.BytesIO(_PICTURE)), "C3")
    return _saved(made)


def merged_word(tables: int, rows: int, span: int) -> bytes:
    """``tables`` tables of ``rows`` rows, each row one real cell merged over ``span`` columns."""
    names: Any = importlib.import_module("docx.oxml.ns")
    made = docx.Document()
    for _ in range(tables):
        table = made.add_table(rows=rows, cols=1)
        for row in table.rows:
            cell = row._tr.tc_lst[0]
            found = cell.get_or_add_tcPr()
            grid = found.makeelement(names.qn("w:gridSpan"), {names.qn("w:val"): str(span)})
            found.append(grid)
            cell.p_lst[0].add_r().text = "ab"
        made.add_paragraph("Between.")
    return _saved(made)


def ragged_slides(tables: int, rows: int, width: int) -> bytes:
    """One table a slide: a first row of ``width`` cells, then rows of one cell each. Docling
    makes the grid ``rows`` by ``width``."""
    made = pptx.Presentation()
    for _ in range(tables):
        slide = made.slides.add_slide(made.slide_layouts[6])
        shape = slide.shapes.add_table(rows, width, 0, 0, Inches(9), Inches(5))
        head, *others = list(shape.table.rows)
        head.cells[0].text = "ab"
        for row in others:
            row.cells[0].text = "ab"
            for extra in row._tr.tc_lst[1:]:
                row._tr.remove(extra)
    return _saved(made)
