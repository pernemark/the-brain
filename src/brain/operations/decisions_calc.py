"""What people decided about the sources and identities, as two databases have it, and how the two
differ (``docs/work/M12-84.md`` decision 2). Pure. The form of the file is ``decisions_file_calc``.

A difference tells what it is about, its name, ``was`` (the file) and ``is`` (the database). It
never holds a value of the settings: only the name of the key, and that the value is another one.

**What gives more access now than before comes first:** a source that is on, or not removed any
more; an approval that holds now, or will once the settings are as they were; a collection that is
not retired; an identity that is on or has more.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from brain.operations.decisions_origin_calc import Made

ON: Final = "on"
OFF: Final = "off"
REMOVED: Final = "removed"
ABSENT: Final = "absent"

# What a line is about, in the order of the lines.
SOURCE: Final = "source"
APPROVAL: Final = "approval"
COLLECTION: Final = "collection"
IDENTITY: Final = "identity"
PRINCIPAL: Final = "identity principal"
SCOPE: Final = "identity source"
SETTINGS: Final = "settings"
_KINDS: Final = (SOURCE, APPROVAL, COLLECTION, IDENTITY, PRINCIPAL, SCOPE, SETTINGS)

RETIRED: Final = "retired"
NOT_RETIRED: Final = "not retired"
NO_ROW: Final = "not there yet"
READABLE: Final = "readable"
UNREADABLE: Final = "unreadable"
SET: Final = "set"
NOT_SET: Final = "not set"
OTHER_VALUE: Final = "set to another value"
NOT_SHOWN: Final = "another value that is not shown"
_NOTHING: Final[Any] = object()

CollectionKey = tuple[UUID, str]
"""A collection: its source and its external id."""


@dataclass(frozen=True, repr=False)
class Approval:
    """The names of the secrets that a source may read, and the digest they were approved for."""

    names: tuple[str, ...]
    digest: str


@dataclass(frozen=True, repr=False)
class SavedSource:
    """``settings`` and ``digest`` are None when they were not read (``unreadable``, or removed).
    ``digest`` is the one that an approval pins (``secret_binding_policy.config_digest``)."""

    id: UUID
    name: str
    connector_type: str
    state: str
    schedule: str | None = None
    reconcile_schedule: str | None = None
    approval: Approval | None = None
    unreadable: bool = False
    digest: str | None = None
    settings: Mapping[str, Any] | None = None


@dataclass(frozen=True, repr=False)
class SavedIdentity:
    name: str
    enabled: bool
    principals: frozenset[str] = frozenset()
    sources: frozenset[UUID] = frozenset()


@dataclass(frozen=True, repr=False)
class Decisions:
    """``made``: which database they were read from. A file of an older release does not say it."""

    sources: Sequence[SavedSource] = ()
    retired: frozenset[CollectionKey] = frozenset()
    identities: Sequence[SavedIdentity] = ()
    made: Made | None = None


@dataclass(frozen=True, repr=False)
class Difference:
    """``more``: it gives more access now than before."""

    about: str
    name: str
    was: str | None
    now: str | None
    key: str | None = None
    more: bool = False

    def row(self) -> dict[str, str | None]:
        return {
            "access": "more" if self.more else None,
            "about": self.about,
            "name": self.name,
            "key": self.key,
            "was": self.was,
            "is": self.now,
        }

    def order(self) -> tuple[Any, ...]:
        place = (not self.more, _KINDS.index(self.about), self.name, self.key or "")
        return (*place, self.was or "", self.now or "")


def _canonical(value: Any) -> str:
    """Two values are the same when this is: for Python ``1``, ``1.0`` and ``True`` are equal."""
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False)


def _changed_keys(
    was: Mapping[str, Any], now: Mapping[str, Any], above: str = ""
) -> Iterator[tuple[str, str, str]]:
    """Each key that differs with its path, before and after; of a table the keys in it."""
    for key in was.keys() | now.keys():
        old, new = was.get(key, _NOTHING), now.get(key, _NOTHING)
        path = f"{above}{key}"
        if isinstance(old, Mapping) and isinstance(new, Mapping):
            yield from _changed_keys(old, new, f"{path}.")
        elif old is _NOTHING:
            yield path, NOT_SET, SET
        elif new is _NOTHING:
            yield path, SET, NOT_SET
        elif _canonical(old) != _canonical(new):
            yield path, SET, OTHER_VALUE


def _settings(was: SavedSource, now: SavedSource) -> Iterator[Difference]:
    if was.unreadable or now.unreadable:  # on both sides too: nobody has compared them
        before, after = (UNREADABLE if side.unreadable else READABLE for side in (was, now))
        yield Difference(SETTINGS, now.name, before, after)
    elif was.settings is not None and now.settings is not None:
        changed = list(_changed_keys(was.settings, now.settings))
        for path, before, after in changed:
            yield Difference(SETTINGS, now.name, before, after, path)
        if not changed and was.digest != now.digest and was.connector_type == now.connector_type:
            yield Difference(SETTINGS, now.name, SET, NOT_SHOWN)


def _holds(source: SavedSource) -> bool:
    """Whether the approval is for the settings that the source has."""
    return source.approval is not None and source.approval.digest == source.digest


def _approval_text(source: SavedSource) -> str | None:
    if source.approval is None:
        return None
    other = source.digest is not None and not _holds(source)
    names = ", ".join(sorted(source.approval.names))
    return f"{names} (digest {source.approval.digest}{', not for these settings' * other})"


def _approval(was: SavedSource, now: SavedSource) -> Iterator[Difference]:
    before, after = _approval_text(was), _approval_text(now)
    if before == after:
        return
    more = False
    # It opens the settings as they are, or as they were, which a person puts back.
    if now.approval is not None and now.approval.digest in (now.digest, was.digest):
        held: Sequence[str] = ()
        if was.approval is not None and was.approval.digest == was.digest == now.approval.digest:
            held = was.approval.names
        more = not set(now.approval.names) <= set(held)
    yield Difference(APPROVAL, now.name, before, after, more=more)


def _columns(was: SavedSource, now: SavedSource) -> Iterator[Difference]:
    for key in ("name", "connector_type", "schedule", "reconcile_schedule"):
        old, new = getattr(was, key), getattr(now, key)
        if old != new:
            yield Difference(SETTINGS, now.name, old, new, key)


def _sources(was: Decisions, now: Decisions) -> Iterator[Difference]:
    before = {source.id: source for source in was.sources}
    after = {source.id: source for source in now.sources}
    for each in before.keys() | after.keys():
        old, new = before.get(each), after.get(each)
        old_state, new_state = (ABSENT if side is None else side.state for side in (old, new))
        shown = new or old
        assert shown is not None
        if old_state != new_state:
            back = old_state == REMOVED and new_state != ABSENT
            yield Difference(SOURCE, shown.name, old_state, new_state, more=back or new_state == ON)
        if old is None or new is None:
            continue
        if REMOVED not in (old_state, new_state):  # a removed one is removed again, no more
            yield from _approval(old, new)
            yield from _columns(old, new)
            yield from _settings(old, new)


def _collections(
    was: Decisions, now: Decisions, there: Collection[CollectionKey]
) -> Iterator[Difference]:
    removed = {source.id for source in was.sources if source.state == REMOVED}
    live = {source.id: source.name for source in now.sources if source.state != REMOVED}
    for source_id, external_id in was.retired ^ now.retired:
        if source_id not in live or source_id in removed:
            continue  # nobody sees anything of it, and it is not switched on again
        key = (source_id, external_id)
        retired = key in now.retired
        old, new = NOT_RETIRED, RETIRED
        if not retired:
            old, new = RETIRED, NOT_RETIRED if key in there else NO_ROW
        yield Difference(COLLECTION, live[source_id], old, new, external_id, more=not retired)


def _identity_state(identity: SavedIdentity | None) -> str:
    if identity is None:
        return ABSENT
    return ON if identity.enabled else OFF


def _identities(was: Decisions, now: Decisions) -> Iterator[Difference]:
    before = {identity.name: identity for identity in was.identities}
    after = {identity.name: identity for identity in now.identities}
    names = {source.id: source.name for source in (*was.sources, *now.sources)}
    for name in before.keys() | after.keys():
        old, new = before.get(name), after.get(name)
        old_state, new_state = _identity_state(old), _identity_state(new)
        if old_state != new_state:
            yield Difference(IDENTITY, name, old_state, new_state, more=new_state == ON)
        if old is None or new is None:
            continue
        for principal in new.principals - old.principals:
            yield Difference(PRINCIPAL, name, None, principal, more=True)
        for principal in old.principals - new.principals:
            yield Difference(PRINCIPAL, name, principal, None)
        for each in new.sources - old.sources:
            yield Difference(SCOPE, name, None, names.get(each, str(each)), more=True)
        for each in old.sources - new.sources:
            yield Difference(SCOPE, name, names.get(each, str(each)), None)


def compare(was: Decisions, now: Decisions, there: Collection[CollectionKey]) -> list[Difference]:
    """Every difference, what gives more access now first. ``there``: every collection of the
    database, retired or not."""
    found = [*_sources(was, now), *_collections(was, now, there), *_identities(was, now)]
    return sorted(found, key=Difference.order)
