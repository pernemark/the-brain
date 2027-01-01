"""The console's answers from what was read (``docs/work/M13-5.md`` decisions 5 to 7, 11, 12).
Pure, no I/O. The JSON is that of ``docs/work/M13-9.md`` decisions 23 and 24.

The functions take the clock's reading and the directory's state as values, so the write API
(M13-6) builds its answers from its own transaction with the same code.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from brain.core.catalog.source_overview import ON, REMOVED, Run, SourceOverview, SourceState
from brain.core.cron_calc import InvalidCron, next_after
from brain.core.secret_binding_policy import OUTDATED
from brain.core.source_secret_names_policy import field_of, is_foreign
from brain.core.source_secrets import Held
from brain.operations.console_settings_policy import (
    references,
    settings_digest,
    shown_name,
    shown_settings,
    source_state,
)

RUNS_LIMIT: Final = 50
NOT_NEEDED: Final = "not_needed"
MISSING: Final = "missing"
UNAPPROVED: Final = "unapproved"
READY: Final = "ready"
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True, repr=False)
class Directory:
    """The credential directory as one answer sees it. ``held`` is None when it was not read:
    not configured, unusable or too slow."""

    configured: bool
    held: Mapping[UUID, Held] | None

    def __repr__(self) -> str:
        return "<Directory>"

    @property
    def readable(self) -> bool:
        """``credential_entry``: the directory was read for this answer."""
        return self.configured and self.held is not None

    def fields(self, source_id: UUID) -> frozenset[str]:
        """The source's stored fields; empty when nobody can tell."""
        found = self.held.get(source_id) if self.held is not None else None
        return frozenset() if found is None else found.fields

    def times(self, source_id: UUID) -> Mapping[str, int] | None:
        """The time of each stored field, as ``source_state`` takes it in; None when nobody can
        tell. Without a configured directory nothing is stored."""
        if not self.configured:
            return {}
        found = self.held.get(source_id) if self.held is not None else None
        return None if found is None else found.times

    def stored_at(self, source_id: UUID) -> dict[str, str]:
        """The source's stored fields, each with the time of its file as an answer shows it."""
        times = self.times(source_id) or {}
        return {field: shown_time(moment_of(time)) for field, time in times.items()}

    def with_stored(self, source_id: UUID, field: str, time: int) -> Directory:
        """The same after a store of the source, whose file has this ``time``."""
        times = {**(self.times(source_id) or {}), field: time}
        return Directory(self.configured, {**(self.held or {}), source_id: Held(times, True)})

    def left(self, source_id: UUID) -> bool:
        """``credentials_left`` of a removed source. Only a read that worked proves that nothing
        is left. Without a configured directory the platform has no such store: false, although
        files may still be where an earlier setting pointed."""
        if not self.configured:
            return False
        found = self.held.get(source_id) if self.held is not None else None
        return True if found is None else found.left


@dataclass(frozen=True, repr=False)
class SourceFacts:
    """One source as the catalog has it: its overview, stored configuration, what a person has to
    look at in it (``credential_uses.review``) and newest runs."""

    overview: SourceOverview
    config: Mapping[str, Any]
    review: Mapping[str, Any]
    runs: Sequence[Run] = field(default=())

    def __repr__(self) -> str:
        return f"<SourceFacts {self.overview.id}>"


def moment_of(time: int) -> datetime:
    """The time of a file, in nanoseconds; the first or the last that there is for one, put there by
    hand, that no answer can say."""
    try:
        return _EPOCH + timedelta(microseconds=time // 1000)
    except OverflowError:
        return (datetime.min if time < 0 else datetime.max).replace(tzinfo=UTC)


def shown_time(moment: datetime) -> str:
    """UTC with exactly six digits of fraction and ``Z``: the order as text is the order in time."""
    return moment.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="microseconds") + "Z"


def _time(moment: datetime | None) -> str | None:
    return None if moment is None else shown_time(moment)


def next_due(state: str, schedule: str | None, now: datetime) -> str | None:
    """The first due time after ``now`` of a source that is on; None when nothing will run."""
    if state != ON or schedule is None:
        return None
    try:
        return shown_time(next_after(schedule, now))
    except InvalidCron:
        return None


def credential_state(
    names: Iterable[str], source_id: UUID, stored: frozenset[str], binding_state: str | None
) -> str:
    """The first that applies: nothing referenced, ``missing``, ``outdated``, ``unapproved``,
    ``ready``. A platform secret's name can never be read, so it is ``unapproved`` whatever is
    bound, or ``outdated`` while the approval is for other settings. A ``binding_state`` this
    code does not know is ``unapproved``. Information only: what a connector may read is decided
    by ``effective_names`` in the engine.
    """
    listed = list(names)
    if not listed:
        return NOT_NEEDED
    for name in listed:
        entered = field_of(name, source_id)
        if is_foreign(name, source_id) or (entered is not None and entered not in stored):
            return MISSING
    if binding_state is None:
        return READY
    return OUTDATED if binding_state == OUTDATED else UNAPPROVED


