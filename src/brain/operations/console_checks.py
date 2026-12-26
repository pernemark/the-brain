"""The console checks settings without storing them (``docs/work/M13-28.md`` decision 4), and
takes an approval away (``docs/work/M13-17.md`` decision 2).

``POST /api/sources/check`` takes the body of ``POST /api/sources`` and refuses exactly what adding
would refuse, but for a name that a live source of the same type has: then it checks a change of
that source. The answer says what a person would have to look at before using exactly these
settings.

It is the write itself, in a transaction that is rolled back: so nothing that a write refuses can
pass here. It leaves no row, no file and no record of a write. That holds for the bounds of what a
client adds too: they are looked at when it is the client that asks.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from brain.core.catalog import sources
from brain.core.connector_source import referenced_secrets
from brain.core.operator_request_stop import Ended
from brain.operations import credential_uses, draft_bounds, onboard, onboard_stop
from brain.operations.console_actions import OK, Actions, Answer, Ask, Done, wanted_by
from brain.operations.console_answer_calc import shown_time
from brain.operations.console_edit_policy import same_settings
from brain.operations.console_settings_policy import shown_name, stored_settings
from brain.operations.draft_name_policy import check_new_name
from brain.operations.onboard import Shown
from brain.operations.onboard_definition import check_shape
from brain.operations.onboard_source import Refused
from brain.operations.operator_access import unavailable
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
                if held is None and not ask.person:
                    check_new_name(wanted.name)
                if held is None or not live or held.connector_type != wanted.connector_type:
                    exists, shown = False, await self.stored_new(conn, wanted, ask, recorded=False)
                else:
                    full = replace(wanted, config=stored_settings(wanted.config, held.id))
                    # A change of the schedules alone has no bound, as for an edit.
                    if not ask.person and not same_settings(
                        held.connector_type, held.config, full.config
                    ):
                        await draft_bounds.small_enough(conn, full.config)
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
            # After the rollback, which gives the locks back: nobody waits for the review. It is of
            # the other sources, and of an approval that no write of settings changes.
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

    async def unapprove(self, ask: Ask) -> Answer:
        """Take the approval of the source's credentials away; no error when there is none. It only
        takes away, so neither a digest nor a credential that is being stored holds it back, and it
        commits first: an answer that cannot be read undoes nothing, as for ``disable``. It ends the
        requests that would approve again, and says so when it could not."""
        ended: list[Ended] = []

        async def action(conn: Connection) -> Done:
            found = await onboard_stop.unbind(conn, ask.id, ask.budget.left)
            ask.audited = found.changed
            ended.append(found.requests)
            return Done(ask.audited, self.clock())

        await self.write(ask, action)
        ended[0].record()
        if ended[0].error is not None:
            raise unavailable(ended[0].error)
        ask.budget = self.reads.budget()
        return await self.detail(*await self.facts(ask))
