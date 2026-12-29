"""``proposed`` of a request that waits (``docs/work/M13-25.md`` decision 3): what the person who
confirms it is shown beyond the steps. Worked out anew for each reading, in the snapshot of the
request and its source, or under the lock of the source for a confirmation.

None where it cannot be worked out: nobody confirms such a request
(``request_shown_policy.whole``).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, Final
from uuid import UUID

from brain.core.operator_requests import Request
from brain.operations import credential_uses, draft_bounds, gap_reads, identity_commands
from brain.operations.console_answer_calc import SourceFacts, shown_time
from brain.operations.console_settings_policy import readable, shown_settings, stored_settings
from brain.operations.onboard_source import Refused
from brain.operations.read_snapshot import Connection
from brain.operations.request_shown_policy import COLLECTIONS, EDIT, OPERATORS
from brain.operations.settings_changes_calc import changes
from brain.permissions import collection_states

ABSENT: Final = "absent"


class Proposals:
    """Built once per app. ``listed``: the operator names that this console lists. ``window``: the
    purge's retention window in seconds, or None when this process does not know it."""

    def __init__(self, listed: Collection[str], window: int | None) -> None:
        self._listed = listed
        self._window = window

    def __repr__(self) -> str:
        return "<Proposals>"

    async def of(
        self,
        conn: Connection,
        request: Request,
        source_name: str | None,
        facts: SourceFacts | None,
    ) -> dict[str, Any] | None:
        """``proposed`` of ``request``, whose source has this name and, when its settings can be
        read, these facts. None for an action that has no form there."""
        if len(request.steps) != 1 or not isinstance(request.steps[0], Mapping):
            return None
        step = request.steps[0]
        action = step.get("action")
        if action == EDIT and facts is not None and request.source_id is not None:
            return await _edit(conn, step, request.source_id, facts)
        if action in COLLECTIONS and source_name is not None:
            return await self._collection(conn, step, source_name)
        if action in OPERATORS:
            return await self._identity(conn, step)
        return None

    async def _collection(
        self, conn: Connection, step: Mapping[str, Any], source_name: str
    ) -> dict[str, Any] | None:
        external_id = step.get("collection")
        if type(external_id) is not str:
            return None
        found = await collection_states.find(conn, source_name, external_id)
        if found is None:
            return {"collection": None, "window_seconds": self._window}
        retired = found.retired_at
        return {
            "collection": {
                "external_id": found.external_id,
                "name": found.name,
                "state": "live" if retired is None else "retired",
                "retired_since": None if retired is None else shown_time(retired),
                "items": await gap_reads.collection_items(conn, found.id),
            },
            "window_seconds": self._window,
        }

    async def _identity(self, conn: Connection, step: Mapping[str, Any]) -> dict[str, Any] | None:
        name = step.get("name")
        if type(name) is not str:
            return None
        try:
            found = await identity_commands.show(conn, name, self._listed)
        except identity_commands.Refused:
            found = {"state": ABSENT, "principals": 0, "sources": 0, "listed": name in self._listed}
        return {"identity": {"name": name, **found}}


async def _edit(
    conn: Connection, step: Mapping[str, Any], source_id: UUID, facts: SourceFacts
) -> dict[str, Any] | None:
    """The proposed settings as the page shows them, their review for this source and its binding
    of now, and what they change. None for settings that no client can have asked for: more than
    64 KiB, or names that are not right."""
    source = facts.overview
    try:
        stored = stored_settings(readable(step["settings"]), source_id)
        await draft_bounds.small_enough(conn, stored)
        schedules = (step["schedule"], step["reconcile_schedule"])
        now = shown_settings(facts.config, source_id)
        shown = shown_settings(stored, source_id)
        found, more = changes(now, shown, (source.schedule, source.reconcile_schedule), schedules)
        review = await credential_uses.review(conn, source_id, source.connector_type, stored)
    except (Refused, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None
    return {
        "settings": shown,
        "schedule": schedules[0],
        "reconcile_schedule": schedules[1],
        "review": review,
        "changes": found,
        "changes_more": more,
    }
