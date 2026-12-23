"""Group memberships and user states for one ``permissions()`` call (M06-2 decisions 11 and 14).

- **Groups read:** those listed at some level (the space grants or a view restriction) but not at
  every level (M06-1 decision 8), at most 50 in sorted order. A group not read, or whose name is
  never requested (empty, ``.`` or ``..``), has no listing (``membership_unknown``).
- **Members:** ``GET group/{name}/member``, paged by ``start``/``limit`` (200), to at most 10,000
  members or 50 pages. A listing cut short, or holding a member without a ``userKey``, is passed
  incomplete. A 401, 403, 404 or 410 raises ``PermissionUnknown`` (the client).
- **User states:** asked through ``PermissionReads.user_states`` for the users listed at any level
  and the members read, at most 2,000 keys in sorted order; every other user has no state
  (``user_state_unknown``). That is narrowing, never a raise and never a default state.

Each read is taken with the clock read before it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Protocol

from brain.connectors.confluence.access_model import (
    Grants,
    Membership,
    NoRestriction,
    UserState,
    unknown,
)
from brain.connectors.confluence.client import Client, Unrequestable
from brain.connectors.confluence.paging_policy import PageRefused, offset_page
from brain.core.connector_api import RateLimited, Source

Clock = Callable[[], datetime]
MAX_GROUPS = 50
MAX_MEMBERS = 10_000
MAX_MEMBER_PAGES = 50
MEMBER_PAGE = 200
MAX_USERS = 2_000


class StateReads(Protocol):
    def user_states(
        self, source: Source, user_keys: Sequence[str]
    ) -> Awaitable[Sequence[object]]: ...


async def guarded[T](call: Awaitable[T]) -> T:
    """A ``PermissionReads`` call. A ``RateLimited`` passes: it is a limit of the source as a
    whole (M06-9). Whatever else it raises (``ItemGone`` and ``ItemDenied`` included, which only
    the item's own read may give) is ``PermissionUnknown``, with no cause or context."""
    failed = False
    try:
        return await call
    except RateLimited:
        raise
    except Exception:
        failed = True
    assert failed
    raise unknown("a Confluence permission read failed")


def levels(space: Grants, restrictions: Sequence[Grants | NoRestriction]) -> list[Grants]:
    return [space, *(r for r in restrictions if type(r) is Grants)]


def unsound_groups(listed: Sequence[Grants]) -> list[str]:
    """Groups listed at some level but not at every level, sorted."""
    sets = [set(level.groups) for level in listed]
    return sorted(set.union(*sets) - set.intersection(*sets))


def _members(entries: tuple[object, ...]) -> tuple[list[str], bool]:
    keys: list[str] = []
    complete = True
    for entry in entries:
        key = entry.get("userKey") if type(entry) is dict else None
        if type(key) is str and key:
            keys.append(key)
        else:
            complete = False
    return keys, complete


async def _membership(client: Client, group: str, at: datetime) -> Membership:
    members: list[str] = []
    whole = True
    start = 0
    for _ in range(MAX_MEMBER_PAGES):
        query = (("start", str(start)), ("limit", str(MEMBER_PAGE)))
        body = await client.get(("group", group, "member"), query)
        refused = False
        try:
            page = offset_page(body, start)
        except PageRefused:
            refused = True
        if refused:
            raise unknown("a Confluence group member page is not consistent")
        keys, complete = _members(page.entries)
        members.extend(keys)
        whole = whole and complete
        if page.last:
            return Membership(group, tuple(members), whole, at)
        if page.next_start >= MAX_MEMBERS:
            break
        start = page.next_start
    return Membership(group, tuple(members), False, at)


async def memberships(client: Client, listed: Sequence[Grants], clock: Clock) -> list[Membership]:
    found = []
    for group in unsound_groups(listed)[:MAX_GROUPS]:
        try:
            client.url(("group", group, "member"))
        except Unrequestable:
            continue
        at = clock()
        found.append(await _membership(client, group, at))
    return found


def user_keys(listed: Sequence[Grants], found: Sequence[Membership]) -> list[str]:
    """Every user key listed at a level or read as a member, sorted."""
    keys = {user.key for level in listed for user in level.users if user.key}
    keys |= {key for listing in found for key in listing.members}
    return sorted(key for key in keys if type(key) is str)


async def states(reads: StateReads, source: Source, keys: Sequence[str]) -> tuple[UserState, ...]:
    """States of the first 2,000 ``keys`` in sorted order; a state of a key not asked is left
    out, anything that is not a :class:`UserState` raises ``PermissionUnknown``."""
    asked = sorted(set(keys))[:MAX_USERS]
    if not asked:
        return ()
    wanted = set(asked)
    given = await guarded(reads.user_states(source, tuple(asked)))
    if type(given) is not tuple and type(given) is not list:
        raise unknown("the Confluence user states are not a sequence")
    found = []
    for state in given:
        if type(state) is not UserState:
            raise unknown("a Confluence user state has the wrong type")
        if state.key in wanted:
            found.append(state)
    return tuple(found)
