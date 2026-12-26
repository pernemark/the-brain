"""The state of a source that a person was shown, compared under the row lock
(``docs/work/M13-40.md`` decisions 1, 3 and 7).

An approval lets a stored credential go to the address in the settings. When the settings were
changed and changed back since the person looked, their digest is the same again, but the stored
value may be one that somebody has entered for the other address. ``source_state`` tells the two
apart.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Final

from brain.core.catalog import secret_bindings
from brain.core.catalog.sources import Source
from brain.core.secret_binding_policy import config_digest
from brain.core.source_secret_names_policy import is_reserved
from brain.operations.console_body_policy import CHANGED
from brain.operations.console_settings_policy import source_state
from brain.operations.onboard_source import INVALID, Conn, Refused, locked

CHANGED_TEXT: Final = (
    "the source has changed since `show` printed this state: run `show` and look at it again"
)
OPTION_TEXT: Final = (
    "a credential that was entered in the console is bound only with `--source-state`, the "
    "`source_state` that `show` prints"
)


async def state_of(conn: Conn, row: Source) -> str:
    """``source_state`` of ``row``, which the caller holds locked or reads in one snapshot."""
    pinned = config_digest(row.connector_type, row.config)
    bound = await secret_bindings.get_bound(conn, row.id)
    return source_state(row.id, row.updated_at, secret_bindings.approved_at(bound, pinned))


async def compared(
    conn: Conn, row: Source, names: Collection[str], expected: str | None, *, person: bool
) -> None:
    """For :func:`brain.operations.onboard.bind`, in its transaction: the source is as the person
    was shown it. A person who binds a credential that was entered in the console has to say so;
    without a word nothing is compared. The row stays locked until the transaction ends."""
    if expected is None:
        if person and any(is_reserved(name) for name in names):
            raise Refused(INVALID, OPTION_TEXT, source_id=row.id)
        return
    if expected != await state_of(conn, await locked(conn, row.id)):
        raise Refused(CHANGED, CHANGED_TEXT, source_id=row.id)
