"""A source definition: what the operator writes about a source (``docs/work/M12-8.md`` decision 3).

:func:`read` reads the TOML file once and checks its shape; :func:`check_shape` checks the values,
also of a :class:`Definition` built from something other than a file (M13-6). ``enabled`` is no
key: onboarding never enables a source in the same step. Every refusal is fixed text with a key
path at most, never a value.
"""

from __future__ import annotations

import contextlib
import math
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from brain.core import text_policy
from brain.operations.onboard_calc import ROOT
from brain.operations.onboard_source import INVALID, Refused

MAX_FILE_BYTES: Final = 64 * 1024
MAX_DEPTH: Final = 32
MAX_KEY_PATH: Final = 512  # characters, from `config` on: every walk after this one keeps paths
_INTEGERS: Final = (-(2**63), 2**63 - 1)  # TOML's own range
_REQUIRED: Final = ("name", "connector_type", ROOT)
_KEYS: Final = frozenset({*_REQUIRED, "schedule", "reconcile_schedule"})


@dataclass(frozen=True, repr=False)
class Definition:
    name: str
    connector_type: str
    config: dict[str, Any]
    schedule: str | None = None
    reconcile_schedule: str | None = None

    def __repr__(self) -> str:
        return "<Definition>"  # name and config stay out of logs


def _refused(text: str, field: str | None = None) -> Refused:
    return Refused(INVALID, text, field=field)


def _read_bytes(path: Path) -> bytes | None:
    try:
        with path.open("rb") as file:
            return file.read(MAX_FILE_BYTES + 1)
    except (OSError, ValueError):  # ValueError: a NUL in the path
        return None


def read(path: Path) -> Definition:
    """The definition in ``path``, or :class:`Refused`."""
    data = _read_bytes(path)
    if data is None:
        raise _refused("the definition file cannot be read")
    return parse(data)


def parse(data: bytes) -> Definition:
    """The definition in the bytes of a file, or :class:`Refused`."""
    if len(data) > MAX_FILE_BYTES:
        raise _refused("the definition file is larger than 64 KiB")
    table: dict[str, Any] | None = None
    # Not UTF-8, not TOML, or nested without end.
    with contextlib.suppress(ValueError, RecursionError):
        table = tomllib.loads(data.decode("utf-8"))
    if table is None:
        raise _refused("the definition file is not UTF-8 TOML")
    if "enabled" in table:
        raise _refused("`enabled` is not a key of a definition: use the enable command")
    if not table.keys() <= _KEYS:
        raise _refused("the definition holds an unknown top-level key")
    for key in _REQUIRED:
        if key not in table:
            raise _refused(f"the definition has no `{key}`", key)
    definition = Definition(**table)
    check_shape(definition)
    return definition


def check_shape(definition: Definition) -> None:
    """:class:`Refused` unless every value has the type and range of decision 3."""
    if not text_policy.text_ok(definition.name, text_policy.MAX_KEY_BYTES):
        raise _refused("`name` must be text of at most 2048 bytes without NUL", "name")
    if type(definition.connector_type) is not str:
        raise _refused("`connector_type` must be text", "connector_type")
    for field in ("schedule", "reconcile_schedule"):
        value = getattr(definition, field)
        if value is not None and type(value) is not str:
            raise _refused(f"`{field}` must be text", field)
    if type(definition.config) is not dict:
        raise _refused("`config` must be a table", ROOT)
    _check_value(definition.config, ROOT, 0)


def _bounded(length: int) -> None:
    """:class:`Refused` for a key path of over 512 characters. The caller adds the lengths up before
    it makes the path, and the text holds none."""
    if length > MAX_KEY_PATH:
        raise _refused(
            f"a key path of `config` is longer than {MAX_KEY_PATH} characters: use shorter keys or "
            "less nesting",
            ROOT,
        )


def _check_value(value: object, where: str, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise _refused("`config` is nested too deeply", ROOT)
    if isinstance(value, Mapping):
        for key, inner in value.items():
            if not text_policy.text_ok(key, MAX_FILE_BYTES):
                raise _refused(f"a key under `{where}` is not valid text", ROOT)
            _bounded(len(where) + 1 + len(key))
            _check_value(inner, f"{where}.{key}", depth + 1)
    elif isinstance(value, list):
        for place, inner in enumerate(value):
            _bounded(len(where) + 2 + len(str(place)))
            _check_value(inner, f"{where}[{place}]", depth + 1)
    elif not _is_json(value):
        raise _refused(
            f"`{where}` must be text without NUL, true or false, a 64-bit integer or a finite "
            "number; dates and times are not allowed",
            ROOT,
        )


def _is_json(value: object) -> bool:
    if value is None or type(value) is bool:
        return True  # None: from JSON only, TOML has none
    if type(value) is int:
        return _INTEGERS[0] <= value <= _INTEGERS[1]
    if type(value) is float:
        return math.isfinite(value)
    return text_policy.text_ok(value, MAX_FILE_BYTES)
