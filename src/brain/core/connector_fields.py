"""Field checks for the contract's value types (``connector_values``, ``connector_evidence``).

Every check raises :class:`InvalidValue` with fixed text that names the field, never its value.

Paths, links and media types are validated as values only. Nothing in the contract fetches a
URL: fetching external URLs is the SSRF-guarded fetch layer of the connectors (M04), and a
canonical link is limited here to an absolute ``http``/``https`` URL without credentials, so a
``javascript:`` or ``file:`` link never reaches a result (D4).
"""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import cast
from urllib.parse import urlsplit

from brain.core import text_policy
from brain.core.connector_errors import InvalidValue
from brain.core.exact_types import is_exactly
from brain.core.media_types import is_media_type
from brain.core.principals import INVISIBLE_CODE_POINTS
from brain.core.utc_times import to_utc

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
    "\u2216"  # set minus
    "\u2571"  # box drawings light diagonal
    "\u27cb"  # mathematical rising diagonal
    "\u2f03"  # Kangxi radical slash
)
# Characters that read as a full stop: ASCII, ideographic (U+3002) and halfwidth ideographic.
DOT_LIKE = frozenset(".\u3002\uff61")
_ASCII_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")


def text(value: object, what: str) -> str:
    """``value`` if it is a non-blank string, else :class:`InvalidValue` naming ``what`` only."""
    if type(value) is not str or not value.strip():
        raise InvalidValue(f"{what} must be a non-blank string")
    return value


def one_of(value: object, allowed: tuple[str, ...], what: str) -> str:
    """``value`` if it is exactly a ``str`` equal to one of ``allowed``, else :class:`InvalidValue`.

    Exactly ``str``: a subclass could override ``__eq__`` and match every allowed value.
    """
    if type(value) is not str or value not in allowed:
        raise InvalidValue(f"unknown {what}")
    return value


def optional_text(value: object, what: str) -> str | None:
    return None if value is None else text(value, what)


def history_pairs(value: object) -> tuple[tuple[str, str], ...]:
    """``value`` as a tuple of (collection external_id, history), both non-blank strings, with no
    collection twice."""
    found: list[tuple[str, str]] = []
    for pair in as_tuple(value, tuple, "histories"):
        parts = cast("tuple[object, ...]", pair)
        if len(parts) != 2:
            raise InvalidValue("a history is a pair of a collection and a name")
        found.append((text(parts[0], "collection external_id"), text(parts[1], "history")))
    if len({collection for collection, _ in found}) != len(found):
        raise InvalidValue("a collection has two histories")
    return tuple(found)


def aware(value: object, what: str) -> datetime:
    """``value`` as a new stdlib UTC ``datetime`` (:func:`brain.core.utc_times.to_utc`).

    Refused: anything but exactly a ``datetime`` (a subclass could override comparison and pass a
    future time as a past one), a naive one, and one whose ``tzinfo`` is not a stdlib
    ``timezone`` or ``ZoneInfo`` (a ``tzinfo`` subclass could raise or shift the time later).
    The connector's ``tzinfo`` is never kept: callers store the returned value.
    """
    normalised = to_utc(value)
    if normalised is None:
        raise InvalidValue(f"{what} must be a timezone-aware datetime with a stdlib tzinfo")
    return normalised


def as_tuple(value: object, item_type: type, what: str) -> tuple[object, ...]:
    if not is_exactly(value, tuple, list):  # never isinstance: a metaclass could answer it
        raise InvalidValue(f"{what} must be a tuple or a list")
    items = tuple(cast("tuple[object, ...] | list[object]", value))
    if not all(type(item) is item_type for item in items):
        raise InvalidValue(f"{what} holds a value of the wrong type")
    return items


def _has_control(value: str) -> bool:
    return any(unicodedata.category(char)[0] == "C" for char in value)


def _has_blank_or_hidden(value: str) -> bool:
    """A separator other than the ASCII space (U+2028, U+3000, no-break spaces) or an invisible
    character of another category (U+3164 Hangul filler and the rest of
    :data:`brain.core.principals.INVISIBLE_CODE_POINTS`)."""
    return any(
        (unicodedata.category(char)[0] == "Z" and char != " ") or ord(char) in INVISIBLE_CODE_POINTS
        for char in value
    )


