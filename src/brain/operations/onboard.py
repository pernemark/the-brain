"""Source onboarding over a connection: check, add, change, show, bind, enable
(``docs/work/M12-8.md`` decisions 4, 7, 8 and 11). What takes away again, ``unbind`` and
``disable``, is ``brain.operations.onboard_stop``; the dry run is ``brain.operations.dry_run``.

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

**A person confirms** (``brain.operations.onboard_confirm``). :func:`add`, a change, :func:`bind`
and :func:`enable` are told whether a person acts, without a default, so that no caller forgets it.

**Enabling is gated.** A source is enabled only while every secret its configuration references is
effective, by the engine's own rule. A platform secret never is.

**Not a command.** Run as one, it says so and ends with 2: with Python's own 0 it would look as if a
source had been switched off (``docs/work/M13-35.md`` decision 9).
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from brain.config import Settings
from brain.core.catalog import secret_bindings, sources
from brain.core.catalog.sources import Source, SourceState
from brain.core.secret_binding_policy import Binding
from brain.operations import onboard_calc
from brain.operations.console_answer_calc import Directory
from brain.operations.credential_name_policy import credential_refusal
from brain.operations.onboard_calc import CURRENT, Plan, Reference
from brain.operations.onboard_checks import validate
from brain.operations.onboard_confirm import confirmed, seen, to_look_at
from brain.operations.onboard_definition import Definition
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
    locked,
    snapshot,
)
from brain.operations.source_state import Look, compared, state_of

logger = logging.getLogger("brain.operations.onboard")

_NO_COMMAND: Final = (
    "This module is not a command, and nothing was done. Use: python -m brain.worker.onboard"
)
_ADD_LOCK: Final = b"SELECT pg_advisory_xact_lock(%s)"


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
    """A source row and its plan, read in one transaction. ``look``: what a person has to look at
    (:func:`show`, while nobody has confirmed the settings); ``source_state``, and ``stored``, what
    is stored for the source: from :func:`show`."""

    row: Source
    plan: Plan
    warnings: tuple[str, ...] = field(default=())
    look: Mapping[str, Any] | None = None
    source_state: str | None = None
    stored: Directory | None = None

    def __repr__(self) -> str:
        return f"<Shown {self.row.id}>"


def audit(message: str, row: Source | SourceState, **fields: int) -> None:
    """One record per write: the id, the type and counts, never a name or a digest."""
    held = {"source_id": str(row.id), "connector_type": row.connector_type, **fields}
    logger.info(message, extra={"fields": held})


async def _write(conn: Conn, definition: Definition, row: Source | None, *, person: bool) -> Source:
    """``definition`` through the catalog's own checks and write: a new source is disabled, and
    ``unconfirmed`` unless a person adds it; an existing one (``row``) keeps both. Neither another
    source's name nor one that looks like a credential is written."""
    known = None if row is None else row.id
    for name, paths in onboard_calc.key_paths(definition.config).items():
        text = onboard_calc.reserved_refusal(name, paths[0], known) or credential_refusal(
            name, paths[0], known
        )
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
            unconfirmed=row is None and not person,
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
    warnings = validate(definition, settings, types)
    async with conn.transaction(force_rollback=True):
        row = await sources.get_by_name(conn, definition.name)
        await _write(conn, definition, row, person=True)  # a command, and nothing stays
    known = None if row is None else row.id
    named = settings.embeddings_credential_ref
    found = onboard_calc.references(definition.config, known, named)
    return Checked(definition, found, warnings)


