"""When a person's act confirms the settings of a source (``docs/work/M13-28.md`` decisions 1, 2).

A client may add a source whose settings no person has seen: it is ``unconfirmed``. The functions of
``brain.operations.onboard`` are told whether a person acts, and only then is the mark taken away:
under the row lock, in the transaction of the act, after whatever may refuse it.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final

from brain.core.catalog import source_confirmation
from brain.core.catalog.sources import Source
from brain.core.secret_binding_policy import config_digest
from brain.operations import credential_uses
from brain.operations.console_body_policy import CHANGED
from brain.operations.console_settings_policy import shown_settings, source_digest
from brain.operations.onboard_source import UNCONFIRMED, Conn, Ref, Refused, locked

CHANGED_TEXT: Final = (
    "the settings are not those with this digest: run `show` and look at them again"
)
UNCONFIRMED_TEXT: Final = (
    "no person has confirmed the settings of this source: run `show`, look at them and give the "
    "digest that it prints with `--digest`"
)


async def confirmed(conn: Conn, row: Source, *, person: bool) -> Source:
    """``row``, which the caller holds locked, as this leaves it."""
    if not person:
        return row
    await source_confirmation.confirm(conn, row.id)
    return replace(row, unconfirmed=False)


def seen(row: Source, expected_digest: str | None) -> None:
    """The locked row is the one that the person was shown: it has the digest of ``show``. Without
    a digest nothing says so, and only a source that is confirmed goes without."""
    if expected_digest is None:
        if row.unconfirmed:
            raise Refused(UNCONFIRMED, UNCONFIRMED_TEXT, source_id=row.id)
    elif expected_digest != config_digest(row.connector_type, row.config):
        raise Refused(CHANGED, CHANGED_TEXT, source_id=row.id)


async def to_look_at(conn: Conn, row: Source) -> dict[str, Any] | None:
    """What ``show`` adds for a source that nobody has confirmed: its settings and the ``review``
    that the console gives, both as the console shows them, and the schedules, which a client can
    write too; None for every other source. The digest of ``show`` stands for the settings alone: a
    schedule is nothing that is confirmed (``docs/work/M13-25.md`` decision 2)."""
    if not row.unconfirmed:
        return None
    return {
        "unconfirmed": True,
        "schedule": row.schedule,
        "reconcile_schedule": row.reconcile_schedule,
        "settings": shown_settings(row.config, row.id),
        "review": await credential_uses.review(conn, row.id, row.connector_type, row.config),
    }


async def reviewed(conn: Conn, ref: Ref, *, expected_digest: str, person: bool) -> str:
    """For an act that is no write, a dry run: the digest of ``show`` is compared, and a person
    confirms the settings. The result is the console's digest, which has the schedules in it, of
    the very row that was compared: given on, it refuses what changes after this commit."""
    async with conn.transaction():
        row = await locked(conn, ref)
        seen(row, expected_digest)
        digest = source_digest(row)  # settings that have none are not confirmed
        await confirmed(conn, row, person=person)
    return digest
