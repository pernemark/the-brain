"""The names of the credentials the operator enters in the console (``docs/work/M13-2.md``). Pure.

An entered credential is the file ``ui.<source id as 32 lower-case hex digits>.<field>`` in
``BRAIN_SOURCE_SECRETS_DIR``. The source id is part of the name, so a name says which source may
read it. Every name that starts with ``ui.`` is *reserved*, well-formed or not: it is never read
from ``BRAIN_SECRETS_DIR``, and a malformed one belongs to no source, so nothing reads it.

No error here repeats a name or a field.
"""

from __future__ import annotations

import re
from uuid import UUID

RESERVED_PREFIX = "ui."

_FIELD = re.compile(r"[a-z][a-z0-9_]{0,63}")
_TEMPORARY_TOKEN = re.compile(r"[0-9a-f]{32}")


def is_field(value: object) -> bool:
    """True when ``value`` can name a field of an entered credential."""
    return type(value) is str and _FIELD.fullmatch(value) is not None


def _prefix(source_id: UUID) -> str:
    return f"{RESERVED_PREFIX}{source_id.hex}."


def source_secret_name(source_id: UUID, field: str) -> str:
    """The name of ``field`` of ``source_id``. ``ValueError`` (fixed text) for a wrong argument."""
    if type(source_id) is not UUID:
        raise ValueError("the source id must be a UUID")
    if not is_field(field):
        raise ValueError("the field of a source credential is not valid")
    return _prefix(source_id) + field


def is_reserved(name: object) -> bool:
    """True for every name under ``ui.``, well-formed or not."""
    return isinstance(name, str) and str.startswith(name, RESERVED_PREFIX)


def field_of(name: object, source_id: object) -> str | None:
    """The field ``name`` holds for ``source_id``; None when it is not a well-formed name of
    exactly that source."""
    if type(name) is not str or type(source_id) is not UUID:
        return None
    prefix = _prefix(source_id)
    field = name.removeprefix(prefix)
    return field if name.startswith(prefix) and is_field(field) else None


def belongs_to(name: object, source_id: object) -> bool:
    """True when ``name`` is a well-formed entered credential of exactly ``source_id``."""
    return field_of(name, source_id) is not None


def is_foreign(name: object, source_id: object) -> bool:
    """True for a reserved name that ``source_id`` may not use: another source's, or malformed."""
    return is_reserved(name) and not belongs_to(name, source_id)


def temporary_name(source_id: UUID, token: str) -> str:
    """The name a value is written under before it is renamed into place. It starts with ``.``, so
    it is no secret name, and holds the source's id, so a file a crash left is found again."""
    if type(source_id) is not UUID or _TEMPORARY_TOKEN.fullmatch(token) is None:
        raise ValueError("a temporary name needs a UUID and 32 hex digits")
    return f".{_prefix(source_id)}{token}.tmp"


def is_temporary_of(name: str, source_id: UUID) -> bool:
    """True when ``name`` is a :func:`temporary_name` of ``source_id``."""
    prefix = f".{_prefix(source_id)}"
    if not (name.startswith(prefix) and name.endswith(".tmp")):
        return False
    return _TEMPORARY_TOKEN.fullmatch(name[len(prefix) : -len(".tmp")]) is not None
