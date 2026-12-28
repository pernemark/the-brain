"""Bounds, reason codes and value rules of the document model (pure: no I/O).

``brain.extraction.document`` and ``brain.extraction.document_codec`` both read the limits here,
so the constructors and the decoder can never accept different documents.
"""

from __future__ import annotations

import re

from brain.core.content_store import validate_hash
from brain.core.media_types import is_media_type

ELEMENT_KINDS = ("heading", "text", "table", "notes", "sheet")
LAYOUTS = ("paged", "slides", "sections", "lines", "sheets")
# Stored parts name a reason by its place in this tuple (``parts_place_calc``): add at the end only.
PART_FAILURE_REASONS = ("unreadable", "ocr_unreadable", "unsupported", "too_large", "no_text")
ADAPTER_REASONS = ("unsupported_media_type", "too_large", "encrypted", "corrupt")
GUARD_REASONS = ("timeout", "extractor_error", "invalid_output", "output_too_large")
FAILURE_REASONS = ADAPTER_REASONS + GUARD_REASONS


def stops_fallback(reason: str | None, input_over_bound: bool) -> bool:
    """Whether a failed candidate ends the fallback (M07-4 decision 5). No other extractor reads an
    encrypted file, and the input bound (``max_item_bytes``) is the same for every candidate. An
    adapter's own ``too_large`` does not stop it: another adapter may need less."""
    return reason == "encrypted" or (reason == "too_large" and input_over_bound)


FAMILIES = (
    "text",
    "markup",
    "code",
    "pdf",
    "office",
    "slides",
    "sheets",
    "image",
    "generic",
    "fake",
)

MAX_HEADING_LEVEL = 6
MAX_ELEMENT_CHARS = 1_000_000
MAX_TABLE_CELLS = 1_000_000
MAX_ELEMENTS = 200_000
MAX_PART_FAILURES = 100_000
MAX_DOCUMENT_CHARS = 32_000_000
MAX_ENCODED_BYTES = 128 * 1024 * 1024
FORMAT_VERSION = 1

_ESSENCE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}")
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_VERSION = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]{0,62}[\x21-\x7e])?")


def is_text(value: object) -> bool:
    """True for exactly a ``str`` that encodes as UTF-8 (no lone surrogate), has no NUL and is at
    most ``MAX_ELEMENT_CHARS`` characters. Text is never normalised."""
    if type(value) is not str or len(value) > MAX_ELEMENT_CHARS or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def is_blank(value: str) -> bool:
    """True if ``value`` is empty or only whitespace."""
    return value.strip() == ""


def is_hash(value: object) -> bool:
    """True for exactly a ``str`` of 64 lower-case hex digits."""
    if type(value) is not str:
        return False
    try:
        validate_hash(value)
    except ValueError:
        return False
    return True


def essence_of(media_type: object) -> str | None:
    """The lower-case ``type/subtype`` of a media type, without parameters, or ``None`` if the
    value is not a media type or its essence is not of the restricted-name form."""
    if not is_media_type(media_type):
        return None
    essence = media_type.partition(";")[0].strip(" ").lower()
    return essence if _ESSENCE.fullmatch(essence) is not None else None


def is_essence(value: object) -> bool:
    """True for exactly a ``str`` that is its own essence."""
    return type(value) is str and essence_of(value) == value


def is_adapter_name(value: object) -> bool:
    return type(value) is str and _NAME.fullmatch(value) is not None


def is_adapter_version(value: object) -> bool:
    return type(value) is str and _VERSION.fullmatch(value) is not None
