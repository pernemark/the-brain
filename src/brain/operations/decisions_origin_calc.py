"""From which database a file of ``python -m brain.operations.decisions save`` was made, and what
follows from it (``docs/work/M12-97.md`` decisions 1 to 3). Pure.

After a restore or a failover only a file of the database that was **lost** shows what was lost.
:func:`word` compares what the file says about its server with what the server says now, and only
values that both have. Each word names what follows, none is a proof: a snapshot of the volume has
everything of the database that it was made of but the start of its server.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

A_REPLICA: Final = "a-replica"
MAY_COUNT: Final = "may-count"
SHOWS_NOTHING: Final = "shows-nothing"
CANNOT_TELL: Final = "cannot-tell"

MEANS: Final = {
    A_REPLICA: "made on a server that followed another one: it shows nothing of what was lost if "
    "that server is the one that took over; else it counts only if the one that it followed was "
    "lost, and what had not reached it yet is not in the file",
    MAY_COUNT: "made from another database than this one: it counts only if that is the one that "
    "was lost (a copy for tests has this word too), and if it was made after the backup or the "
    "last moment of the replica, and before the restore or the failover",
    SHOWS_NOTHING: "made from this very database: it shows nothing of what was lost, unless the "
    "data was put back into it later than that",
    CANNOT_TELL: "whether it was made from this database or from the one that was lost cannot be "
    "told: go by its time, what you know of the event, and the rules of the guide",
}
_IDENTIFIER: Final = re.compile(r"-?[1-9][0-9]{0,18}")  # a bigint, below zero from 2038 on
_MAX_NUMBER: Final = 2**32 - 1


@dataclass(frozen=True)
class Made:
    """What a server says about itself, at the time ``at``. None: it did not say it.

    ``timeline`` is None in recovery too. ``table`` is the oid of the table ``sources``, and
    ``table_file`` the number of the file that holds it."""

    at: datetime
    identifier: str | None = None
    timeline: int | None = None
    database: int | None = None
    table: int | None = None
    table_file: int | None = None
    in_recovery: bool | None = None
    started: datetime | None = None


def word(file: Made | None, now: Made) -> str:
    """The first that fits. None: a file of a release before this one."""
    if file is None:
        return CANNOT_TELL
    places = (
        (file.identifier, now.identifier),
        (file.database, now.database),
        (file.table, now.table),
    )
    # The start for equality, and no time with it: a copy of the volume can run before the old
    # server gives its last file, and the clocks of two machines differ. A promotion is no start.
    same = (*places, (file.table_file, now.table_file), (file.started, now.started))
    this_server = all(None not in pair and pair[0] == pair[1] for pair in same)
    if file.in_recovery:
        return SHOWS_NOTHING if this_server else A_REPLICA
    if any(None not in pair and pair[0] != pair[1] for pair in places):
        return MAY_COUNT
    if file.timeline is None or now.timeline is None:
        return CANNOT_TELL
    if file.timeline < now.timeline:
        return MAY_COUNT
    if this_server and file.timeline == now.timeline:
        return SHOWS_NOTHING
    return CANNOT_TELL


def row(file: Made | None, now: Made) -> dict[str, str | None]:
    """The first line of ``compare``."""
    found = word(file, now)
    at = None
    if file is not None:
        at = file.at.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
    return {"file": found, "made": at, "means": MEANS[found]}


# --- in the file ----------------------------------------------------------------------------------


def _time_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def table_of(made: Made) -> dict[str, Any]:
    return {
        "at": _time_text(made.at),
        "system_identifier": made.identifier,
        "timeline": made.timeline,
        "database_oid": made.database,
        "sources_oid": made.table,
        "sources_file": made.table_file,
        "in_recovery": made.in_recovery,
        "server_started_at": None if made.started is None else _time_text(made.started),
    }


_KEYS: Final = table_of(Made(datetime.min.replace(tzinfo=UTC))).keys()


def _time(value: Any) -> datetime | None:
    if type(value) is not str:
        return None
    with contextlib.suppress(ValueError, OverflowError):  # a time zone can leave the calendar
        found = datetime.fromisoformat(value)
        if _time_text(found) == value:
            return found
    return None


def _is_number(value: Any) -> bool:
    return value is None or (type(value) is int and 0 < value <= _MAX_NUMBER)


def parsed(value: Any) -> Made | None:
    """What :func:`table_of` gave, or None when it is anything else."""
    if type(value) is not dict or value.keys() != _KEYS:
        return None
    identifier, in_recovery = value["system_identifier"], value["in_recovery"]
    timeline, started_at = value["timeline"], value["server_started_at"]
    at, started = _time(value["at"]), _time(started_at)
    numbers = (timeline, value["database_oid"], value["sources_oid"], value["sources_file"])
    if (
        at is None
        or (started is None and started_at is not None)
        or not (
            identifier is None or (type(identifier) is str and _IDENTIFIER.fullmatch(identifier))
        )
        or not (in_recovery is None or type(in_recovery) is bool)
        or not all(_is_number(each) for each in numbers)
        or not (timeline is None or in_recovery is False)
    ):
        return None
    return Made(at, identifier, *numbers, in_recovery, started)
