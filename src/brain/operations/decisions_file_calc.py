"""The file of ``python -m brain.operations.decisions save`` (``docs/work/M12-84.md`` decision 1):
one JSON object, sorted, so that the same state gives the same bytes but for ``made``, which says
from which database it was made (``docs/work/M12-97.md`` decision 1). Pure.

:func:`parse` reads one that somebody else could have written: its size and its depth are bounded,
every key and type is looked at, and anything else is :class:`NotSaved`, with nothing of the file
in it. What it lets through is text all the same: whoever prints it escapes it.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Mapping
from typing import Any, Final, NoReturn
from uuid import UUID

from brain.operations import decisions_origin_calc as origin_calc
from brain.operations.decisions_calc import (
    OFF,
    ON,
    REMOVED,
    Approval,
    Decisions,
    SavedIdentity,
    SavedSource,
)

VERSION: Final = 1
MAX_BYTES: Final = 32 * 1024 * 1024
MAX_DEPTH: Final = 64
"""Of the settings of a source, which the catalog's writer holds to 32."""
_ABOVE: Final = 3  # the file, the list of the sources and the source
_DIGEST: Final = re.compile(r"[0-9a-f]{64}")


class NotSaved(Exception):
    """It is no file of ``save``."""

    def __init__(self) -> None:
        super().__init__("not a file of `decisions save`")


class TooLarge(Exception):
    """What was read makes a file that ``compare`` would refuse."""


def too_deep(value: Any, limit: int = MAX_DEPTH) -> bool:
    """Whether lists and tables are nested in each other more than ``limit`` times."""
    level = [value]
    for _ in range(limit + 1):
        level = [
            inner
            for each in level
            if isinstance(each, dict | list)
            for inner in (each.values() if isinstance(each, dict) else each)
        ]
        if not level:
            return False
    return True


# --- write ----------------------------------------------------------------------------------------


def _source(source: SavedSource) -> dict[str, Any]:
    approval = source.approval
    return {
        "id": str(source.id),
        "name": source.name,
        "connector_type": source.connector_type,
        "state": source.state,
        "unreadable": source.unreadable,
        "digest": source.digest,
        "settings": source.settings,
        "schedule": source.schedule,
        "reconcile_schedule": source.reconcile_schedule,
        "approval": None
        if approval is None
        else {"names": sorted(approval.names), "digest": approval.digest},
    }


def _identity(identity: SavedIdentity) -> dict[str, Any]:
    return {
        "name": identity.name,
        "state": ON if identity.enabled else OFF,
        "principals": sorted(identity.principals),
        "sources": sorted(str(each) for each in identity.sources),
    }


def text_of(decisions: Decisions) -> str:
    """The file, without the end of its last line. ASCII, and DEL is written out as well."""
    payload: dict[str, Any] = {
        "version": VERSION,
        "sources": [_source(each) for each in sorted(decisions.sources, key=lambda s: s.name)],
        "retired_collections": [
            {"source_id": source_id, "external_id": external_id}
            for source_id, external_id in sorted((str(key[0]), key[1]) for key in decisions.retired)
        ],
        "service_identities": [
            _identity(each) for each in sorted(decisions.identities, key=lambda i: i.name)
        ],
    }
    if decisions.made is not None:
        payload["made"] = origin_calc.table_of(decisions.made)
    text = json.dumps(payload, ensure_ascii=True, allow_nan=False, sort_keys=True, indent=1)
    text = text.replace("\x7f", "\\u007f")
    if len(text) + 1 > MAX_BYTES:
        raise TooLarge("what people decided makes a file that is too large")
    return text


# --- read -----------------------------------------------------------------------------------------


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError
    return found


def _no_number(text: str) -> NoReturn:
    del text  # NaN and the infinities
    raise ValueError


def _loaded(data: bytes) -> Any:
    """The JSON in ``data``, or None. No error of the decoder leaves here: it holds the text."""
    if len(data) > MAX_BYTES:
        return None
    try:
        found = json.loads(data.decode("utf-8"), object_pairs_hook=_once, parse_constant=_no_number)
        json.dumps(found, allow_nan=False)  # 1e999 is no NaN for the decoder
    except (ValueError, RecursionError):
        return None
    return None if too_deep(found, MAX_DEPTH + _ABOVE) else found


