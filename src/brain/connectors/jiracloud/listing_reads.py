"""The listings of one ``permissions()`` call (M06-12 decision 8): the members of a security
level, group memberships and account states.

- **Level members:** ``GET issuesecurityschemes/{id}/members`` for one level, read to its end; a
  list of more than 5,000 entries is unknown.
- **Memberships:** at most 20 groups in sorted order, each read with ``GET group/member`` by
  ``groupId`` (``includeInactiveUsers=false``, ``maxResults`` 50) to at most 5,000 members. A
  listing cut short, or holding a member without an account id, is incomplete. A group not read has
  no listing (``membership_unknown``).
- **Users:** at most 1,000 reads of ``GET user?accountId=``. An account not read, or an answer for
  another account, gives no state: the account is not named.

A page advances by the entries it gave. Each read is taken with the clock read before it. A value
that is never requested (empty, ``.`` or ``..``) is not read.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime

from brain.connectors.jiracloud.access_model import (
    Grants,
    Holder,
    Membership,
    SecurityLevel,
    UserRef,
    UserState,
)
from brain.connectors.jiracloud.client import Client, Query
from brain.connectors.jiracloud.items_policy import requestable
from brain.connectors.jiracloud.paging_policy import Page, PageRefused, offset_page
from brain.connectors.jiracloud.payload_policy import parse_group_members, parse_level_members
from brain.connectors.jiracloud.reads_policy import user_state
from brain.connectors.jiracloud.value_check import unknown

Clock = Callable[[], datetime]
EXPAND = "user,group,projectRole,field,all"
MAX_LEVEL_MEMBERS = 5_000
LEVEL_PAGE = 100
MAX_GROUPS = 20
MAX_MEMBERS = 5_000
MEMBER_PAGE = 50
MAX_USERS = 1_000


async def _page(client: Client, parts: tuple[str, ...], query: Query, start: int) -> Page:
    body = await client.get(parts, (*query, ("startAt", str(start))))
    refused = False
    try:
        return offset_page(body, start, "values")
    except PageRefused:
        refused = True
    assert refused
    raise unknown("a Jira listing page is not consistent")


async def level_members(client: Client, scheme: str, level: str, clock: Clock) -> SecurityLevel:
    at = clock()
    query: Query = (
        ("issueSecurityLevelId", level),
        ("expand", EXPAND),
        ("maxResults", str(LEVEL_PAGE)),
    )
    holders: list[Holder] = []
    start = 0
    while True:
        page = await _page(client, ("issuesecurityschemes", scheme, "members"), query, start)
        holders.extend(parse_level_members({"values": list(page.entries)}, level))
        if page.next_start > MAX_LEVEL_MEMBERS or (
            not page.last and page.next_start >= MAX_LEVEL_MEMBERS
        ):
            raise unknown("a Jira security level has more than 5,000 member entries")
        if page.last:
            return SecurityLevel(level, Grants(tuple(holders), True, at))
        start = page.next_start


async def _membership(client: Client, group: str, at: datetime) -> tuple[Membership, list[UserRef]]:
    query: Query = (
        ("groupId", group),
        ("includeInactiveUsers", "false"),
        ("maxResults", str(MEMBER_PAGE)),
    )
    members: list[str] = []
    accounts: list[UserRef] = []
    whole = True
    start = 0
    while True:
        page = await _page(client, ("group", "member"), query, start)
        for account in parse_group_members({"values": list(page.entries)}):
            if account.value:
                members.append(account.value)
                accounts.append(account)
            else:
                whole = False
        if page.last:
            return Membership(group, tuple(members), whole, at), accounts
        if page.next_start >= MAX_MEMBERS:
            return Membership(group, tuple(members), False, at), accounts
        start = page.next_start


def _listed_states(accounts: Iterable[tuple[UserRef, datetime]]) -> dict[str, UserState]:
    """One state for each account the member listings describe; two that differ are unknown."""
    states: dict[str, UserState] = {}
    for account, at in accounts:
        assert account.value is not None
        state = UserState(account.value, account.active, account.account_type, at)
        earlier = states.get(account.value)
        if earlier is None:
            states[account.value] = state
        elif (earlier.active, earlier.account_type) != (state.active, state.account_type):
            states[account.value] = UserState(account.value, None, None, at)
    return states


async def memberships(
    client: Client, groups: Sequence[str], clock: Clock
) -> tuple[list[Membership], dict[str, UserState]]:
    """The listings of ``groups`` and the states they give of their members."""
    found: list[Membership] = []
    described: list[tuple[UserRef, datetime]] = []
    for group in sorted(groups)[:MAX_GROUPS]:
        if not requestable(group):
            continue
        at = clock()
        listing, accounts = await _membership(client, group, at)
        found.append(listing)
        described.extend((account, at) for account in accounts)
    return found, _listed_states(described)


async def users(client: Client, accounts: Sequence[str], clock: Clock) -> list[UserState]:
    """The states of ``accounts``, read within the bound of 1,000 reads."""
    states: list[UserState] = []
    for account in [a for a in sorted(set(accounts)) if requestable(a)][:MAX_USERS]:
        at = clock()
        body = await client.get(("user",), (("accountId", account),))
        state = user_state(body, account, at)
        if state is not None:
            states.append(state)
    return states
