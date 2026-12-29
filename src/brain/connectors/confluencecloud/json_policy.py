"""Strict JSON for Confluence Cloud responses (M06-15). Pure: no I/O.

The rules of ``brain.connectors.confluence.json_policy``, copied: a connector imports no other.

- strict UTF-8, no byte order mark;
- the ``json`` module, with duplicate object keys refused (``object_pairs_hook``) and ``NaN``,
  ``Infinity`` and ``-Infinity`` refused (``parse_constant``), and no float that is not finite;
- nesting depth at most 64, checked before ``json.loads`` runs, ignoring brackets in strings;
- an integer of more than 30 digits refused.

Any failure raises :class:`JsonRefused` with fixed text.
"""

from __future__ import annotations

import json
import math

MAX_DEPTH = 64
MAX_INT_DIGITS = 30


class JsonRefused(ValueError):
    """The bytes are not JSON under these rules (fixed text)."""


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found: dict[str, object] = {}
    for key, value in pairs:
        if key in found:
            raise JsonRefused("a JSON object holds a key twice")
        found[key] = value
    return found


def _constant(name: str) -> object:
    raise JsonRefused("a JSON constant is not allowed")


def _integer(text: str) -> int:
    if len(text.lstrip("-")) > MAX_INT_DIGITS:
        raise JsonRefused("a JSON integer is too long")
    return int(text)


def _float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise JsonRefused("a JSON number is not finite")
    return value


def depth(text: str) -> int:
    """The deepest nesting of arrays and objects in ``text``, brackets inside strings ignored."""
    deepest = level = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            level += 1
            deepest = max(deepest, level)
        elif char in "]}":
            level -= 1
    return deepest


def parse_json(data: bytes) -> object:
    """The decoded value of ``data``; raise :class:`JsonRefused` otherwise."""
    if type(data) is not bytes or data.startswith(b"\xef\xbb\xbf"):
        raise JsonRefused("the JSON bytes are not strict UTF-8")
    failed = False
    try:
        text = data.decode("utf-8", "strict")
    except UnicodeDecodeError:
        failed = True
    if failed:
        raise JsonRefused("the JSON bytes are not strict UTF-8")
    if depth(text) > MAX_DEPTH:
        raise JsonRefused("the JSON value is nested too deeply")
    try:
        return json.loads(
            text,
            object_pairs_hook=_pairs,
            parse_constant=_constant,
            parse_int=_integer,
            parse_float=_float,
        )
    except JsonRefused as error:
        refused = JsonRefused(*error.args)
    except (ValueError, RecursionError):
        refused = JsonRefused("the bytes are not JSON")
    raise refused
