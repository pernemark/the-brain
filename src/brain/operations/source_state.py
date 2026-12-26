"""The state of a source that a person was shown, compared under the row lock
(``docs/work/M13-40.md`` decisions 1, 3 and 7, ``docs/work/M13-41.md`` decisions 1 and 3).

An approval lets a stored credential go to the address in the settings. When the settings were
changed and changed back since the person looked, their digest is the same again, but the stored
value may be one that somebody has entered for the other address; and it may be another value while
the settings stayed as they are. ``source_state`` tells these apart. What is stored is listed under
the lock, where no store of the source can be under way.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Final
from uuid import UUID

from brain.core.catalog import secret_bindings
from brain.core.catalog.sources import Source
from brain.core.secret_binding_policy import config_digest
from brain.core.source_secret_names_policy import is_reserved
from brain.operations.console_answer_calc import Directory
from brain.operations.console_body_policy import CHANGED, ENTRY_OFF, NO_ENTRY
from brain.operations.console_settings_policy import source_state
from brain.operations.onboard_source import INVALID, Conn, Refused, locked

Look = Callable[[UUID], Awaitable[Directory]]
"""What is stored for the source, whose row the caller holds locked."""

UNREADABLE: Final = "The directory of the entered credentials cannot be used now. Try again later."
CHANGED_TEXT: Final = (
    "the source has changed since `show` printed this state: run `show` and look at it again"
)
OPTION_TEXT: Final = (
    "a credential that was entered in the console is bound only with `--source-state`, the "
    "`source_state` that `show` prints"
)


async def state_of(conn: Conn, row: Source, directory: Directory) -> str:
    """``source_state`` of ``row``, which the caller holds locked or reads in one snapshot."""
    pinned = config_digest(row.connector_type, row.config)
    bound = await secret_bindings.get_bound(conn, row.id)
    approved = secret_bindings.approved_at(bound, pinned)
    return source_state(row.id, row.updated_at, approved, directory.times(row.id))


def looked_at(directory: Directory, source_id: UUID) -> None:
    """Nobody approves a credential that was entered in the console while nobody can look at which
    one is stored."""
    if not directory.readable:
        text = UNREADABLE if directory.configured else NO_ENTRY
        raise Refused(ENTRY_OFF, text, source_id=source_id)


async def compared(
    conn: Conn, row: Source, names: Iterable[str], expected: str | None, look: Look, *, person: bool
) -> None:
    """For :func:`brain.operations.onboard.bind`, in its transaction: the source is as the person
    was shown it. A person who binds a credential that was entered in the console has to say so;
    for the files of a deployment nothing is compared without a word. The row stays locked until
    the transaction ends."""
    entered = any(is_reserved(name) for name in names)
    if expected is None:
        if not entered:
            return
        if person:
            raise Refused(INVALID, OPTION_TEXT, source_id=row.id)
    row = await locked(conn, row.id)
    directory = await look(row.id)
    if entered:
        looked_at(directory, row.id)
    if expected is not None and expected != await state_of(conn, row, directory):
        raise Refused(CHANGED, CHANGED_TEXT, source_id=row.id)
