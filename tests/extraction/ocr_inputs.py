"""Synthetic inputs of the OCR tests (M07-6): PDFs made of the committed rasters of invented text
(``fixtures/ocr/``, made by ``make_ocr_pages.py``), images made here, and image headers with
nothing behind them. No real document."""

from __future__ import annotations

import io
import struct
import zlib
from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from tests.extraction.tika_scan_inputs import _stream

PAGES = Path(__file__).parent / "fixtures" / "ocr"
DPI = 200  # the resolution the committed rasters are made for

# One page for each language, in the order of the PDF, with words the tests look for. The rasters
# hold these lines; page six of the PDF of ``six_languages`` is blank.
LANGUAGES: dict[str, tuple[str, tuple[str, ...]]] = {
    "eng": (
        "The harbour office opens early on market days.\n"
        "Invented words about a quiet garden and a red bicycle.",
        ("harbour", "garden", "bicycle"),
    ),
    "swe": (
        "Vi köper smörgåsar och färsk ost på torget.\n"
        "Älgen går över ån när det är sommar och varmt.",
        ("smörgåsar", "färsk", "Älgen", "över"),
    ),
    "nor": (
        "Vi spiser blåbær og rugbrød på en lun kveld.\n"
        "Bjørnen sover i hiet hele den lange vinteren.",
        ("blåbær", "rugbrød", "Bjørnen"),
    ),
    "dan": (
        "Æblerne ligger på bordet ved den grønne sø.\nFløde og rødgrød smager bedst om søndagen.",
        ("Æblerne", "grønne", "rødgrød"),
    ),
    "fin": (
        "Jäätelöä syödään kesällä järven rannalla.\nPöydällä on lämmin leipä ja kylmä maito.",
        ("Jäätelöä", "järven", "Pöydällä"),
    ),
}


def raster(language: str) -> Image.Image:
    with Image.open(PAGES / f"{language}.png") as image:
        return image.convert("L")


def printed(text: str, size: tuple[int, int] = (1600, 500), points: int = 44) -> Image.Image:
    """English text only: the font that Pillow brings has no Nordic letters."""
    image = Image.new("L", size, 255)
    ImageDraw.Draw(image).multiline_text(
        (60, 60), text, font=ImageFont.load_default(size=points), fill=0, spacing=points
    )
    return image


def encoded(image: Image.Image, kind: str) -> bytes:
    out = io.BytesIO()
    image.save(out, kind)
    return out.getvalue()


def png_header(width: int, height: int) -> bytes:
    """A PNG that says its size and has nothing behind it."""
    header = struct.pack(">II", width, height) + b"\x08\x00\x00\x00\x00"
    chunk = struct.pack(">I", 13) + b"IHDR" + header
    return b"\x89PNG\r\n\x1a\n" + chunk + struct.pack(">I", zlib.crc32(chunk[4:]))


def text_page(words: str) -> tuple[str, None]:
    return (f"BT /F1 12 Tf 72 720 Td ({words}) Tj ET", None)


def scan(image: Image.Image, over: str = "") -> tuple[str, Image.Image]:
    """A page that is the picture, with the content stream ``over`` drawn on it."""
    return (over, image)


def document(
    pages: Sequence[tuple[str, Image.Image | None]],
    *,
    bookmarks: Sequence[str] = (),
    box: tuple[int, int] = (595, 842),
) -> bytes:
    """A PDF of the pages: a content stream and a picture that fills the page, or none."""
    objects: list[bytes] = [b"", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids: list[int] = []
    for content, image in pages:
        resources = "/Font << /F1 3 0 R >>"
        width, height = box
        if image is not None:
            width = image.width * 72 // DPI
            height = image.height * 72 // DPI
            head = (
                f"/Type /XObject /Subtype /Image /Width {image.width} /Height {image.height} "
                "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode"
            )
            objects.append(_stream(head, zlib.compress(image.tobytes())))
            resources += f" /XObject << /S {len(objects)} 0 R >>"
            content = f"q {width} 0 0 {height} 0 0 cm /S Do Q {content}"
        objects.append(_stream("", content.encode()))
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
            f"/Resources << {resources} >> /Contents {len(objects)} 0 R >>".encode()
        )
        kids.append(len(objects))
    outlines = ""
    if bookmarks:
        root = len(objects) + 1
        entries = [root + 1 + number for number in range(len(bookmarks))]
        objects.append(
            f"<< /Type /Outlines /First {entries[0]} 0 R /Last {entries[-1]} 0 R "
            f"/Count {len(entries)} >>".encode()
        )
        for number, title in enumerate(bookmarks):
            nxt = f"/Next {entries[number + 1]} 0 R" if number + 1 < len(entries) else ""
            objects.append(
                f"<< /Title ({title}) /Parent {root} 0 R {nxt} "
                f"/Dest [{kids[0]} 0 R /Fit] >>".encode()
            )
        outlines = f"/Outlines {root} 0 R"
    objects[0] = f"<< /Type /Catalog /Pages 2 0 R {outlines} >>".encode()
    refs = " ".join(f"{kid} 0 R" for kid in kids)
    objects[1] = f"<< /Type /Pages /Kids [{refs}] /Count {len(kids)} >>".encode()
    return _assembled(objects)


def _assembled(objects: Sequence[bytes]) -> bytes:
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def six_languages() -> bytes:
    """A scanned PDF: one page for each language, then a blank page."""
    blank = Image.new("L", raster("eng").size, 255)
    return document([scan(raster(language)) for language in LANGUAGES] + [scan(blank)])
