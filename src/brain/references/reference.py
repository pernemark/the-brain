"""The shared reference model of every parser in ``brain.references`` (M09-3, spec D10).

A :class:`Reference` is one thing a text points at: a kind, a target key, the anchor of the
element it was found in and an optional qualifier. :class:`Parsed` is the result of one parse:
references in document order, what was dropped and why (counted, never the text of a dropped
candidate), and whether the bound was reached. Validated on construction; errors carry fixed text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import get_args

from brain.core.exact_types import is_exactly
from brain.core.text_policy import MAX_KEY_BYTES, text_ok
from brain.extraction import Anchor
from brain.references.errors import InvalidReference

MAX_REFERENCES = 10_000
MAX_QUALIFIER_BYTES = 1024
REFERENCE_KINDS: frozenset[str] = frozenset(
    {
        "url",
        "relative_link",
        "wiki_link",
        "path",
        "issue_key",
        "github_issue",
        "maven_artifact",
        "maven_parent",
        "maven_dependency",
        "maven_managed",
        "maven_module",
        "openapi_operation",
        "openapi_component",
        "openapi_ref",
        "sql_table",
        "sql_column",
        "sql_foreign_key",
        "sql_table_use",
        "sql_column_use",
        "scip_definition",
        "scip_reference",
    }
)
TARGET_PREFIXES = MappingProxyType(
    {
        "url": "url:",
        "relative_link": "rel:",
        "wiki_link": "wiki:",
        "path": "path:",
        "issue_key": "issue:",
        "github_issue": "github:",
        "maven_artifact": "maven:",
        "maven_parent": "maven:",
        "maven_dependency": "maven:",
        "maven_managed": "maven:",
        "maven_module": "path:",
        "openapi_operation": "api:",
        "openapi_component": "openapi:",
        "openapi_ref": "openapi:",
        "sql_table": "sql:",
        "sql_column": "sql:",
        "sql_foreign_key": "sql:",
        "sql_table_use": "sql:",
        "sql_column_use": "sql:",
        "scip_definition": "scip:",
        "scip_reference": "scip:",
    }
)
DROP_REASONS: frozenset[str] = frozenset(
    {
        "credentials",
        "scheme",
        "host",
        "too_long",
        "fragment_only",
        "invalid",
        "coordinates",
        "unresolved",
        "path",
        "version",
        "remote",
        "template",
        "operation_id",
        "statement",
        "unsupported",
        "type",
        "local",
        "symbol",
        "range",
    }
)
_ANCHOR_CLASSES: tuple[type, ...] = get_args(Anchor)
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _clean(value: str, max_bytes: int) -> bool:
    return text_ok(value, max_bytes) and CONTROL_CHARS.search(value) is None


@dataclass(frozen=True, slots=True)
class Reference:
    """``kind`` in ``REFERENCE_KINDS``; ``target`` is ``TARGET_PREFIXES[kind]`` and a rest."""

    kind: str
    target: str
    anchor: Anchor
    qualifier: str | None = None

    def __post_init__(self) -> None:
        if type(self.kind) is not str or self.kind not in REFERENCE_KINDS:
            raise InvalidReference("reference kind is not valid")
        prefix = TARGET_PREFIXES[self.kind]
        if (
            not _clean(self.target, MAX_KEY_BYTES)
            or not self.target.startswith(prefix)
            or len(self.target) == len(prefix)
        ):
            raise InvalidReference("reference target is not valid")
        if not is_exactly(self.anchor, *_ANCHOR_CLASSES):
            raise InvalidReference("reference anchor is not valid")
        if self.qualifier is not None and (
            not _clean(self.qualifier, MAX_QUALIFIER_BYTES) or self.qualifier.strip() == ""
        ):
            raise InvalidReference("reference qualifier is not valid")


def check_dropped(dropped: tuple[tuple[str, int], ...]) -> None:
    """``dropped`` is ``(reason, count)`` pairs, reasons in ``DROP_REASONS``, sorted, distinct,
    counts at least 1; else :class:`InvalidReference`."""
    last = ""
    for pair in dropped:
        if type(pair) is not tuple or len(pair) != 2:
            raise InvalidReference("dropped counts are not valid")
        reason, count = pair
        if not (is_exactly(reason, str) and is_exactly(count, int)):
            raise InvalidReference("dropped counts are not valid")
        if reason not in DROP_REASONS or count < 1 or reason <= last:
            raise InvalidReference("dropped counts are not valid")
        last = reason


@dataclass(frozen=True, slots=True)
class Parsed:
    """References in document order, each distinct one once; ``dropped`` counts refused
    candidates per reason (sorted); ``truncated`` when ``MAX_REFERENCES`` was reached."""

    references: tuple[Reference, ...]
    dropped: tuple[tuple[str, int], ...] = ()
    truncated: bool = False

    def __post_init__(self) -> None:
        if type(self.references) is not tuple or len(self.references) > MAX_REFERENCES:
            raise InvalidReference("references are not valid")
        if not all(is_exactly(ref, Reference) for ref in self.references):
            raise InvalidReference("references are not valid")
        if type(self.dropped) is not tuple or type(self.truncated) is not bool:
            raise InvalidReference("parse result is not valid")
        check_dropped(self.dropped)