def _bad_segment(segment: str) -> bool:
    """Empty, or nothing but dots (``.``, U+3002, U+FF61) once spaces and combining marks are set
    aside: ``.``, ``..``, ``. ``, `` ..``, ``.`` followed by U+0301."""
    core = "".join(c for c in segment if c != " " and unicodedata.category(c)[0] != "M")
    return set(core) <= DOT_LIKE


def _drive_letter(segment: str) -> bool:
    return len(segment) >= 2 and segment[0] in _ASCII_LETTERS and segment[1] == ":"


def path(value: object, what: str = "path") -> str:
    """A relative path at the source: ``/``-separated, at most 4096 characters.

    Refused: text that is not NFC, and anything below in the path as given OR in its NFKC-folded
    form (so a fullwidth colon, letter or full stop, or U+2100, which folds to ``a/c``, cannot
    stand in; the folded form is only checked, never required): a leading ``/`` (and ``//``), a
    trailing ``/``, an empty segment, a segment of nothing but dots once spaces and combining marks
    are set aside (``.``, ``..``, ``. ``, U+3002); a control character (NUL included), a
    separator other than the ASCII space (U+2028, U+3000), an invisible character (U+3164); a
    backslash or a character that looks like a slash (:data:`SLASH_LOOKALIKES`); and a first
    segment that starts with a drive letter (``C:``, ``c:x``). A trailing ``/`` makes an empty
    last segment: a connector maps a directory-like or root location to a stable name of its own
    (a web root or ``docs/`` to a fixed segment such as ``index`` or ``docs``), never to an empty
    one.

    This is a value contract, not a traversal guard: no connector or store builds a filesystem
    path from a source path.
    """
    if not text_policy.text_ok(value, text_policy.MAX_PATH_BYTES):
        raise InvalidValue(f"{what} is not text the core accepts")
    checked = text(value, what)
    if len(checked) > MAX_PATH_LENGTH or not unicodedata.is_normalized("NFC", checked):
        raise InvalidValue(f"{what} is too long or is not NFC")
    _check_structure(checked, what)
    folded = unicodedata.normalize("NFKC", checked)
    if folded != checked:
        # The same rules on the compatibility-folded form: a fullwidth colon or letter, U+2100
        # (folds to ``a/c``) or a fullwidth full stop must not stand in for what is refused.
        if folded.count("/") != checked.count("/"):
            raise InvalidValue(f"{what} holds a character that folds to a slash")
        _check_structure(folded, what)
    return checked


def _check_structure(form: str, what: str) -> None:
    """The structural rules, applied to the path as given and to its NFKC-folded form."""
    if _has_control(form) or _has_blank_or_hidden(form):
        raise InvalidValue(f"{what} holds a control, separator or invisible character")
    if not SLASH_LOOKALIKES.isdisjoint(form):
        raise InvalidValue(f"{what} holds a backslash or a character that looks like a slash")
    segments = form.split("/")
    if any(_bad_segment(segment) for segment in segments):
        raise InvalidValue(f"{what} must be relative, without empty, '.' or '..' segments")
    if _drive_letter(segments[0]):
        raise InvalidValue(f"{what} must not start with a drive letter")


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
    # Normal form only: no leading zero (``:0443`` is refused, as is ``:0``).
    return port.isascii() and port.isdigit() and port[0] != "0" and int(port) <= MAX_PORT


def canonical_url(value: object) -> str:
    """An absolute ``http``/``https`` URL with a host, no credentials, no whitespace or control
    character, at most 2048 characters, and either no port or a port in normal form: ASCII digits
    from 1 to 65535 without a leading zero (an empty port, ``:0``, ``:0443`` and ``:65536`` are
    refused)."""
    if not text_policy.text_ok(value, text_policy.MAX_URL_BYTES):
        raise InvalidValue("canonical_url is not text the core accepts")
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
