"""The nine subcommands of ``python -m brain.worker.onboard`` (``docs/work/M12-8.md`` decisions 1
and 12): each takes the :class:`Context` of the process and gives the fields to print.

The logic is in ``brain.operations.onboard`` and ``brain.operations.dry_run``; here is what the
operator sees of it. Secret *names* are in every result but those of ``unbind``, ``enable``,
``disable`` and ``dry-run``; the digest is in the results that show a stored source. A result
exists only after the commit.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from brain.config import Settings
from brain.core.catalog import sources
from brain.core.content_ledger import ConnectionProvider
from brain.core.secret_ahead import SecretThreads
from brain.core.secret_binding_policy import NONE, OUTDATED
from brain.core.source_secret_names_policy import field_of, source_secret_name
from brain.operations import dry_run as dry
from brain.operations import onboard, onboard_confirm, onboard_definition, onboard_stop
from brain.operations.console_reads import CredentialDirectory
from brain.operations.onboard_calc import CURRENT, Reference
from brain.operations.onboard_source import NOT_FOUND, Conn, Refused

Fields = dict[str, Any]

UNBOUND_NOTE: Final = (
    "the binding does not cover this configuration: from the next job on the connector cannot "
    "read the secrets it lacks; review and bind them"
)
UNAPPROVED_NOTE: Final = (
    "The settings name a credential that is entered in the console, and it is not approved for "
    "them. If one is stored and you do not know for which address it was entered, enter it again."
)

STORED_NOTE: Final = (
    "The directory of the credentials that are entered in the console cannot be read here, so it "
    "is not known which are stored."
)


@dataclass(frozen=True, repr=False)
class Context:
    """What a command needs from its process. ``connect`` gives a connection in autocommit mode;
    ``types`` are the registered connector types."""

    settings: Settings
    connect: ConnectionProvider
    types: Collection[str]
    secret_threads: SecretThreads = field(default_factory=SecretThreads)

    def __repr__(self) -> str:
        return "<Context>"


@dataclass(frozen=True, repr=False)
class Result:
    """The fields to print. ``passed`` is false for a dry run with a failure. ``requests_ended`` is
    false when the requests that would undo what the fields say, and is committed, go on."""

    fields: Fields
    passed: bool = field(default=True)
    requests_ended: bool = field(default=True)

    def __repr__(self) -> str:
        return "<Result>"


def _references(found: Sequence[Reference]) -> list[Fields]:
    return [{"name": each.name, "class": each.kind, "paths": list(each.paths)} for each in found]


def _shown(shown: onboard.Shown) -> Fields:
    row, plan = shown.row, shown.plan
    return {
        "source_id": str(row.id),
        "name": row.name,
        "connector_type": row.connector_type,
        "enabled": row.enabled,
        "removed": row.removed_at is not None,
        "digest": plan.digest,
        "references": _references(plan.references),
        "binding": plan.state,
        "bound": list(plan.bound),
    }


def _written(shown: onboard.Shown) -> Result:
    notes = [] if shown.plan.state == CURRENT else [UNBOUND_NOTE]
    return Result({**_shown(shown), "warnings": [*shown.warnings, *notes]})


async def check(context: Context, path: Path) -> Result:
    definition = onboard_definition.read(path)
    async with context.connect() as conn:
        checked = await onboard.check(conn, definition, context.settings, context.types)
    return Result(
        {
            "valid": True,
            "name": definition.name,
            "connector_type": definition.connector_type,
            "references": _references(checked.references),
            "warnings": list(checked.warnings),
        }
    )


async def add(context: Context, path: Path) -> Result:
    definition = onboard_definition.read(path)
    async with context.connect() as conn:
        return _written(
            await onboard.add(conn, definition, context.settings, context.types, person=True)
        )


async def update(context: Context, name: str, path: Path) -> Result:
    definition = onboard_definition.read(path)
    async with context.connect() as conn:
        return _written(
            await onboard.update(
                conn, name, definition, context.settings, context.types, person=True
            )
        )


def _own(shown: onboard.Shown) -> set[str]:
    """The names in the settings of credentials of this source that are entered in the console."""
    own = shown.row.id
    return {each.name for each in shown.plan.references if field_of(each.name, own) is not None}


def _stored(shown: onboard.Shown) -> list[Fields] | str:
    """When each credential was stored that somebody entered in the console, one that the settings
    do not name too; null for one that they name and that is not stored. For a directory that
    cannot be read a sentence."""
    directory, source_id = shown.stored, shown.row.id
    if directory is None or not directory.readable:
        needed = directory is None or directory.configured or bool(_own(shown))
        return STORED_NOTE if needed else []
    times: dict[str, str | None] = dict.fromkeys(_own(shown))
    for field_, time in directory.stored_at(source_id).items():
        times[source_secret_name(source_id, field_)] = time
    return [{"name": name, "stored_at": times[name]} for name in sorted(times)]


def _unapproved(shown: onboard.Shown) -> bool:
    """The settings name a credential of this source that is entered in the console, and no
    approval of these settings has it. Nobody can bind a source that was removed."""
    row, plan = shown.row, shown.plan
    covered = () if plan.state in (NONE, OUTDATED) else plan.bound
    return row.removed_at is None and not _own(shown) <= set(covered)


async def show(context: Context, name: str) -> Result:
    async with context.connect() as conn:
        directory = CredentialDirectory(context.settings)
        shown = await onboard.show(
            conn, name, context.settings, lambda each: directory.read([each])
        )
    fields = {**_shown(shown), "stored": _stored(shown), "source_state": shown.source_state}
    if _unapproved(shown):
        fields["note"] = UNAPPROVED_NOTE
    return Result({**fields, **(shown.look or {})})


async def bind(
    context: Context, name: str, digest: str, names: Sequence[str], state: str | None = None
) -> Result:
    async with context.connect() as conn:
        count = await onboard.bind(
            conn,
            name,
            names,
            expected_digest=digest,
            expected_state=state,
            look=CredentialDirectory(context.settings).look,
            settings=context.settings,
            person=True,
        )
    return Result({"name": name, "bound": sorted(names), "count": count})


def _stopped(fields: Fields, stopped: onboard_stop.Stopped) -> Result:
    """After the commit."""
    stopped.requests.record()
    return Result(fields, requests_ended=stopped.requests.error is None)


async def _id_of(conn: Conn, name: str) -> UUID:
    """The name gives the id and nothing else: what stops a source reads no settings."""
    source_id = await sources.id_by_name(conn, name)
    if source_id is None:
        raise Refused(NOT_FOUND, "unknown source")
    return source_id


async def unbind(context: Context, name: str) -> Result:
    async with context.connect() as conn:
        stopped = await onboard_stop.unbind(conn, await _id_of(conn, name))
    return _stopped({"name": name, "existed": stopped.changed}, stopped)


async def dry_run(
    context: Context, name: str, sample: int, timeout_seconds: int, digest: str | None = None
) -> Result:
    """``digest`` is that of ``show``. What is compared again when the row is loaded is the digest
    of the console, of the very row that had this one: the two never agree."""
    expected = None
    if digest is not None:
        async with context.connect() as conn:
            expected = await onboard_confirm.reviewed(
                conn, name, expected_digest=digest, person=True
            )
    report = await dry.dry_run(
        context.connect,
        context.settings,
        name,
        sample=sample,
        timeout_seconds=timeout_seconds,
        expected_digest=expected,
        threads=context.secret_threads,
    )
    return Result(report.as_dict(), report.passed)


async def enable(context: Context, name: str, digest: str | None) -> Result:
    async with context.connect() as conn:
        shown = await onboard.enable(
            conn, name, context.settings, person=True, expected_digest=digest
        )
    return Result({"source_id": str(shown.row.id), "name": name, "enabled": shown.row.enabled})


async def disable(context: Context, name: str) -> Result:
    """The emergency stop (``docs/work/M13-35.md``). ``changed``: the source was on."""
    async with context.connect() as conn:
        source_id = await _id_of(conn, name)
        stopped = await onboard_stop.disable(conn, source_id)
    named = {"source_id": str(source_id), "name": name}
    return _stopped({**named, "enabled": False, "changed": stopped.changed}, stopped)
