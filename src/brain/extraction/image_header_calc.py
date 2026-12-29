"""What a PNG or JPEG says about its size, read from its header fields (M07-6 decision 7; pure: no
I/O, and **no image is ever decoded here**).

Only the ``IHDR`` chunk of a PNG and the first frame header of a JPEG are read, by their lengths,
with a bound on the number of segments. A header that is not there, or that says no size, gives
``None``. The signature, not the media type the source gave, says which of the two it is.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

_PNG = b"\x89PNG\r\n\x1a\n"
_PNG_HEADER = b"\x00\x00\x00\x0dIHDR"
_JPEG = b"\xff\xd8"
# SOF0 to SOF15, without DHT (C4), JPG (C8) and DAC (CC), which are not frame headers.
_FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_ALONE = frozenset({0x01, *range(0xD0, 0xD8)})  # markers without a length
_END = frozenset({0xD9, 0xDA})  # the image ends, or its data starts, before any frame header
MAX_SEGMENTS = 4096
MAX_FILL_BYTES = 1024


@dataclass(frozen=True, slots=True)
class ImageHeader:
    essence: str
    width: int
    height: int


def image_header(content: bytes) -> ImageHeader | None:
    if content.startswith(_PNG):
        if content[8:16] != _PNG_HEADER or len(content) < 24:
            return None
        width, height = struct.unpack_from(">II", content, 16)
        return _sized("image/png", width, height)
    if content.startswith(_JPEG):
        return _jpeg(content)
    return None


def _sized(essence: str, width: int, height: int) -> ImageHeader | None:
    return ImageHeader(essence, width, height) if width and height else None


def _jpeg(content: bytes) -> ImageHeader | None:
    position = len(_JPEG)
    for _ in range(MAX_SEGMENTS):
        fill = 0
        while content[position : position + 1] == b"\xff" and fill < MAX_FILL_BYTES:
            position += 1
            fill += 1
        if not fill or position >= len(content):
            return None
        marker = content[position]
        position += 1
        if marker in _ALONE:
            continue
        if marker in _END or position + 2 > len(content):
            return None
        length = int.from_bytes(content[position : position + 2], "big")
        if marker in _FRAMES:
            if length < 8 or position + 7 > len(content):
                return None
            height, width = struct.unpack_from(">HH", content, position + 3)
            return _sized("image/jpeg", width, height)
        if length < 2:
            return None
        position += length
    return None
