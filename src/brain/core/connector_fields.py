"""Field checks for the contract's value types (``connector_values``, ``connector_evidence``).

Every check raises :class:`InvalidValue` with fixed text that names the field, never its value.

Paths, links and media types are validated as values only. Nothing in the contract fetches a
URL: fetching external URLs is the SSRF-guarded fetch layer of the connectors (M04), and a
canonical link is limited here to an absolute ``http``/``https`` URL without credentials, so a
``javascript:`` or ``file:`` link never reaches a result (D4).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from datetime import datetime
from urllib.parse import urlsplit

from brain.core.connector_errors import InvalidValue
from brain.core.media_types import is_media_type

MAX_PATH_LENGTH = 4096
MAX_URL_LENGTH = 2048
MAX_PORT = 65535
URL_SCHEMES = ("http", "https")
# A backslash and characters that look like a slash: none may stand in for a separator.
SLASH_LOOKALIKES = frozenset(
    "\\"  # reverse solidus
    "\u2215"  # division slash
    "\u2044"  # fraction slash
    "\u29f8"  # big solidus
    "\uff0f"  # fullwidth solidus
    "\ufe68"  # small reverse solidus
    "\uff3c"  # fullwidth reverse solidus
)
_ASCII_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")


def text(value: object, what: str) -> str:
    """``value`` if it is a non-blank string, else :class:`InvalidValue` naming ``what`` only."""
    if type(value) is not str or not value.strip():
        raise InvalidValue(f"{what} must be a non-blank string")
    return value


def optional_text(value: object, what: str) -> str | None:
    return None if value is None else text(value, what)


def aware(value: object, what: str) -> datetime:
    """A timezone-aware ``datetime`` of exactly that type.

    A subclass is refused: it could override comparison and pass a future time as a past one.
    """
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise InvalidValue(f"{what} must be a timezone-aware datetime")
    return value


def as_tuple(value: object, item_type: type, what: str) -> tuple[object, ...]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise InvalidValue(f"{what} must be a sequence")
    items = tuple(value)
    if not all(type(item) is item_type for item in items):
        raise InvalidValue(f"{what} holds a value of the wrong type")
    return items


def _has_control(value: str) -> bool:
    return any(unicodedata.category(char)[0] == "C" for char in value)


def _drive_letter(segment: str) -> bool:
    return len(segment) >= 2 and segment[0] in _ASCII_LETTERS and segment[1] == ":"


def path(value: object, what: str = "path") -> str:
    """A relative path at the source: ``/``-separated, at most 4096 characters.

    Refused: a leading ``/`` (and ``//``), a trailing ``/``, an empty, ``.`` or ``..`` segment, a
    control character (NUL included), a backslash or a character that looks like a slash
    (:data:`SLASH_LOOKALIKES`), and a first segment that starts with a drive letter (``C:``,
    ``c:x``). A trailing ``/`` makes an empty last segment: a connector maps a directory-like or
    root location to a stable name of its own (a web root or ``docs/`` to a fixed segment such as
    ``index`` or ``docs``), never to an empty one.

    This is a value contract, not a traversal guard: no connector or store builds a filesystem
    path from a source path.
    """
    checked = text(value, what)
    if len(checked) > MAX_PATH_LENGTH or _has_control(checked):
        raise InvalidValue(f"{what} is too long or holds a control character")
    if not SLASH_LOOKALIKES.isdisjoint(checked):
        raise InvalidValue(f"{what} holds a backslash or a character that looks like a slash")
    segments = checked.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        raise InvalidValue(f"{what} must be relative, without empty, '.' or '..' segments")
    if _drive_letter(segments[0]):
        raise InvalidValue(f"{what} must not start with a drive letter")
    return checked


def optional_path(value: object, what: str = "path") -> str | None:
    return None if value is None else path(value, what)


def media_type(value: object) -> str:
    """A media type as :func:`brain.core.media_types.is_media_type` accepts it (the same rule as
    the content store's), else :class:`InvalidValue`."""
    if not is_media_type(value):
        raise InvalidValue("media_type must be printable ASCII of the form type/subtype")
    return value


def _port_ok(netloc: str) -> bool:
    """True if ``netloc`` has no port, or a port of ASCII digits from 1 to 65535."""
    rest = netloc.rpartition("]")[2] if netloc.startswith("[") else netloc
    if ":" not in rest:
        return True
    host, _, port = rest.partition(":")
    if netloc.startswith("[") and host:
        return False  # something between the bracketed host and the colon
    return port.isascii() and port.isdigit() and 1 <= int(port) <= MAX_PORT


def canonical_url(value: object) -> str:
    """An absolute ``http``/``https`` URL with a host, no credentials, no whitespace or control
    character, at most 2048 characters, and either no port or a port of ASCII digits from 1 to
    65535 (an empty port, ``:0`` and ``:65536`` are refused)."""
    checked = text(value, "canonical_url")
    if (
        len(checked) > MAX_URL_LENGTH
        or _has_control(checked)
        or any(unicodedata.category(char)[0] == "Z" for char in checked)
    ):
        raise InvalidValue("canonical_url is too long or holds a space or control character")
    try:
        parts = urlsplit(checked)
        parts.port  # noqa: B018  # raises ValueError for a port it cannot read; never shown
    except ValueError:
        raise InvalidValue("canonical_url is not a URL") from None
    if parts.scheme not in URL_SCHEMES or not parts.hostname or "@" in parts.netloc:
        raise InvalidValue("canonical_url must be an absolute http(s) URL without credentials")
    if not _port_ok(parts.netloc):
        raise InvalidValue("canonical_url must have no port or a port from 1 to 65535")
    return checked
