"""Builders of synthetic Confluence Cloud permission inputs for the M06-14 tests.

Synthetic: every id, group and account is invented and hosts are under ``.test`` (RFC 6761);
shapes follow the vendor's public REST reference. No real site, account, company or person appears.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote_to_bytes

from brain.connectors.confluencecloud import (
    AccessInput,
    AccessResult,
    Account,
    Holder,
    Listing,
    Membership,
    Node,
    Role,
    RoleAssignment,
    Space,
    SpaceEntry,
    map_access,
)

INSTANCE = "site.example.test%2Fwiki"
NOW = datetime.now(UTC) - timedelta(minutes=5)
VIEWER = "role-viewer"
EDITOR_ONLY = "role-pages-only"


def user_id(account: str) -> str:
    return f"confluencecloud:user/{INSTANCE}/{account}"


def group_id(group: str) -> str:
    return f"confluencecloud:group/{INSTANCE}/{group}"


LICENSED = f"confluencecloud:licensed/{INSTANCE}"


def decode(escaped: str) -> str:
    """Percent-decoding of an escaped id part (UTF-8 with ``surrogatepass``)."""
    raw = unquote_to_bytes(escaped.encode("utf-8", "surrogatepass"))
    return raw.decode("utf-8", "surrogatepass")


def holders(
    users: Iterable[str] = (), groups: Iterable[str] = (), licensed: bool = False
) -> list[Holder]:
    found = [Holder("user", u) for u in users] + [Holder("group", g) for g in groups]
    if licensed:
        found.append(Holder("access_class", "all-licensed-users"))
    return found


def roles(*extra: Role) -> Listing[Role]:
    base = (
        Role(VIEWER, ("read/space", "create/page")),
        Role(EDITOR_ONLY, ("read/page", "administer/space", "read/space/extra")),
    )
    return Listing((*base, *extra), True)


def space(
    users: Iterable[str] = (),
    groups: Iterable[str] = (),
    *,
    licensed: bool = False,
    mode: str | None = "PRE_ROLES",
    complete: bool = True,
    status: str = "current",
    kind: str = "global",
    read_at: datetime = NOW,
) -> Space:
    """The space giving view to these holders, in the system ``mode`` names (``licensed`` only
    exists with roles)."""
    given = holders(users, groups, licensed)
    if mode == "ROLES":
        assignments = Listing([RoleAssignment(h, VIEWER) for h in given], complete)
        return Space(kind, status, mode, read_at, assignments=assignments, roles=roles())
    entries = [SpaceEntry(h, "read", "space") for h in given]
    return Space(kind, status, mode, read_at, permissions=Listing(entries, complete))


def node(
    ident: str,
    *,
    users: Iterable[str] | None = None,
    groups: Iterable[str] | None = None,
    kind: str = "page",
    state: str | None = None,
    complete: bool = True,
    read_at: datetime = NOW,
) -> Node:
    """A node: open unless ``users`` or ``groups`` is given (then ``VIEW_RESTRICTED``)."""
    if users is None and groups is None:
        return Node(ident, kind, state or "OPEN", read_at)
    readers = Listing(holders(users or (), groups or ()), complete)
    return Node(ident, kind, state or "VIEW_RESTRICTED", read_at, readers)


def account(
    ident: str,
    *,
    status: str | None = "active",
    kind: str | None = "atlassian",
    guest: bool | None = False,
    read_at: datetime = NOW,
) -> Account:
    return Account(ident, status, kind, guest, read_at)


def members(group: str, *people: str, complete: bool = True, read_at: datetime = NOW) -> Membership:
    return Membership(group, people, complete, read_at)


def access(
    content: Node | None = None,
    *,
    space_value: Space | None = None,
    above: Sequence[Node] = (),
    reaches_top: bool = True,
    status: str = "current",
    attachment_status: str | None = None,
    memberships: Sequence[Membership] = (),
    accounts: Sequence[Account] = (),
    instance: str = INSTANCE,
) -> AccessInput:
    return AccessInput(
        instance,
        space_value if space_value is not None else space(groups=("g-all",)),
        content if content is not None else node("p1"),
        content_status=status,
        ancestors=above,
        reaches_top=reaches_top,
        attachment_status=attachment_status,
        memberships=memberships,
        accounts=accounts,
    )


def run(value: AccessInput) -> AccessResult:
    return map_access(value)


def emitted(value: AccessInput) -> set[str]:
    return set(map_access(value).evidence.principal_strings())