def _need(ok: bool) -> None:
    if not ok:
        raise NotSaved


def _table(value: Any, *keys: str) -> dict[str, Any]:
    _need(type(value) is dict and value.keys() == set(keys))
    return dict(value)


def _list(value: Any) -> list[Any]:
    _need(type(value) is list)
    return list(value)


def _text(value: Any) -> str:
    _need(type(value) is str and value != "")
    return str(value)


def _text_or_none(value: Any) -> str | None:
    return None if value is None else _text(value)


def _one_of(value: Any, *allowed: str) -> str:
    _need(type(value) is str and value in allowed)
    return str(value)


def _uuid(value: Any) -> UUID:
    found = None
    with contextlib.suppress(ValueError):
        found = UUID(_text(value))
    if found is None or str(found) != value:
        raise NotSaved
    return found


def _digest(value: Any) -> str:
    _need(type(value) is str and _DIGEST.fullmatch(value) is not None)
    return str(value)


def _distinct(values: list[Any]) -> list[Any]:
    _need(len(set(values)) == len(values))
    return values


def _parsed_approval(value: Any) -> Approval | None:
    if value is None:
        return None
    found = _table(value, "names", "digest")
    names = _distinct([_text(name) for name in _list(found["names"])])
    _need(bool(names))
    return Approval(tuple(names), _digest(found["digest"]))


def _parsed_source(value: Any) -> SavedSource:
    found = _table(
        value,
        *("id", "name", "connector_type", "state", "unreadable", "digest", "settings"),
        *("schedule", "reconcile_schedule", "approval"),
    )
    state = _one_of(found["state"], ON, OFF, REMOVED)
    unreadable, settings = found["unreadable"], found["settings"]
    _need(type(unreadable) is bool)
    # The settings are there with their digest, or neither is, and then the file says why.
    read = settings is not None
    _need(read == (found["digest"] is not None) == (not unreadable and state != REMOVED))
    _need(not read or type(settings) is dict)
    return SavedSource(
        id=_uuid(found["id"]),
        name=_text(found["name"]),
        connector_type=_text(found["connector_type"]),
        state=state,
        schedule=_text_or_none(found["schedule"]),
        reconcile_schedule=_text_or_none(found["reconcile_schedule"]),
        approval=_parsed_approval(found["approval"]),
        unreadable=unreadable,
        digest=_digest(found["digest"]) if read else None,
        settings=settings,
    )


def _parsed_identity(value: Any, known: Mapping[UUID, SavedSource]) -> SavedIdentity:
    found = _table(value, "name", "state", "principals", "sources")
    sources = _distinct([_uuid(each) for each in _list(found["sources"])])
    _need(known.keys() >= set(sources))
    return SavedIdentity(
        name=_text(found["name"]),
        enabled=_one_of(found["state"], ON, OFF) == ON,
        principals=frozenset(_distinct([_text(each) for each in _list(found["principals"])])),
        sources=frozenset(sources),
    )


def parse(data: bytes) -> Decisions:
    """What ``save`` wrote into ``data``, or :class:`NotSaved`."""
    keys = ("version", "sources", "retired_collections", "service_identities")
    loaded = _loaded(data)
    says = type(loaded) is dict and "made" in loaded  # not in a file of a release before M12-97
    found = _table(loaded, *keys, *(["made"] if says else []))
    _need(type(found["version"]) is int and found["version"] == VERSION)
    sources = [_parsed_source(each) for each in _list(found["sources"])]
    _distinct([source.name for source in sources])
    known = {source.id: source for source in sources}
    _need(len(known) == len(sources))
    retired = []
    for each in _list(found["retired_collections"]):
        held = _table(each, "source_id", "external_id")
        retired.append((_uuid(held["source_id"]), _text(held["external_id"])))
    _need(known.keys() >= {source_id for source_id, _ in _distinct(retired)})
    identities = [_parsed_identity(each, known) for each in _list(found["service_identities"])]
    _distinct([identity.name for identity in identities])
    made = origin_calc.parsed(found["made"]) if says else None
    _need(made is not None or not says)
    return Decisions(sources, frozenset(retired), identities, made)
