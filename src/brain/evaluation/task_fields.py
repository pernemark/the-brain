"""Field checks for a task file (pure): exact types, bounds and patterns, fixed refusal text."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

from brain.core.connector_api import InvalidValue
from brain.core.connector_fields import canonical_url
from brain.core.exact_types import is_exactly

SOURCE_TYPES: Final = frozenset(
    {"web", "files", "github", "confluence", "confluencecloud", "jira", "jiracloud"}
)
ID_PATTERN: Final = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
CORPUS_PATTERN: Final = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
CALLER_PATTERN: Final = re.compile(r"[a-z][a-z0-9-]{0,31}")
FILTER_KEY_PATTERN: Final = re.compile(r"[a-z][a-z_]{0,31}")


class InvalidTask(ValueError):
    """A task file or task set the harness refuses; the text names a file and a key, no value."""


def refuse(where: str, why: str) -> InvalidTask:
    return InvalidTask(f"{where}: {why}")


def check_keys(
    table: object, where: str, required: set[str], optional: set[str]
) -> dict[str, object]:
    if not is_exactly(table, dict):
        raise refuse(where, "must be a table")
    assert isinstance(table, dict)
    keys = set(table)
    if not all(is_exactly(key, str) for key in keys):
        raise refuse(where, "keys must be strings")
    if required - keys:
        raise refuse(where, "a required key is missing")
    if keys - required - optional:
        raise refuse(where, "has a key the format does not define")
    return table


def _clean(value: str, multiline: bool) -> bool:
    for char in value:
        code = ord(char)
        if 0xD800 <= code <= 0xDFFF or code == 0:
            return False
        if (code < 32 or 127 <= code < 160) and not (multiline and char in "\n\t"):
            return False
    return True


def text(value: object, where: str, low: int, high: int, *, multiline: bool = False) -> str:
    if not is_exactly(value, str):
        raise refuse(where, "must be a string")
    assert isinstance(value, str)
    if not low <= len(value) <= high:
        raise refuse(where, f"must be {low} to {high} characters")
    if not _clean(value, multiline):
        raise refuse(where, "holds a character that is not allowed")
    return value


def not_blank(value: str, where: str) -> str:
    if not value.strip():
        raise refuse(where, "must not be blank")
    return value


def pattern(value: object, where: str, rule: re.Pattern[str]) -> str:
    checked = text(value, where, 1, 64)
    if rule.fullmatch(checked) is None:
        raise refuse(where, "is not in the form the format defines")
    return checked


def link(value: object, where: str) -> str:
    if not is_exactly(value, str):
        raise refuse(where, "must be a string")
    try:
        return canonical_url(value)
    except InvalidValue:
        pass
    raise refuse(where, "must be an absolute http(s) link in normal form")


def table_list(value: object, where: str, low: int, high: int) -> list[object]:
    if not is_exactly(value, list):
        raise refuse(where, "must be an array of tables")
    assert isinstance(value, list)
    if not low <= len(value) <= high:
        raise refuse(where, f"must hold {low} to {high} tables")
    return value


def filters(value: object, where: str) -> dict[str, str | tuple[str, ...]]:
    if not is_exactly(value, dict):
        raise refuse(where, "must be a table")
    assert isinstance(value, dict)
    if len(value) > 8:
        raise refuse(where, "holds more than 8 keys")
    found: dict[str, str | tuple[str, ...]] = {}
    for key, item in sorted(value.items(), key=lambda pair: str(pair[0])):
        here = f"{where}.{key}" if is_exactly(key, str) else where
        pattern(key, where, FILTER_KEY_PATTERN)
        if is_exactly(item, list):
            assert isinstance(item, list)
            if len(item) > 50:
                raise refuse(here, "holds more than 50 values")
            found[key] = tuple(text(entry, here, 1, 200) for entry in item)
        else:
            found[key] = text(item, here, 1, 200)
    return found


def bool_free_int(value: object, where: str, expected: int) -> None:
    if not is_exactly(value, int) or value != expected:
        raise refuse(where, f"must be the integer {expected}")


def unique(links: list[str], where: str) -> None:
    if len(set(links)) != len(links):
        raise refuse(where, "lists a link twice")


def as_mapping(value: object) -> Mapping[str, object]:
    assert isinstance(value, dict)
    return value
