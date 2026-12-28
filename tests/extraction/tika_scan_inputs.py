"""A synthetic PDF of pages with and without text, made here (M07-15). Its "scan" is a raster of
drawn bars, not a real document."""

from __future__ import annotations

import zlib

SIDE = 200
KNOWN_LIMIT_PAGE = 7  # a page number beside a scan: nobody notices the scan


def _raster(*, white: bool) -> bytes:
    """Grey pixels: all white, or dark bars such as lines of print leave."""

    def row(y: int) -> bytes:
        inked = not white and y % 20 < 8
        return bytes(0 if inked and 20 < x < 180 and x % 9 < 6 else 255 for x in range(SIDE))

    return b"".join(row(y) for y in range(SIDE))


def _stream(head: str, data: bytes) -> bytes:
    return f"<< {head} /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"


def _text(words: str) -> str:
    return f"BT /F1 12 Tf 72 720 Td ({words}) Tj ET"


def _picture(name: str) -> str:
    return f"q 400 0 0 400 100 200 cm /{name} Do Q"


def mixed_pdf(pages: tuple[str, ...]) -> bytes:
    """A PDF whose pages are the content streams given; ``Scan`` and ``White`` are pictures."""
    image = (
        f"/Type /XObject /Subtype /Image /Width {SIDE} /Height {SIDE} /ColorSpace /DeviceGray "
        "/BitsPerComponent 8 /Filter /FlateDecode"
    )
    kids = " ".join(f"{6 + 2 * n} 0 R" for n in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _stream(image, zlib.compress(_raster(white=False))),
        _stream(image, zlib.compress(_raster(white=True))),
    ]
    resources = "<< /Font << /F1 3 0 R >> /XObject << /Scan 4 0 R /White 5 0 R >> >>"
    for number, content in enumerate(pages):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources {resources} "
            f"/Contents {7 + 2 * number} 0 R >>".encode()
        )
        objects.append(_stream("", content.encode()))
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


PAGE_TEXTS = {1: "First invented page.", 6: "Words beside a scan.", 8: "Last invented page."}


def eight_pages() -> bytes:
    """The table of the work file: text, a scan, nothing, a white picture, a drawing, text and a
    scan, a page number and a scan, text."""
    return mixed_pdf(
        (
            _text(PAGE_TEXTS[1]),
            _picture("Scan"),
            "",
            _picture("White"),
            "72 72 m 540 720 l S 72 720 m 540 72 l S",
            f"{_text(PAGE_TEXTS[6])} {_picture('Scan')}",
            f"{_text(str(KNOWN_LIMIT_PAGE))} {_picture('Scan')}",
            _text(PAGE_TEXTS[8]),
        )
    )


def pictures_alone(count: int = 3) -> bytes:
    return mixed_pdf((_picture("Scan"),) * count)
