"""The body of a console request, and the JSON of a refusal (``docs/work/M13-6.md`` decisions 4
and 5). Pure, no I/O. The contract is ``docs/work/M13-9.md`` decisions 23 and 24.

:func:`parse` gives the values of exactly the keys of the contract, each of the right JSON type, or
raises ``Refused``. Two may be left out, by a page that is older than its server: :data:`SHOWN` is
then false, and :data:`SHOWN_STATE` is not there, which a person's request does not get past. What
a value means (a name, a schedule, a setting) is judged later, by the catalog and onboarding. A
credential is a ``Secret`` from here on.

:func:`refusal` is the one place where a refusal gets its status, field and text. No text repeats
a value, an unknown key or a stored name. The texts of ``invalid``, ``name_taken`` and
``not_ready`` come with the refusal, and hold a key path or the name of a placed file at most.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import suppress
from types import MappingProxyType
from typing import Any, Final, NoReturn

from brain.core.secret_refs import Secret
from brain.operations.onboard_calc import ROOT
from brain.operations.onboard_source import (
    INVALID,
    NAME_TAKEN,
    NOT_FOUND,
    NOT_READY,
    OTHER_TYPE,
    REMOVED,
    Refused,
)

# The actions, as the log records name them.
ADD: Final = "add"
CHECK: Final = "check"
EDIT: Final = "edit"
CREDENTIAL: Final = "credential"
APPROVE: Final = "approve"
TEST: Final = "test"
ENABLE: Final = "enable"
DISABLE: Final = "disable"
SYNC: Final = "sync"
UNAPPROVE: Final = "unapprove"  # only the operator MCP server asks for it, as for `needs_person`
REMOVE: Final = "remove"
UNKNOWN: Final = "unknown"  # the path names no action

# Refusals that only the console gives; the others are those of ``onboard_source``.
CHANGED: Final = "changed"
NOT_ON: Final = "not_on"
ENTRY_OFF: Final = "credential_entry_off"
TOO_LARGE: Final = "too_large"
# Only the door ``mcp`` gives these two (``docs/work/M13-17.md`` decisions 3 and 6).
NEEDS_PERSON: Final = "needs_person"
TOO_MANY_DRAFTS: Final = "too_many_drafts"

MAX_BYTES: Final = 256 * 1024
MAX_WALKED_BYTES: Final = 128 * 1024
"""Of settings that come from a client, before anything goes through them in Python. PostgreSQL's
text of the same settings, which has the bound of a draft, is never shorter than half of these."""
MAX_CREDENTIAL_BYTES: Final = 512 * 1024  # 64 KiB of text, each byte escaped as six at most

NO_ENTRY: Final = "This deployment has no directory for credentials entered here."

_STATUS: Final[Mapping[str, int]] = MappingProxyType(
    {
        NOT_FOUND: 404,
        NAME_TAKEN: 409,
        CHANGED: 409,
        REMOVED: 409,
        NOT_READY: 409,
        NOT_ON: 409,
        ENTRY_OFF: 409,
        NEEDS_PERSON: 409,
        TOO_MANY_DRAFTS: 409,
        TOO_LARGE: 413,
        INVALID: 422,
    }
)
_TEXTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        NOT_FOUND: "There is no such source.",
        CHANGED: "The settings were changed since they were read.",
        REMOVED: "This source is removed.",
        NOT_ON: "This source is switched off.",
        TOO_LARGE: "The request is too large.",
        NEEDS_PERSON: "A person has confirmed these settings. Only a person changes them, in the "
        "console.",
        TOO_MANY_DRAFTS: "20 sources wait for a person. Confirm or remove them in the console.",
    }
)
_SETTINGS: Final = "settings"
REFERENCES: Final = "references"
_DIGEST: Final = "expected_digest"
# The page showed this person, for exactly this digest, that nobody has confirmed the settings
# (``docs/work/M13-31.md`` decision 3).
SHOWN: Final = "unconfirmed_shown"
# ``source_state`` as the page showed it to this person, for the requests that approve, and for each
# one whose answer renews what the page holds (``docs/work/M13-40.md`` decision 3).
SHOWN_STATE: Final = "shown_state"
STATED: Final = frozenset({EDIT, CREDENTIAL, APPROVE, ENABLE})
VALUE: Final = "value"
_FIELDS: Final = frozenset(
    {"name", "connector_type", "schedule", "reconcile_schedule", _SETTINGS, VALUE, REFERENCES}
)
_NEW: Final = frozenset({"name", "connector_type", "schedule", "reconcile_schedule", _SETTINGS})
_KEYS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        ADD: _NEW,
        CHECK: _NEW,
        EDIT: frozenset({_DIGEST, "schedule", "reconcile_schedule", _SETTINGS}),
        CREDENTIAL: frozenset({_DIGEST, VALUE}),
        APPROVE: frozenset({_DIGEST, REFERENCES}),
        TEST: frozenset({_DIGEST}),
        ENABLE: frozenset({_DIGEST}),
    }
)
_TEXT_KEYS: Final = ("name", "connector_type", VALUE)
_CRON_KEYS: Final = ("schedule", "reconcile_schedule")


def _refuse(text: str, field: str | None = None) -> NoReturn:
    raise Refused(INVALID, text, field=field)


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError  # a key twice: two readers could take different values
    return found


def _constant(_: str) -> NoReturn:
    raise ValueError  # NaN and the infinities are not JSON


def _loaded(raw: bytes) -> object:
    """The JSON value, or None when it is none; null is no request either. The errors would carry
    the body, so they end here."""
    with suppress(ValueError, RecursionError):
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
    return None


def parse(action: str, raw: bytes) -> dict[str, Any]:
    """The checked values of the body of ``action``, or :class:`Refused` (``invalid``)."""
    found = _loaded(raw)
    if type(found) is not dict:
        _refuse("The request is not a JSON object in UTF-8 with each key once.")
    wanted = _KEYS.get(action, frozenset())
    if _DIGEST in wanted:  # each request that confirms the settings
        found.setdefault(SHOWN, False)
        wanted |= {SHOWN}
    if action in STATED and SHOWN_STATE in found:
        wanted |= {SHOWN_STATE}
    if found.keys() != wanted:
        _refuse("The request does not have exactly the keys of this action.")
    if SHOWN in found and type(found[SHOWN]) is not bool:
        _refuse(f"`{SHOWN}` must be true or false")
    for key in (_DIGEST, SHOWN_STATE):
        if key in found and type(found[key]) is not str:
            _refuse(f"`{key}` must be text")
    for key in _TEXT_KEYS:
        if key in found and type(found[key]) is not str:
            _refuse(f"`{key}` must be text", key)
    for key in _CRON_KEYS:
        if found.get(key) is not None and type(found[key]) is not str:
            _refuse(f"`{key}` must be text or null", key)
    if _SETTINGS in found and type(found[_SETTINGS]) is not dict:
        _refuse(f"`{_SETTINGS}` must be an object", _SETTINGS)
    names = found.get(REFERENCES, [])
    if type(names) is not list or not all(type(each) is str for each in names):
        _refuse(f"`{REFERENCES}` must be a list of names", REFERENCES)
    if VALUE in found:
        found[VALUE] = Secret(found[VALUE])
    return found


def too_large_to_walk(body: Mapping[str, Any]) -> bool:
    """Whether the settings of a parsed body are larger than :data:`MAX_WALKED_BYTES`, as compact
    JSON in UTF-8, by the encoder in C."""
    if _SETTINGS not in body:
        return False
    try:
        text = json.dumps(body[_SETTINGS], ensure_ascii=False, separators=(",", ":"))
    except RecursionError:
        return False  # nested too deeply: the check of the shape says so at once
    return len(text.encode("utf-8", "surrogatepass")) > MAX_WALKED_BYTES


def _field(refused: Refused) -> str | None:
    field = _SETTINGS if refused.field == ROOT else refused.field
    return field if field in _FIELDS else None


def refusal(action: str, refused: Refused) -> tuple[int, dict[str, Any]]:
    """The status and the answer. A code that the contract does not have is an error."""
    code, field = refused.code, _field(refused)
    if action in (ADD, CHECK) and code in (OTHER_TYPE, REMOVED):
        code, field = NAME_TAKEN, "name"  # a source added meanwhile, not by onboarding
    error = {"code": code, "field": field, "message": _TEXTS.get(code, str(refused))}
    return _STATUS[code], {"error": error}
