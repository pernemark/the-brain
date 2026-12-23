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
  token of only letters, digits and ``_`` has the form of a name, so it is shown as one; the
  writer accepts it too;
- under a key the writer refuses (``password``, ``apiKey``, ``Token_REF``), a value is null;
- in an object or a list at such a place every value is null, and only names under inner
  ``*_ref`` keys are shown. So the names in the shown settings are always exactly the shown forms
  of the referenced names, also in a row that something other than the writer wrote.

Everything else is shown exactly as stored.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any, Final
from uuid import UUID

from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.sources import REF_SUFFIX
from brain.core.catalog.sources import _check_key as check_writable_key
from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_names_policy import field_of, is_foreign

CONSOLE_PREFIX: Final = "console:"
NOT_USABLE: Final = "console:(not usable)"
_ANY_NAME: Final = "x"  # a value every writable key accepts, so that only the key is judged


def _is_refused(key: str) -> bool:
    """True for a key the catalog's writer refuses, by the writer's own rule."""
    try:
        check_writable_key(key, _ANY_NAME)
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


def references(
    names: Iterable[str], source_id: UUID, stored: frozenset[str]
) -> list[dict[str, Any]]:
    """The distinct shown forms of the referenced ``names``, sorted. ``stored`` (the source's
    stored fields) is asked for the source's own names only; for every other name it is null."""
    found: dict[str, bool | None] = {}
    for name in names:
        field = field_of(name, source_id)
        found[shown_name(name, source_id)] = None if field is None else field in stored
    return [{"name": name, "stored": found[name]} for name in sorted(found)]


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
            "settings": config,
            "schedule": schedule,
            "reconcile_schedule": reconcile_schedule,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()
