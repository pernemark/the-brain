"""Source onboarding over a connection: check, add, change, show, bind, unbind, enable
(``docs/work/M12-8.md`` decisions 4, 7, 8 and 11). The dry run is ``brain.operations.dry_run``.

The operator's command (``brain.operations.onboard_commands``) and the console's write API (M13-6)
call these functions. Each takes a connection and does its work in one transaction, or in a
savepoint of the caller's: a caller that wraps a call in a transaction of its own can first check
something under the row lock (``onboard_source.locked``) and read its answer before the commit. An
audit record is written when the function's own block ended; such a caller's rollback after that
is the caller's to log.

**Atomic.** ``sources.upsert`` writes every column of a row, so nobody may write between what was
read and what is written:

- :func:`add` holds an advisory lock of the name from before its check until the commit, so a second
  ``add`` of the name sees the first one's row and is refused;
- every change of an existing source holds its row lock (``sources.lock_live``), as
  ``secret_bindings.bind`` holds one. A new configuration keeps the ``enabled`` read under the
  lock, and :func:`enable` writes back the configuration its gate judged.

All of it needs READ COMMITTED, the default: what is read after a lock is then the newest state.

**Enabling is gated.** A source is enabled only while every secret its configuration references is
effective, by the engine's own rule. A platform secret never is.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from brain.config import Settings
from brain.core.catalog import secret_bindings, sources
from brain.core.catalog.sources import Source
from brain.core.cron_calc import InvalidCron, longest_gap, parse
from brain.core.secret_binding_policy import Binding
from brain.operations import onboard_calc
from brain.operations.onboard_calc import CURRENT, Plan, Reference
from brain.operations.onboard_definition import Definition, check_shape
from brain.operations.onboard_source import (
    INVALID,
    NAME_TAKEN,
    NOT_READY,
    Conn,
    Ref,
    Refused,
    catalog_refusals,
    find,
    live,
    load,
    locked,
)
from brain.permissions.evaluator import freshness_from_settings

logger = logging.getLogger("brain.operations.onboard")

_ADD_LOCK: Final = b"SELECT pg_advisory_xact_lock(%s)"
NO_RECONCILE: Final = (
    "no reconcile schedule: items are hidden once their permission evidence is older than {window}"
)
LONG_GAP: Final = (
    "the longest gap of the reconcile schedule is {gap}, over the permission freshness window of "
    "{window}: items are hidden in between"
)


@dataclass(frozen=True, repr=False)
class Checked:
    """A definition that passed: what it references, and what the operator should know."""

    definition: Definition
    references: tuple[Reference, ...]
    warnings: tuple[str, ...]

    def __repr__(self) -> str:
        return "<Checked>"


@dataclass(frozen=True, repr=False)
class Shown:
    """A source row and its plan, read in one transaction."""

    row: Source
    plan: Plan
    warnings: tuple[str, ...] = field(default=())

    def __repr__(self) -> str:
        return f"<Shown {self.row.id}>"


def _audit(message: str, row: Source, **fields: int) -> None:
    """One record per write: the id, the type and counts, never a name or a digest."""
    held = {"source_id": str(row.id), "connector_type": row.connector_type, **fields}
    logger.info(message, extra={"fields": held})


def _seconds(value: timedelta) -> str:
    return f"{int(value.total_seconds())} seconds"


def _freshness_warnings(definition: Definition, settings: Settings) -> tuple[str, ...]:
    """The scheduler's own rule (M02-9): a warning, never a refusal."""
    window = freshness_from_settings(settings).window(definition.connector_type)
    if definition.reconcile_schedule is None:
        return (NO_RECONCILE.format(window=_seconds(window)),)
    gap = longest_gap(definition.reconcile_schedule, datetime.now(UTC))
    if gap <= window:
        return ()
    return (LONG_GAP.format(gap=_seconds(gap), window=_seconds(window)),)


def _check_schedule(value: str | None, name: str) -> None:
    if value is None:
        return
    try:
        parse(value)
    except InvalidCron:
        raise Refused(
            INVALID, f"`{name}` is not a valid five-field cron expression", field=name
        ) from None


def _validate(
    definition: Definition, settings: Settings, types: Collection[str]
) -> tuple[str, ...]:
    """Everything that needs no database: the warnings, or :class:`Refused`."""
    check_shape(definition)
    if definition.connector_type not in types:
        raise Refused(
            INVALID, "`connector_type` is not a registered connector type", field="connector_type"
        )
    _check_schedule(definition.schedule, "schedule")
    _check_schedule(definition.reconcile_schedule, "reconcile_schedule")
    for name, paths in onboard_calc.key_paths(definition.config).items():
        text = onboard_calc.platform_refusal(name, paths[0], settings.embeddings_credential_ref)
        if text is not None:
            raise Refused(INVALID, text, field=onboard_calc.ROOT)
    return _freshness_warnings(definition, settings)


