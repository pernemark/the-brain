"""The rules of the Tika adapter (M07-4 decisions 2 to 4; pure: no I/O).

The media types it claims, the version and the digest that put Tika's limits into the record key,
the encrypted-package rule and what each answer of ``PUT /tika/xml`` means. Read from the Apache
Tika 4.3.0 sources (``PipesParsingHelper.mapStatusToHttpResponse``).
"""

from __future__ import annotations

import json
from typing import Any

TIKA_VERSION = "4.3.0"
TIMEOUT_SECONDS = 240
HEAP_MIB = 512
NAME = "tika"
VERSION = f"3/tika-{TIKA_VERSION}/t{TIMEOUT_SECONDS}s/h{HEAP_MIB}m"
"""The adapter version: its own (the leading number), Tika's, Tika's per-task time-out and the
parsing JVM's heap, as ``scripts/dev/tika/tika-config.json`` sets them."""

# SHA-256 of the canonical JSON of the whole tika-config.json and the `tika` service's command,
# environment, tmpfs and mem_limit as `docker compose config` renders them, and of what builds its
# image: the Dockerfile's TIKA_IMAGE and the stage `tika` without its comments, so Tesseract and the
# language data too (tests/extraction/test_tika_registration.py). The rule when it changes: if the
# change can alter what Tika answers for some document (a limit, heap, time-out, temp space, an
# enabled parser or option), the adapter version's leading number goes up too (`2/...`); a change
# that cannot (a port, a health check) updates the digest only, and the pull request says which.
TIKA_SETTINGS_DIGEST = "3c66003eded0e89ab6944196cc04d0e01177bf0191be642a2ced23d18d14f52a"

VERSION_BODY = f"Apache Tika {TIKA_VERSION}".encode()
"""The exact answer of ``GET /version``."""

_OOXML = "application/vnd.openxmlformats-officedocument."
MEDIA_TYPES = frozenset(
    {
        "application/pdf",
        f"{_OOXML}wordprocessingml.document",
        f"{_OOXML}presentationml.presentation",
        "application/msword",
        "application/vnd.ms-powerpoint",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.oasis.opendocument.presentation",
        "application/rtf",
        "text/rtf",
        "application/epub+zip",
        "message/rfc822",
        "application/vnd.ms-outlook",
        "image/png",
        "image/jpeg",
    }
)
IMAGES = frozenset({"image/png", "image/jpeg"})

# The one route on which the engine runs (M07-6): the preset `ocr` of tika-config.json.
OCR_PATH = "/tika/preset/ocr/xml"
OCR_TIMEOUT_SECONDS = 200  # the preset's task time-out, as tika-config.json sets it
OCR_EXCHANGE_SECONDS = OCR_TIMEOUT_SECONDS + 15.0  # Tika's grace is 5 s
OCR_ONLY_AFTER_SECONDS = 60.0  # a PDF is asked again only if the ordinary route took less
MAX_IMAGE_PIXELS = 40_000_000
MAX_IMAGE_SIDE = 20_000
MIN_IMAGE_WIDTH = 200
MIN_IMAGE_HEIGHT = 100
# An OOXML package is a zip; one that starts like a compound file is an encrypted package.
COMPOUND_FILE_SIGNATURE = bytes.fromhex("d0cf11e0a1b11ae1")

_PRESENTATIONS = frozenset(
    {
        f"{_OOXML}presentationml.presentation",
        "application/vnd.ms-powerpoint",
        "application/vnd.oasis.opendocument.presentation",
    }
)


def numbered_layout(essence: str) -> str | None:
    """``paged`` for a PDF, ``slides`` for a presentation, else ``None``: only the document itself
    can give page or slide numbers, never one embedded in it (a mail's attachment)."""
    if essence == "application/pdf":
        return "paged"
    return "slides" if essence in _PRESENTATIONS else None


_REFUSED = {415: "unsupported_media_type", 413: "too_large", 422: "corrupt"}


def is_encrypted_package(essence: str, content: bytes) -> bool:
    return essence.startswith(_OOXML) and content.startswith(COMPOUND_FILE_SIGNATURE)


def refusal_reason(status: int) -> str | None:
    """The adapter's failure reason for a status that needs no body, else ``None``. A 422 has the
    partial content in its body and no detail, so that is dropped: what is missing is unknown."""
    return _REFUSED.get(status)


def is_outage(status: int) -> bool:
    """429 (every parsing client busy), a redirect, or 500 (Tika's own fetch, emit and
    initialisation failures): the service, not the content."""
    return status in (429, 500) or 300 <= status < 400


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("duplicate key")
    return found


def _body_status(body: bytes) -> str | None:
    try:
        parsed = json.loads(body.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (ValueError, RecursionError):
        return None
    status = parsed.get("status") if type(parsed) is dict else None
    return status if type(status) is str else None


def unavailable_503(body: bytes) -> str | None:
    """What a 503 says: ``too_large`` (the document needs more than Tika's time or heap), ``crash``
    (the document crashed the parsing JVM), or ``None`` (the service is out). Only ``status`` is
    read; ``message`` can hold a server stack trace and is never used."""
    status = _body_status(body)
    if status in ("TIMEOUT", "OOM"):
        return "too_large"
    return "crash" if status == "UNSPECIFIED_CRASH" else None
