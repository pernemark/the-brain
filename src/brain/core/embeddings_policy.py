"""Pure rules of the embeddings port (``docs/work/M08-1.md`` 1, 3, 4, 8). No I/O.

Bounds, the model-space field rules, vector checks and the retry delay.
"""

from __future__ import annotations

import math
import re
import unicodedata

MAX_DIMENSION = 4096
MAX_TEXTS_PER_CALL = 1024
MAX_TEXT_CHARS_LIMIT = 100_000
MAX_PREFIX_CHARS = 64
PURPOSES = ("query", "document")
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 30

_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*")
_RETRY_AFTER = re.compile(r"[0-9]{1,2}")


def model_ok(value: object) -> bool:
    return type(value) is str and 1 <= len(value) <= 128 and _MODEL.fullmatch(value) is not None


def version_ok(value: object) -> bool:
    return (
        type(value) is str and 1 <= len(value) <= 64 and all("!" <= char <= "~" for char in value)
    )


def dimension_ok(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAX_DIMENSION


def prefix_ok(value: object) -> bool:
    if type(value) is not str or len(value) > MAX_PREFIX_CHARS:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return all(unicodedata.category(char) != "Cc" for char in value)


def normalise(vector: tuple[float, ...]) -> tuple[float, ...] | None:
    """The unit-length vector, or None if its norm is zero, subnormal or not finite."""
    norm = math.sqrt(sum(value * value for value in vector))
    if not math.isfinite(norm) or norm <= 0.0:
        return None
    scaled = tuple(value / norm for value in vector)
    return scaled if all(math.isfinite(value) for value in scaled) else None


def backoff_seconds(attempt: int) -> float:
    """The delay after failed attempt ``attempt`` (1-based): 0.5 s doubling, at most 8 s."""
    return min(8.0, 0.5 * 2 ** (attempt - 1))


def retry_after_seconds(status: int, header: str | None) -> float | None:
    """A ``Retry-After`` of whole seconds, 0 to 30, on a ``429`` or ``503``; None otherwise."""
    if status not in (429, 503) or header is None:
        return None
    if _RETRY_AFTER.fullmatch(header.strip(" \t")) is None:
        return None
    seconds = int(header.strip(" \t"))
    return float(seconds) if seconds <= MAX_RETRY_AFTER_SECONDS else None


def retry_delay(attempt: int, status: int | None, retry_after: str | None) -> float:
    """The wait before the next attempt: the server's ``Retry-After`` if valid, else backoff."""
    advised = None if status is None else retry_after_seconds(status, retry_after)
    return backoff_seconds(attempt) if advised is None else advised


def reason_for_status(status: int) -> str:
    """The failure reason of a status that is not ``2xx``."""
    if status == 429:
        return "rate_limited"
    if status in (401, 403):
        return "unauthorised"
    if status in RETRYABLE_STATUSES:
        return "unavailable"
    return "rejected"
