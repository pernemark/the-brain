"""Group memberships and user reads for one ``permissions()`` call (M06-6 decisions 3, 11, 14).

- **Memberships:** at most 20 groups in sorted order, each read with ``GET group/member``
  (``includeInactiveUsers=false``, ``maxResults`` 50) to at most 5,000 members. A listing cut
  short, or holding a member without a key, is incomplete. A group not read has no listing
  (``membership_unknown``); a 404, 401 or 403 raises ``PermissionUnknown`` (the client).
- **Users:** at most 1,000 reads in all: user keys in sorted order, then usernames in sorted order.
  A key not read has no state (``user_state_unknown``); a name not read gives a lookup without a
  key (``user_unresolved``). That is narrowing, never a raise and never a default state.

Each read is taken with the clock read before it. A value that is never requested (empty, ``.``
or ``..``) is not read: the group or user stays unknown.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime

from brain.connectors.jira.access_model import Membership, UserLookup, UserState
from brain.connectors.jira.client import Client, Unrequestable
from brain.connectors.jira.paging_policy import PageRefused, offset_page
from brain.connectors.jira.reads_policy import member_keys, user_lookup, user_state
from brain.connectors.jira.value_check import unknown

Clock = Callable[[], datetime]
MAX_GROUPS = 20
MAX_MEMBERS = 5_000
MEMBER_PAGE = 50
MAX_USERS = 1_000


async def _membership(client: Client, group: str, at: datetime) -> Membership:
    members: list[str] = []
    whole = True
    start = 0
    while True:
        query = (
            ("groupname", group),
            ("includeInactiveUsers", "false"),
            ("startAt", str(start)),
            ("maxResults", str(MEMBER_PAGE)),
        )
        body = await client.get(("group", "member"), query)
        refused = False
        try:
            page = offset_page(body, start, "values")
        except PageRefused:
            refused = True
        if refused:
            raise unknown("a Jira group member page is not consistent")
        keys, complete = member_keys(page.entries)
        members.extend(keys)
        whole = whole and complete
        if page.last:
            return Membership(group, tuple(members), whole, at)
        if page.next_start >= MAX_MEMBERS:
            return Membership(group, tuple(members), False, at)
        start = page.next_start


async def memberships(client: Client, groups: Sequence[str], clock: Clock) -> list[Membership]:
    found = []
    for group in sorted(groups)[:MAX_GROUPS]:
        at = clock()
        try:
            client.url(("group",), (("groupname", group),))
        except Unrequestable:
            continue
        found.append(await _membership(client, group, at))
    return found


async def _get_user(client: Client, field: str, value: str) -> object | None:
    try:
        client.url(("user",), ((field, value),))
    except Unrequestable:
        return None
    return await client.get(("user",), ((field, value),), missing=True)


async def users(
    client: Client, keys: Sequence[str], names: Sequence[str], clock: Clock
) -> tuple[list[UserState], list[UserLookup]]:
    """States of ``keys`` and lookups of ``names``, read within the bound of 1,000 reads."""
    plan = [("key", key) for key in sorted(set(keys))]
    plan += [("username", name) for name in sorted(set(names))]
    states: list[UserState] = []
    lookups: list[UserLookup] = []
    for field, value in plan[:MAX_USERS]:
        at = clock()
        body = await _get_user(client, field, value)
        if field == "key":
            state = user_state(body, value, at)
            if state is not None:
                states.append(state)
        else:
            lookups.append(user_lookup(body, value, at))
    at = clock()
    lookups += [
        UserLookup(value, None, None, at) for _, value in plan[MAX_USERS:] if _ == "username"
    ]
    return states, lookups
