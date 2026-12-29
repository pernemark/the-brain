"""The size of a PNG or JPEG from its header fields alone (M07-6 decision 7). Synthetic bytes."""

from __future__ import annotations

import io
import struct
import tracemalloc

import pytest
from PIL import Image

from brain.extraction import image_header_calc
from brain.extraction.image_header_calc import ImageHeader, image_header
from tests.extraction.ocr_inputs import png_header


def saved(kind: str, width: int, height: int, **options: object) -> bytes:
    out = io.BytesIO()
    Image.new("L", (width, height), 255).save(out, kind, **options)
    return out.getvalue()


@pytest.mark.parametrize(
    "options", [{}, {"progressive": True}, {"exif": b"Exif\x00\x00" + b"x" * 500}]
)
def test_a_jpeg_says_its_size(options: dict[str, object]) -> None:
    content = saved("JPEG", 321, 123, **options)
    assert image_header(content) == ImageHeader("image/jpeg", 321, 123)


def test_a_png_says_its_size_from_its_first_bytes() -> None:
    assert image_header(saved("PNG", 321, 123)[:24]) == ImageHeader("image/png", 321, 123)
    assert image_header(png_header(60_000, 7)) == ImageHeader("image/png", 60_000, 7)


def segment(marker: int, data: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(data) + 2) + data


FRAME = segment(0xC0, struct.pack(">BHHB", 8, 100, 200, 1) + b"\x01\x11\x00")


def test_fill_bytes_and_markers_without_a_length_are_passed_over() -> None:
    content = b"\xff\xd8\xff\xff\x01\xff\xd0" + segment(0xC4, b"\x00" * 20) + FRAME
    assert image_header(content) == ImageHeader("image/jpeg", 200, 100)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"GIF89a",
        b"II*\x00",
        b"\x89PNG\r\n\x1a\n",
        b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIDAT" + b"\x00" * 13,
        png_header(0, 5),
        png_header(5, 0),
        b"\xff\xd8",
        b"\xff\xd8garbage",
        b"\xff\xd8\xff\xd9",
        b"\xff\xd8" + segment(0xDA, b"\x00" * 6) + FRAME,  # the data starts before any size
        b"\xff\xd8" + b"\xff\xe0\x00\x01" + FRAME,
        b"\xff\xd8\xff\xc0\x00\x11\x08",
        b"\xff\xd8" + segment(0xC0, struct.pack(">BHHB", 8, 0, 200, 1) + b"\x01\x11\x00"),
    ],
)
def test_a_file_that_says_no_size(content: bytes) -> None:
    assert image_header(content) is None


def test_the_segments_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    content = b"\xff\xd8" + segment(0xE0, b"") * 3 + FRAME
    monkeypatch.setattr(image_header_calc, "MAX_SEGMENTS", 4)
    assert image_header(content) is not None
    monkeypatch.setattr(image_header_calc, "MAX_SEGMENTS", 3)
    assert image_header(content) is None
    assert image_header(b"\xff\xd8" + b"\xff" * 10_000 + FRAME[1:]) is None


def test_no_image_is_decoded() -> None:
    content = png_header(100_000, 100_000)
    tracemalloc.start()
    try:
        assert image_header(content) is not None
        assert tracemalloc.get_traced_memory()[1] < 100_000
    finally:
        tracemalloc.stop()
