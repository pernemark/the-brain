"""Group members and account states for one ``permissions()`` call (M06-15 decision 9).

- **Groups:** those named at some level and not at every level, at most 20 in sorted order; a
  group not read has no listing, which narrows. ``membersByGroupId``, paged by ``start``, to at
  most 10,000 members; a listing cut short is passed incomplete. A group id that is never
  requested has no listing.
- **Accounts:** the state of at most 1,000 accounts (named at a level or read as a member),
  through ``users-bulk``; every other account has none, which narrows.

Each read is taken with the clock read before it.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.connectors.confluencecloud.access_model import Account, Membership
from brain.connectors.confluencecloud.client import Client, Clock, Unrequestable
from brain.connectors.confluencecloud.items_policy import requestable
from brain.connectors.confluencecloud.member_policy import parse_group_members, parse_users
from brain.connectors.confluencecloud.shape_policy import results

MAX_GROUPS = 20
MAX_MEMBERS = 10_000
MAX_MEMBER_PAGES = 50
MEMBER_PAGE = 200
MAX_ACCOUNTS = 1000
BULK = 250


async def _members(client: Client, group: str, clock: Clock) -> tuple[Membership, list[Account]]:
    at = clock()
    accounts: list[Account] = []
    start = 0
    for _ in range(MAX_MEMBER_PAGES):
        query = (
            ("start", str(start)),
            ("limit", str(MEMBER_PAGE)),
            ("expand", "isExternalCollaborator"),
        )
        body = await client.get("v1", ("group", group, "membersByGroupId"), query)
        page = parse_group_members(body, at)
        count = len(results(body)[0])
        accounts.extend(page.entries)
        if not page.more:
            return Membership(group, tuple(a.id for a in accounts), True, at), accounts
        if not count:
            raise client.fail("malformed")
        start += count
        if start >= MAX_MEMBERS:
            break
    return Membership(group, tuple(a.id for a in accounts), False, at), accounts


async def memberships(
    client: Client, groups: Sequence[str], clock: Clock
) -> tuple[list[Membership], list[Account]]:
    """The listings of the first 20 ``groups``, and what they say about the members."""
    found: list[Membership] = []
    said: list[Account] = []
    for group in groups[:MAX_GROUPS]:
        if not requestable(group):
            continue
        try:
            listing, accounts = await _members(client, group, clock)
        except Unrequestable:
            continue
        found.append(listing)
        said.extend(accounts)
    return found, said


async def account_states(client: Client, ids: Sequence[str], clock: Clock) -> list[Account]:
    """What ``users-bulk`` says about the first 1,000 of ``ids`` in sorted order."""
    asked = sorted(set(ids) - {""})[:MAX_ACCOUNTS]
    found: list[Account] = []
    for start in range(0, len(asked), BULK):
        chunk = asked[start : start + BULK]
        at = clock()
        body = await client.post(("users-bulk",), {"accountIds": chunk})
        wanted = set(chunk)
        found.extend(a for a in parse_users(body, at) if a.id in wanted)
    return found
