"""The groups that may view a space, from Confluence 9.1 on (M06-19).

``GET space/{key}/permissions`` names the groups that may be meant (:mod:`space_policy`); each is
then asked for by its name, and only an answer with ``read`` on ``space`` for that space, naming
that group, makes it a grant. A ``404`` drops that group alone. Every other failure, a ``404`` of
the whole listing (an older Confluence) included, leaves the space unknown. Users and entries of
another type are left out, which only narrows; so is a group beyond the first 200 or with a name
that is never requested, and then the listing is incomplete. Whether anonymous visitors may view is
asked and passed on. Every request goes through the call's client, so it counts towards its budget
and a 429 is a limit of the source. Nothing is kept between calls.

The state of users has no documented source: it is asked of the reads given.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.connectors.confluence.access_model import Grants, UserState
from brain.connectors.confluence.access_reads import SpaceGrants, UserStateReads
from brain.connectors.confluence.client import ABSENT, Client
from brain.connectors.confluence.items_policy import requestable
from brain.connectors.confluence.principal_policy import fold_group_name
from brain.connectors.confluence.space_policy import (
    candidates,
    parse_entries,
    views,
    views_as_group,
)
from brain.core.connector_api import Source


class DocumentedReads:
    """The documented view grants of a space; user states from ``states``."""

    __slots__ = ("_states",)

    def __init__(self, states: UserStateReads) -> None:
        self._states = states

    def __repr__(self) -> str:
        return "<DocumentedReads>"

    async def space_grants(self, client: Client, source: Source, space_key: str) -> SpaceGrants:
        at = client.read_time()
        parts = ("space", space_key, "permissions")
        listed = candidates(parse_entries(await client.get(parts), space_key))
        visitors = await client.get((*parts, "anonymous"))
        anonymous = views(parse_entries(visitors, space_key))
        groups = []
        complete = listed.complete
        for name in listed.names:
            if not requestable(name):
                complete = False
                continue
            answer = await client.get((*parts, "group", name), absent=True)
            if answer is not ABSENT and views_as_group(parse_entries(answer, space_key), name):
                groups.append(fold_group_name(name))
        grants = Grants((), tuple(groups), complete, listed.others)
        return SpaceGrants(grants, anonymous, at)

    async def user_states(self, source: Source, user_keys: Sequence[str]) -> Sequence[UserState]:
        return await self._states.user_states(source, user_keys)
