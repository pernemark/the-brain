"""What the console shows of a source's settings, and their digest (``docs/work/M13-5.md``
decisions 8 and 9). Pure, no I/O.

**Names.** The secret names a source references are those of
``connector_source.referenced_secrets``, the one walk that the engine, the binding and the overview
use too. Here they get the form the page sees (:func:`shown_name`):

- the source's own ``ui.<id>.<field>`` is ``console:<field>``;
- any other name that starts with ``ui.`` is the one fixed text :data:`NOT_USABLE`. It is no valid
  ``console:`` name, so it cannot be saved, and it shows no other source's id;
- every other name (a file the operator placed) stays.

**Values.** :func:`shown_settings` changes only what the catalog's writer (``catalog.sources``)
would refuse, or what is a name:

- under a ``*_ref`` key, a value that is no secret name is null: it might be a pasted secret. A
  token of only letters, digits, ``_``, ``.`` and ``-`` has the form of a name. Most are refused
  before they are written (``credential_name_policy``, a heuristic); one that it takes for a name,
  and one that is stored already, is shown as a name;
- under a key the writer refuses (``password``, ``apiKey``, ``Token_REF``), a value is null;
- in an object or a list at such a place every value is null, and only names under inner
  ``*_ref`` keys are shown. So the names in the shown settings are always exactly the shown forms
  of the referenced names, also in a row that something other than the writer wrote.

Everything else is shown exactly as stored.

**Back.** :func:`stored_settings` and :func:`stored_name` turn what the page sends into what is
stored (``docs/work/M13-6.md`` decision 9). ``console:<field>`` is the source's own name; a
malformed one and every name that starts with ``ui.``, the source's own too, is refused, so a
request can never name a stored credential directly. Everything else is unchanged and left to the
catalog. For every configuration that the catalog accepts and that holds no other source's name,
turning the shown settings back gives the stored ones. A null stands only for what the catalog
refuses, so it is refused too and never replaces a stored value.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.source_config_policy import REF_SUFFIX, check_config_key
from brain.core.catalog.sources import Source
from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_names_policy import (
    field_of,
    is_field,
    is_foreign,
    is_reserved,
    source_secret_name,
)
from brain.operations.onboard_calc import ROOT
from brain.operations.onboard_definition import MAX_DEPTH
from brain.operations.onboard_source import INVALID, Refused

CONSOLE_PREFIX: Final = "console:"
NOT_USABLE: Final = "console:(not usable)"
CONSOLE_TEXT: Final = (
    "`{where}` is no valid name of a credential entered here: it must be `console:` and then a "
    "field of lower-case letters, digits and `_`, at most 64, that starts with a letter"
)
STORED_TEXT: Final = (
    "`{where}` holds a name that starts with `ui.`: refer to a credential entered here as "
    "`console:` and its field"
)
_ANY_NAME: Final = "x"  # a value every writable key accepts, so that only the key is judged


def _is_refused(key: str) -> bool:
    """True for a key the catalog's writer refuses, by the writer's own rule."""
    try:
        check_config_key(key, _ANY_NAME)
    except InvalidInput:
        return True
    return False


def shown_name(name: str, source_id: UUID) -> str:
    """The form in which the page sees a referenced secret name."""
    if is_foreign(name, source_id):
        return NOT_USABLE
    field = field_of(name, source_id)
    return name if field is None else CONSOLE_PREFIX + field


def _shown(value: Any, source_id: UUID, hidden: bool) -> Any:
    if isinstance(value, dict):
        return {key: _under(key, inner, source_id, hidden) for key, inner in value.items()}
    if isinstance(value, list):
        return [_shown(inner, source_id, hidden) for inner in value]
    return None if hidden else value


def _under(key: str, value: Any, source_id: UUID, hidden: bool) -> Any:
    if not key.endswith(REF_SUFFIX):
        return _shown(value, source_id, hidden or _is_refused(key))
    if is_secret_name(value):
        return shown_name(value, source_id)
    return _shown(value, source_id, True)


def shown_settings(config: Mapping[str, Any], source_id: UUID) -> dict[str, Any]:
    """The stored configuration in the form the page sees; ``config`` is not changed."""
    return {key: _under(key, value, source_id, False) for key, value in config.items()}


def stored_name(name: str, source_id: UUID, where: str, field: str = ROOT) -> str:
    """The stored form of a name the page sends, or :class:`Refused` for ``field``, whose text
    holds the place only."""
    if is_reserved(name):
        raise Refused(INVALID, STORED_TEXT.format(where=where), field=field)
    if not name.startswith(CONSOLE_PREFIX):
        return name
    entered = name.removeprefix(CONSOLE_PREFIX)
    if not is_field(entered):
        raise Refused(INVALID, CONSOLE_TEXT.format(where=where), field=field)
    return source_secret_name(source_id, entered)


def _stored(value: Any, source_id: UUID, where: str) -> Any:
    if isinstance(value, dict):
        found = {}
        for key, inner in value.items():
            path = f"{where}.{key}"
            named = isinstance(inner, str) and key.endswith(REF_SUFFIX)
            found[key] = (stored_name if named else _stored)(inner, source_id, path)
        return found
    if isinstance(value, list):
        return [_stored(each, source_id, f"{where}[{place}]") for place, each in enumerate(value)]
    return value


def stored_settings(settings: Mapping[str, Any], source_id: UUID) -> dict[str, Any]:
    """The configuration to store for the settings the page sends; ``settings`` is not changed.
    Its shape has been checked (``onboard_definition.check_shape``), so the walk is bounded."""
    found: dict[str, Any] = _stored(dict(settings), source_id, ROOT)
    return found


def references(
    names: Iterable[str], source_id: UUID, stored: Mapping[str, str]
) -> list[dict[str, Any]]:
    """The distinct shown forms of the referenced ``names``, sorted. ``stored`` (the source's
    stored fields, each with the time that is shown) is asked for the source's own names only; for
    every other name both keys are null."""
    found: dict[str, tuple[bool | None, str | None]] = {}
    for name in names:
        field = field_of(name, source_id)
        known = (None, None) if field is None else (field in stored, stored.get(field))
        found[shown_name(name, source_id)] = known
    return [
        {"name": name, "stored": found[name][0], "stored_at": found[name][1]}
        for name in sorted(found)
    ]


def too_deep(value: Any) -> bool:
    """Whether settings are nested deeper than whatever writes them lets through
    (``onboard_definition.check_shape``)."""
    level = [value]
    for _ in range(MAX_DEPTH + 1):
        level = [
            inner
            for each in level
            if isinstance(each, dict | list)
            for inner in (each.values() if isinstance(each, dict) else each)
        ]
        if not level:
            return False
    return True


def readable(config: Any) -> Any:
    """``config``, or ``ValueError`` for settings that are nested too deeply. They come from a row
    that was written another way, and count as settings that cannot be read: a browser cannot draw
    them, and nobody confirms what no page has shown (``docs/work/M13-18.md`` decision 8)."""
    if too_deep(config):
        raise ValueError("the settings are nested too deeply")
    return config


def settings_digest(
    connector_type: str,
    config: Mapping[str, Any],
    schedule: str | None,
    reconcile_schedule: str | None,
) -> str:
    """SHA-256 (hex) of the canonical JSON of the type, the *stored* configuration and both
    schedules: what an edit is based on. Its keys are not those of
    ``secret_binding_policy.config_digest``, so the two never agree and neither can stand for the
    other."""
    canonical = json.dumps(
        {
            "type": connector_type,
            "settings": readable(config),
            "schedule": schedule,
            "reconcile_schedule": reconcile_schedule,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def source_state(
    source_id: UUID,
    updated_at: datetime,
    approved_at: datetime | None,
    stored: Mapping[str, int] | None,
) -> str:
    """``source_state`` (``docs/work/M13-40.md`` decision 1, ``docs/work/M13-41.md`` decision 1),
    SHA-256 (hex): the state in which a person was shown a source. The digest of the settings is the
    same again when somebody has changed them and changed them back; this is not, nor when the
    approval was given or taken away since, or a credential was stored. ``approved_at`` is that of
    ``secret_bindings.approved_at``. ``stored`` has the time of the file, in nanoseconds, of every
    field that is stored, whether the settings name it or not; None when nobody could look, which is
    another state than nothing stored. No secret: a hash, so that nobody reads a meaning into it."""
    files = None if stored is None else sorted(stored.items())
    parts = [str(source_id), *(_moment(each) for each in (updated_at, approved_at)), files]
    return hashlib.sha256(json.dumps(parts).encode("ascii")).hexdigest()


def _moment(value: datetime | None) -> str | None:
    """All digits that the database has, the same text in every time zone."""
    return None if value is None else value.astimezone(UTC).isoformat(timespec="microseconds")


def source_digest(row: Source) -> str:
    """:func:`settings_digest` of a stored source."""
    return settings_digest(row.connector_type, row.config, row.schedule, row.reconcile_schedule)