async def add(
    conn: Conn,
    definition: Definition,
    settings: Settings,
    types: Collection[str],
    *,
    person: bool,
    recorded: bool = True,
) -> Shown:
    """Store a new source, disabled, and ``unconfirmed`` unless a person adds it. The name of an
    existing source, a removed one too, is refused, and that source keeps its settings. Not
    ``recorded``, here and for a change: the caller only looks what this gives, and rolls it
    back."""
    warnings = validate(definition, settings, types)
    async with conn.transaction():
        await conn.execute(_ADD_LOCK, (onboard_calc.add_lock_key(definition.name),))
        held = await sources.get_by_name(conn, definition.name)
        if held is not None:
            text = "a source with this name exists"
            if held.removed_at is not None:
                text = "a removed source holds this name"
            raise Refused(NAME_TAKEN, text, field="name", source_id=held.id)
        stored = await _write(conn, definition, None, person=person)
        shown = await _shown(conn, stored, settings, warnings)
    if recorded:
        audit("source added", shown.row)
    return shown


async def update(
    conn: Conn,
    ref: Ref,
    definition: Definition,
    settings: Settings,
    types: Collection[str],
    *,
    person: bool,
    recorded: bool = True,
) -> Shown:
    """Replace the configuration and the schedules of a source of the same name and type. A source
    that is enabled stays enabled; a changed configuration voids its binding. A person confirms the
    settings that this writes."""
    warnings = validate(definition, settings, types)
    async with conn.transaction():
        row = await locked(conn, ref)
        if definition.name != row.name:
            raise Refused(
                INVALID, "`name` is not the name of this source", field="name", source_id=row.id
            )
        stored = await _write(conn, definition, row, person=person)
        stored = await confirmed(conn, stored, person=person)
        shown = await _shown(conn, stored, settings, warnings)
    if recorded:
        audit("source updated", shown.row)
    return shown


async def show(conn: Conn, ref: Ref, settings: Settings, look: Look) -> Shown:
    """The source, a removed one too, and its plan, from one snapshot of its own; and what is stored
    for it."""
    async with snapshot(conn, ref) as loaded:
        shows = await to_look_at(conn, loaded.row)
        stored = await look(loaded.row.id)
        state = await state_of(conn, loaded.row, stored)
    plan = _plan(loaded.row, loaded.binding, settings)
    return Shown(loaded.row, plan, look=shows, source_state=state, stored=stored)


async def bind(
    conn: Conn,
    ref: Ref,
    names: Sequence[str],
    *,
    expected_digest: str,
    expected_state: str | None,
    look: Look,
    settings: Settings,
    person: bool,
) -> int:
    """Bind exactly ``names`` for the configuration with the digest the operator reviewed; the
    number of names. Refused here for a platform secret, with its own text; the catalog refuses it
    too, and everything else (``secret_bindings.bind``). ``expected_state`` is ``source_state`` as
    the operator was shown it, compared with what ``look`` lists under the lock
    (``source_state.compared``)."""
    row = live(await find(conn, ref))
    named = settings.embeddings_credential_ref
    for name in names:
        text = onboard_calc.platform_refusal(name, name, named)
        if text is not None:
            raise Refused(INVALID, text, source_id=row.id)
    with catalog_refusals(row.id):
        async with conn.transaction():  # what was shown is compared under the row lock
            await compared(conn, row, names, expected_state, look, person=person)
            bound = await secret_bindings.bind(
                conn, row.id, names, expected_config_digest=expected_digest, settings_named=named
            )
            await confirmed(conn, row, person=person)
    audit("source bound", row, bound=len(bound.names))
    return len(bound.names)


async def enable(
    conn: Conn, ref: Ref, settings: Settings, *, person: bool, expected_digest: str | None = None
) -> Shown:
    """Enable the source, only while its binding is current and covers every reference.
    ``expected_digest`` is that of ``show``, required while the settings are not confirmed."""
    async with conn.transaction():
        row = await locked(conn, ref)
        seen(row, expected_digest)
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
                unconfirmed=False,  # the row is there, and keeps its mark
            )
        stored = await confirmed(conn, stored, person=person)
    audit("source enabled", stored)
    return Shown(stored, shown.plan)


if __name__ == "__main__":
    print(_NO_COMMAND, file=sys.stderr)
    raise SystemExit(2)
