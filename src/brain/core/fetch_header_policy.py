"""Request and response header rules of the fetch layer (pure; no I/O; ``docs/work/M04-1.md`` 8, 9).

A header value the layer returns or sends is visible ASCII, space or tab, without leading or
trailing whitespace, and passes ``text_policy.text_ok`` within :data:`MAX_HEADER_VALUE_BYTES`; a
name is a lower-case RFC 9110 token. A response header that fails is dropped and counted, its name
never returned. Decisions on the response (content type, length, coding, ``Location``) read the
received headers before that filtering, so a dropped header never reads as an absent one.
"""

from __future__ import annotations

import re

from brain.core import text_policy
from brain.core.connector_errors import FetchFailed, FetchRefused
from brain.core.media_types import is_media_type

MAX_RESPONSE_HEADERS = 100
MAX_RESPONSE_HEADER_BYTES = 64 * 1024
MAX_HEADER_VALUE_BYTES = 8 * 1024
MAX_REQUEST_HEADERS = 32
MAX_CHARSET_LENGTH = 40
# Headers only the layer writes; a connector's request may not hold them (any case).
LAYER_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "upgrade",
        "te",
        "trailer",
        "expect",
        "accept-encoding",
        "user-agent",
        "cookie",
        "authorization",
        "forwarded",
    }
)
CODINGS = {"identity": "identity", "gzip": "gzip", "x-gzip": "gzip", "deflate": "deflate"}

_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_VALUE = re.compile(r"(?:[!-~](?:[\t !-~]*[!-~])?)?")
_MEDIA = re.compile(r"[!#$%&'*+.^_`|~0-9a-z-]+/[!#$%&'*+.^_`|~0-9a-z-]+")
_CHARSET = re.compile(r"[!#$%&'*+.^_`|~0-9a-z-]{1,40}")
_LENGTH = re.compile(r"[0-9]{1,18}")

Headers = tuple[tuple[str, str], ...]


def is_token(name: object) -> bool:
    return type(name) is str and _TOKEN.fullmatch(name) is not None


def value_ok(value: object) -> bool:
    """Visible ASCII, space or tab, no leading or trailing whitespace, and ``text_ok``."""
    return (
        text_policy.text_ok(value, MAX_HEADER_VALUE_BYTES)
        and isinstance(value, str)  # for the type checker: ``text_ok`` checked the exact type
        and _VALUE.fullmatch(value) is not None
    )


def layer_only(name: str) -> bool:
    lowered = name.lower()
    return lowered in LAYER_HEADERS or lowered.startswith("proxy-")


def check_request_headers(pairs: Headers) -> Headers:
    """The connector's headers, or :class:`FetchRefused` (``request_header``): at most
    :data:`MAX_REQUEST_HEADERS`, each name a token the layer does not write itself, each value
    by :func:`value_ok`."""
    if len(pairs) > MAX_REQUEST_HEADERS:
        raise FetchRefused("request_header")
    for name, value in pairs:
        if not is_token(name) or layer_only(name) or not value_ok(value):
            raise FetchRefused("request_header")
    return pairs


def too_large(raw: Headers) -> bool:
    """More than :data:`MAX_RESPONSE_HEADERS` fields or :data:`MAX_RESPONSE_HEADER_BYTES` in all
    (names and values in UTF-8, lone surrogates counted as three bytes)."""
    if len(raw) > MAX_RESPONSE_HEADERS:
        return True
    size = 0
    for name, value in raw:
        size += len(name.encode("utf-8", "surrogatepass")) + len(
            value.encode("utf-8", "surrogatepass")
        )
        if size > MAX_RESPONSE_HEADER_BYTES:
            return True
    return False


def returned_headers(raw: Headers) -> tuple[Headers, int]:
    """(kept, dropped): names in lower case, ``Set-Cookie`` removed (not counted), and every
    field whose name is not a token or whose value fails :func:`value_ok` dropped and counted."""
    kept: list[tuple[str, str]] = []
    dropped = 0
    for name, value in raw:
        lowered = name.lower() if type(name) is str else ""
        if lowered == "set-cookie":
            continue
        if is_token(lowered) and value_ok(value) and len(lowered) <= MAX_HEADER_VALUE_BYTES:
            kept.append((lowered, value))
        else:
            dropped += 1
    return tuple(kept), dropped


def values(raw: Headers, name: str) -> tuple[str, ...]:
    """Every received value of ``name`` (lower case), unfiltered."""
    return tuple(value for key, value in raw if type(key) is str and key.lower() == name)


def media_type(raw: Headers) -> str | None:
    """The ``Content-Type`` type/subtype in lower case, or None (absent, repeated or invalid)."""
    found = values(raw, "content-type")
    if len(found) != 1 or not value_ok(found[0]):
        return None
    candidate = found[0].split(";", 1)[0].strip(" \t").lower()
    if _MEDIA.fullmatch(candidate) is None or not is_media_type(candidate):
        return None
    return candidate


def charset(raw: Headers) -> str | None:
    """The ``charset`` parameter of a valid ``Content-Type``, a lower-case token of at most
    :data:`MAX_CHARSET_LENGTH` characters, or None."""
    if media_type(raw) is None:
        return None
    for parameter in values(raw, "content-type")[0].split(";")[1:]:
        key, _, value = parameter.strip(" \t").partition("=")
        if key.strip(" \t").lower() == "charset":
            candidate = value.strip(" \t").strip('"').lower()
            return candidate if _CHARSET.fullmatch(candidate) else None
    return None


def accepted(media: str | None, accept: tuple[str, ...]) -> bool:
    """``media`` matches one range of ``accept`` (``type/subtype`` or ``type/*``)."""
    if media is None:
        return False
    kind = media.split("/", 1)[0]
    return any(media == wanted or wanted == f"{kind}/*" for wanted in accept)


def content_length(raw: Headers) -> int | None:
    """The ``Content-Length``, None when absent, :class:`FetchFailed` (``protocol``) when it is
    repeated with different values or not a decimal number."""
    found = set(values(raw, "content-length"))
    if not found:
        return None
    if len(found) != 1:
        raise FetchFailed("protocol")
    value = found.pop()
    if _LENGTH.fullmatch(value) is None:
        raise FetchFailed("protocol")
    return int(value)


def coding(raw: Headers) -> str:
    """``identity``, ``gzip`` or ``deflate``: none or one coding; :class:`FetchFailed`
    (``encoding``) for any other, more than one, or an unreadable value."""
    found: list[str] = []
    for value in values(raw, "content-encoding"):
        if not value_ok(value):
            raise FetchFailed("encoding")
        found.extend(part.strip(" \t").lower() for part in value.split(",") if part.strip(" \t"))
    named = [CODINGS.get(part) for part in found]
    if any(name is None for name in named):
        raise FetchFailed("encoding")
    real = [name for name in named if name != "identity"]
    if len(real) > 1:
        raise FetchFailed("encoding")
    return real[0] if real and real[0] is not None else "identity"