def run_json(run: Run) -> dict[str, Any]:
    return {
        "kind": run.kind,
        "status": run.status,
        "started_at": shown_time(run.started_at),
        "finished_at": _time(run.finished_at),
        "error_class": run.error_class,
    }


def state_json(source: SourceOverview, directory: Directory) -> str:
    """``source_state`` of what the snapshot, and the listing of this answer, have of the source."""
    stored = directory.times(source.id)
    return source_state(source.id, source.updated_at, source.approved_at, stored)


def source_json(
    source: SourceOverview, now: datetime, directory: Directory, digest: str | None
) -> dict[str, Any]:
    """One source of the list; the detail starts with the same keys. ``digest`` is the
    ``settings_digest`` of its stored configuration, None when that cannot be read, and in the list
    for a removed source, whose settings are not read there. ``source_state`` is null with it: only
    settings that were shown can be approved."""
    stored = directory.fields(source.id)
    credentials = credential_state(source.secret_names, source.id, stored, source.binding_state)
    if digest is None:  # which secrets it names is not known: never `not_needed`
        credentials = OUTDATED
    sync, reconcile = source.last_sync, source.last_reconcile
    return {
        "id": str(source.id),
        "name": source.name,
        "connector_type": source.connector_type,
        "state": source.state,
        "removed_at": _time(source.removed_at),
        "schedule": source.schedule,
        "reconcile_schedule": source.reconcile_schedule,
        "next_sync_at": next_due(source.state, source.schedule, now),
        "next_reconcile_at": next_due(source.state, source.reconcile_schedule, now),
        "credential_state": credentials,
        "last_sync": None if sync is None else run_json(sync),
        "last_reconcile": None if reconcile is None else run_json(reconcile),
        "last_sync_success_at": _time(source.last_sync_success_at),
        "last_reconcile_success_at": _time(source.last_reconcile_success_at),
        "settings_digest": digest,
        "source_state": None if digest is None else state_json(source, directory),
        "unconfirmed": source.unconfirmed,
    }


def _listed_digest(source: SourceOverview) -> str | None:
    if source.derived is None:
        if source.unreadable or source.state == REMOVED:
            return None
        raise LookupError("a source that can be read has no digest")
    return str(source.derived)


def list_answer(
    sources: Iterable[SourceOverview],
    connector_types: Iterable[str],
    now: datetime,
    directory: Directory,
) -> dict[str, Any]:
    """``GET api/sources``. By name in code-point order, whatever the database's collation.
    ``derived`` of a source is its ``settings_digest``; one that is missing without a reason is an
    error."""
    ordered = sorted(sources, key=lambda source: source.name)
    return {
        "now": shown_time(now),
        "credential_entry": directory.readable,
        "connector_types": sorted(connector_types),
        "sources": [
            source_json(source, now, directory, _listed_digest(source)) for source in ordered
        ],
    }


def detail_answer(facts: SourceFacts, now: datetime, directory: Directory) -> dict[str, Any]:
    """``DetailAnswer``: ``GET api/sources/{id}`` and most writes. ``not_needed`` and
    ``references`` both come from the overview's names, so they cannot disagree.
    ``approved_names`` are those of the stored approval, also of one for other settings."""
    source = facts.overview
    digest = settings_digest(
        source.connector_type, facts.config, source.schedule, source.reconcile_schedule
    )
    detail = {
        **source_json(source, now, directory, digest),
        "settings": shown_settings(facts.config, source.id),
        "references": references(source.secret_names, source.id, directory.stored_at(source.id)),
        "approved_names": sorted({shown_name(name, source.id) for name in source.approved_names}),
        "review": facts.review,
        "credentials_left": source.state == REMOVED and directory.left(source.id),
        "runs": [run_json(run) for run in facts.runs],
        "runs_limit": RUNS_LIMIT,
    }
    return {
        "now": shown_time(now),
        "credential_entry": directory.readable,
        "source": detail,
    }


def stopped_answer(now: datetime, source: SourceState) -> dict[str, Any]:
    """What a client is told when it has switched a source off (``docs/work/M13-17.md``, amendment
    8): nothing that comes from the settings."""
    found = {"id": str(source.id), "name": source.name, "state": source.state}
    return {"now": shown_time(now), "source": found}
