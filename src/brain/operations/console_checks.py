"""The console checks settings without storing them (``docs/work/M13-28.md`` decision 4).

``POST /api/sources/check`` takes the body of ``POST /api/sources`` and refuses exactly what adding
would refuse, but for a name that a live source of the same type has: then it checks a change of
that source. The answer says what a person would have to look at before using exactly these
settings.

It is the write itself, in a transaction that is rolled back: so nothing that a write refuses can
pass here. It leaves no row, no file and no record of a write.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from brain.core.catalog import sources
from brain.core.connector_source import referenced_secrets
from brain.operations import credential_uses, onboard
from brain.operations.console_actions import OK, Actions, Answer, Ask, wanted_by
from brain.operations.console_answer_calc import shown_time
from brain.operations.console_settings_policy import shown_name, stored_settings
from brain.operations.onboard import Shown
from brain.operations.onboard_definition import check_shape
from brain.operations.onboard_source import Refused
from brain.operations.read_snapshot import Connection


@dataclass(frozen=True, repr=False)
class Found:
    """What the transaction leaves for the answer, once it is rolled back."""

    exists: bool
    shown: Shown
    review: dict[str, Any]

    def __repr__(self) -> str:
        return f"<Found {self.shown.row.id}>"


class ConsoleCheck(Actions):
    async def check(self, ask: Ask) -> Answer:
        wanted = wanted_by(ask.body)

        async def action(conn: Connection) -> Found:
            check_shape(wanted)
            async with conn.transaction(force_rollback=True):
                held = await sources.get_by_name(conn, wanted.name)
                live = held is not None and held.removed_at is None
                if held is None or not live or held.connector_type != wanted.connector_type:
                    exists, shown = False, await self.stored_new(conn, wanted, ask, recorded=False)
                else:
                    full = replace(wanted, config=stored_settings(wanted.config, held.id))
                    exists, shown = (
                        True,
                        await onboard.update(
                            conn,
                            held.id,
                            full,
                            self.settings(),
                            self.connector_types,
                            person=False,  # nobody confirms anything here
                            recorded=False,
                        ),
                    )
                row = shown.row
                review = await credential_uses.review(conn, row.id, row.connector_type, row.config)
            return Found(exists, shown, review)

        found = await self.reads.write(ask.operator, action, ask.budget)
        if isinstance(found, Refused):
            raise found
        row = found.shown.row
        names = {shown_name(name, row.id) for name in referenced_secrets(row.config)}
        return OK, {
            "now": shown_time(self.clock()),
            "exists": found.exists,
            "references": sorted(names),
            "warnings": list(found.shown.warnings),
            "review": found.review,
        }
