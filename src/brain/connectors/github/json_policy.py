"""Strict, bounded JSON for GitHub REST bodies (``docs/work/M05-2.md`` decision 7). Pure: no I/O.

- strict UTF-8 with no byte-order mark;
- nesting depth at most :data:`MAX_DEPTH`, checked by a bounded pre-scan (strings skipped, the
  scan stops at the first level past the bound) before ``json.loads`` runs, so no
  ``RecursionError``;
- duplicate object keys, ``NaN``, ``Infinity`` and ``-Infinity`` refused;
- integers of magnitude 2^63 or more refused before any conversion (so a literal past CPython's
  digit limit never reaches ``int``); floats must be finite;
- the result holds exactly ``dict`` (``str`` keys), ``list``, ``str``, ``int``, ``float``,
  ``bool`` and ``None``. Strings are kept as decoded: an escaped lone surrogate stays.

The size bound is the fetch layer's (``max_bytes``). Every refusal is ``ApiError("json")``,
raised outside any ``except`` block.
"""

from __future__ import annotations

import json
import re

from brain.connectors.github.rest_errors import ApiError

MAX_DEPTH = 64
MAX_INT_DIGITS = 19
INT_LIMIT = 2**63
_BOM = b"\xef\xbb\xbf"
_INFINITY = float("inf")
# A string (escapes included; an unterminated one runs to the end, so the scan stays linear) or
# one bracket. The scan never looks inside a string.
_TOKEN = re.compile(r'"(?:[^"\\]++|\\.?)*+(?:"|\Z)|[\[\]{}]', re.DOTALL)


class _Refused(ValueError):
    """Raised inside the ``json`` hooks; turned into ``ApiError("json")``."""


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found: dict[str, object] = {}
    for key, value in pairs:
        if key in found:
            raise _Refused
        found[key] = value
    return found


def _constant(_name: str) -> object:
    raise _Refused


def _integer(text: str) -> int:
    digits = text[1:] if text.startswith("-") else text
    if len(digits) > MAX_INT_DIGITS:
        raise _Refused
    value = int(text)
    if not -INT_LIMIT < value < INT_LIMIT:
        raise _Refused
    return value


def _float(text: str) -> float:
    value = float(text)
    if value != value or value in (_INFINITY, -_INFINITY):
        raise _Refused
    return value


def depth_within(text: str, bound: int = MAX_DEPTH) -> bool:
    """The nesting of arrays and objects in ``text`` stays within ``bound`` (strings skipped)."""
    level = 0
    for token in _TOKEN.finditer(text):
        char = token.group()
        if char in ("[", "{"):
            level += 1
            if level > bound:
                return False
        elif char in ("]", "}"):
            level -= 1
    return True


def decode(data: bytes) -> object:
    """The decoded value of ``data`` (module docstring); ``ApiError("json")`` otherwise."""
    refused = False
    text = ""
    if type(data) is not bytes or data.startswith(_BOM):
        refused = True
    else:
        try:
            text = data.decode("utf-8", "strict")
        except UnicodeDecodeError:
            refused = True
    if refused or not depth_within(text):
        raise ApiError("json") from None
    value: object = None
    try:
        value = json.loads(
            text,
            object_pairs_hook=_pairs,
            parse_constant=_constant,
            parse_int=_integer,
            parse_float=_float,
        )
    except (ValueError, RecursionError):
        refused = True
    if refused:
        raise ApiError("json") from None
    return value
