"""The relationship vocabulary and its bounds (pure; no I/O).

Later items add a predicate or a method here, in their own pull request, with a test.
"""

from __future__ import annotations

import re
import unicodedata

from brain.core.text_policy import MAX_KEY_BYTES, text_ok

PREDICATES = frozenset(
    {
        "links_to",
        "mentions",
        "defines",
        "depends_on",
        "manages",
        "has_parent",
        "has_module",
        "uses",
        "related_to",
    }
)
SINGLE_VALUED = frozenset({"has_parent"})
EXPLICIT_METHODS = frozenset({"link", "issue_key", "maven_pom", "openapi", "sql_migration", "scip"})
INFERRED_METHODS = frozenset({"embedding", "co_reference"})
REVIEW_STATUSES = frozenset({"explicit", "candidate", "confirmed", "rejected"})
REVIEWABLE_STATUSES = frozenset({"candidate", "confirmed", "rejected"})

MAX_QUALIFIER_BYTES = 1024
MAX_CLAIMS = 10_000
MAX_EDGES = 10_000

_PREFIX = re.compile(r"[a-z][a-z0-9_]{0,31}")


def is_predicate(value: object) -> bool:
    """Exactly ``str`` and one of :data:`PREDICATES`."""
    return type(value) is str and value in PREDICATES


def is_method(value: object) -> bool:
    """Exactly ``str`` and an explicit or an inferred method."""
    return type(value) is str and (value in EXPLICIT_METHODS or value in INFERRED_METHODS)


def is_inferred(method: str) -> bool:
    """True for a method that carries a score and a review status."""
    return method in INFERRED_METHODS


def has_control_character(value: str) -> bool:
    """True if any character is of Unicode category ``Cc``."""
    return any(unicodedata.category(char) == "Cc" for char in value)


def is_object_key(value: object) -> bool:
    """Exactly ``str``, accepted text, ``prefix:rest`` form, and a rest that is not blank."""
    if type(value) is not str or not text_ok(value, MAX_KEY_BYTES):
        return False
    prefix, colon, rest = value.partition(":")
    if not colon or _PREFIX.fullmatch(prefix) is None or not rest.strip():
        return False
    return not has_control_character(value)
