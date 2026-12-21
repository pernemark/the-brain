"""Builders of synthetic Confluence permission inputs for the M06-1 tests.

Synthetic: every name, key and host is invented (hosts under ``example.org``, RFC 2606); shapes
follow the public Confluence Data Center REST documentation. No real installation, company,
person or Atlassian host appears.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote_to_bytes

from brain.connectors.confluence import (
    NO_RESTRICTION,
    AccessInput,
    Grants,
    Membership,
    Node,
    NoRestriction,
    SiteAnonymous,
    Space,
    UserGrant,
    UserState,
)

INSTANCE = "wiki.example.org"
SPACE_KEY = "SYN"
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def at(minutes: int) -> datetime:
    """A synthetic read time ``minutes`` after T0 (always in the past)."""
    return T0 + timedelta(minutes=minutes)


def user(key: str | None, active: bool | None = True) -> UserGrant:
    return UserGrant(key, active)


def grants(
    users: Iterable[UserGrant | str] = (),
    groups: Iterable[str] = (),
    *,
    complete: bool = True,
    unknown_entries: int = 0,
) -> Grants:
    listed = tuple(UserGrant(u, True) if type(u) is str else u for u in users)
    return Grants(listed, tuple(groups), complete, unknown_entries)  # type: ignore[arg-type]


def node(
    ident: str,
    restriction: Grants | NoRestriction | None = NO_RESTRICTION,
    *,
    kind: str = "page",
    status: str = "current",
    space_key: str = SPACE_KEY,
    read_at: datetime | None = None,
) -> Node:
    return Node(ident, kind, status, space_key, restriction, read_at or at(10))


def space(
    space_grants: Grants | None = None,
    *,
    anonymous: bool = False,
    status: str = "current",
    key: str = SPACE_KEY,
    read_at: datetime | None = None,
) -> Space:
    given = space_grants if space_grants is not None else grants(groups=["staff"])
    return Space(key, status, given, anonymous, read_at or at(10))


def site(enabled: bool | None = False, read_at: datetime | None = None) -> SiteAnonymous:
    return SiteAnonymous(enabled, read_at or at(10))


def membership(
    group: str, members: Iterable[str], *, complete: bool = True, read_at: datetime | None = None
) -> Membership:
    return Membership(group, tuple(members), complete, read_at or at(10))


def state(key: str, active: bool = True, read_at: datetime | None = None) -> UserState:
    return UserState(key, active, read_at or at(10))


def access(
    content: Node | None = None,
    *,
    space_value: Space | None = None,
    site_value: SiteAnonymous | None = None,
    container: Node | None = None,
    ancestors: Iterable[Node] = (),
    memberships: Iterable[Membership] = (),
    user_states: Iterable[UserState] = (),
    instance: str = INSTANCE,
) -> AccessInput:
    return AccessInput(
        instance=instance,
        space=space_value or space(),
        site=site_value or site(),
        content=content or node("100"),
        container=container,
        ancestors=tuple(ancestors),
        memberships=tuple(memberships),
        user_states=tuple(user_states),
    )


def group_id(name: str, instance: str = INSTANCE) -> str:
    return f"confluence:group/{instance}/{name}"


def user_id(key: str, instance: str = INSTANCE) -> str:
    return f"confluence:user/{instance}/{key}"


def decode(escaped: str) -> str:
    """Percent-decoding of an escaped id part (UTF-8 with ``surrogatepass``)."""
    raw = unquote_to_bytes(escaped.encode("utf-8", "surrogatepass"))
    return raw.decode("utf-8", "surrogatepass")