async def _write(conn: Conn, definition: Definition, row: Source | None) -> Source:
    """``definition`` through the catalog's own checks and write: a new source is disabled, an
    existing one (``row``) keeps its flag."""
    known = None if row is None else row.id
    for name, paths in onboard_calc.key_paths(definition.config).items():
        text = onboard_calc.reserved_refusal(name, paths[0], known)
        if text is not None:
            raise Refused(INVALID, text, field=onboard_calc.ROOT, source_id=known)
    blank = not definition.name.strip()
    with catalog_refusals(known, "name" if blank else onboard_calc.ROOT):
        return await sources.upsert(
            conn,
            name=definition.name,
            connector_type=definition.connector_type,
            config=definition.config,
            schedule=definition.schedule,
            reconcile_schedule=definition.reconcile_schedule,
            enabled=False if row is None else row.enabled,
        )


def _plan(row: Source, binding: Binding | None, settings: Settings) -> Plan:
    named = settings.embeddings_credential_ref
    return onboard_calc.plan(row.id, row.connector_type, row.config, binding, named)


async def _shown(
    conn: Conn, row: Source, settings: Settings, warnings: tuple[str, ...] = ()
) -> Shown:
    binding = await secret_bindings.get(conn, row.id)
    return Shown(row, _plan(row, binding, settings), warnings)


async def check(
    conn: Conn, definition: Definition, settings: Settings, types: Collection[str]
) -> Checked:
    """Everything a write of the definition would refuse, in a transaction that is rolled back. A
    source of that name may exist."""
    warnings = _validate(definition, settings, types)
    async with conn.transaction(force_rollback=True):
        row = await sources.get_by_name(conn, definition.name)
        await _write(conn, definition, row)
    known = None if row is None else row.id
    named = settings.embeddings_credential_ref
    found = onboard_calc.references(definition.config, known, named)
    return Checked(definition, found, warnings)


async def add(
    conn: Conn, definition: Definition, settings: Settings, types: Collection[str]
) -> Shown:
    """Store a new source, disabled. The name of an existing source, a removed one too, is
    refused, and that source keeps its settings."""
    warnings = _validate(definition, settings, types)
    async with conn.transaction():
        await conn.execute(_ADD_LOCK, (onboard_calc.add_lock_key(definition.name),))
        held = await sources.get_by_name(conn, definition.name)
        if held is not None:
            text = "a source with this name exists"
            if held.removed_at is not None:
                text = "a removed source holds this name"
            raise Refused(NAME_TAKEN, text, field="name", source_id=held.id)
        shown = await _shown(conn, await _write(conn, definition, None), settings, warnings)
    _audit("source added", shown.row)
    return shown


async def update(
    conn: Conn, ref: Ref, definition: Definition, settings: Settings, types: Collection[str]
) -> Shown:
    """Replace the configuration and the schedules of a source of the same name and type. A source
    that is enabled stays enabled; a changed configuration voids its binding."""
    warnings = _validate(definition, settings, types)
    async with conn.transaction():
        row = await locked(conn, ref)
        if definition.name != row.name:
            raise Refused(
                INVALID, "`name` is not the name of this source", field="name", source_id=row.id
            )
        shown = await _shown(conn, await _write(conn, definition, row), settings, warnings)
    _audit("source updated", shown.row)
    return shown


async def show(conn: Conn, ref: Ref, settings: Settings) -> Shown:
    """The source, a removed one too, and its plan, from one snapshot of its own."""
    loaded = await load(conn, ref)
    return Shown(loaded.row, _plan(loaded.row, loaded.binding, settings))


async def bind(
    conn: Conn, ref: Ref, names: Sequence[str], *, expected_digest: str, settings: Settings
) -> int:
    """Bind exactly ``names`` for the configuration with the digest the operator reviewed; the
    number of names. Refused here for a platform secret, with its own text; the catalog refuses it
    too, and everything else (``secret_bindings.bind``)."""
    row = live(await find(conn, ref))
    named = settings.embeddings_credential_ref
    for name in names:
        text = onboard_calc.platform_refusal(name, name, named)
        if text is not None:
            raise Refused(INVALID, text, source_id=row.id)
    with catalog_refusals(row.id):
        bound = await secret_bindings.bind(
            conn, row.id, names, expected_config_digest=expected_digest, settings_named=named
        )
    _audit("source bound", row, bound=len(bound.names))
    return len(bound.names)


async def unbind(conn: Conn, ref: Ref) -> bool:
    """Remove the source's binding; True when there was one."""
    async with conn.transaction():
        row = await locked(conn, ref)
        existed = await secret_bindings.unbind(conn, row.id)
    if existed:
        _audit("source unbound", row)
    return existed


async def enable(conn: Conn, ref: Ref, settings: Settings) -> Shown:
    """Enable the source, only while its binding is current and covers every reference."""
    async with conn.transaction():
        row = await locked(conn, ref)
        shown = await _shown(conn, row, settings)
        if shown.plan.state != CURRENT:
            raise Refused(
                NOT_READY,
                f"the binding of the referenced secrets is `{shown.plan.state}`: bind them first",
                source_id=row.id,
            )
        with catalog_refusals(row.id):
            stored = await sources.upsert(
                conn,
                name=row.name,
                connector_type=row.connector_type,
                config=row.config,
                schedule=row.schedule,
                reconcile_schedule=row.reconcile_schedule,
                enabled=True,
            )
    _audit("source enabled", stored)
    return Shown(stored, shown.plan)
