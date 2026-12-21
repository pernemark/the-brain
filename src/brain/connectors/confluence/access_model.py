"""The input of the Confluence permission mapping: what M06-2 reads, as plain values (M06-1).

Construction checks nothing; :func:`checked` checks every field when the mapping runs, with exact
types ("Connector items" rule 13: ``type(x) is str``, ``is bool``, ``tuple`` or ``list``
containers, never an ABC or a subclass) and exact times (rule 14: exactly ``datetime`` whose
``tzinfo`` is exactly ``timezone`` or ``ZoneInfo``, aware, not in the future). Anything that does
not fit raises :class:`PermissionUnknown` with fixed text and no chained exception, never
``TypeError``, ``ValueError`` or evidence.

Group names in the model are already folded (``principal_policy.fold_group_name``); a name that
is not raises. A node's ``restriction`` is its view (``read``) restriction: a :class:`Grants`
listing, :data:`NO_RESTRICTION` when the source states there is none, or None when its state is
unknown (the mapping raises). ``repr`` and ``str`` of every value show counts only.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from brain.core.connector_api import PermissionUnknown

CONTENT_TYPES = ("page", "blogpost", "attachment", "comment")
CONTAINER_TYPES = ("page", "blogpost")
_DAY = timedelta(days=1)


def _count(value: object) -> str:
    """The length of a tuple or list for a ``repr``, ``?`` for anything else (never raises)."""
    return str(len(value)) if type(value) is tuple or type(value) is list else "?"


@dataclass(frozen=True, repr=False)
class UserGrant:
    """A user listed at a level: its ``userKey`` (None when the source gave none) and state."""

    key: str | None
    active: bool | None = None

    def __repr__(self) -> str:
        return "<UserGrant>"


@dataclass(frozen=True, repr=False)
class Grants:
    """One level's listing: users, folded group names, whether the listing is complete, and how
    many entries of an unknown type the source listed (ignored: they only narrow)."""

    users: Sequence[UserGrant]
    groups: Sequence[str]
    complete: bool
    unknown_entries: int = 0

    def __repr__(self) -> str:
        return f"<Grants {_count(self.users)} users {_count(self.groups)} groups>"


@dataclass(frozen=True, repr=False)
class NoRestriction:
    """The source states that a node has no view restriction."""

    def __repr__(self) -> str:
        return "<NoRestriction>"


NO_RESTRICTION = NoRestriction()


@dataclass(frozen=True, repr=False)
class Node:
    """A content node: the item, its container (attachment or comment) or an ancestor."""

    id: str
    type: str
    status: str
    space_key: str
    restriction: Grants | NoRestriction | None
    read_at: datetime

    def __repr__(self) -> str:
        return "<Node>"


@dataclass(frozen=True, repr=False)
class Space:
    """A space: its view grants (``VIEWSPACE``) and whether it grants view to anonymous."""

    key: str
    status: str
    grants: Grants
    anonymous: bool
    read_at: datetime

    def __repr__(self) -> str:
        return "<Space>"


@dataclass(frozen=True, repr=False)
class SiteAnonymous:
    """The site-wide anonymous access setting: True, False, or None when unknown."""

    enabled: bool | None
    read_at: datetime

    def __repr__(self) -> str:
        return "<SiteAnonymous>"


@dataclass(frozen=True, repr=False)
class Membership:
    """The members (``userKey``) of one folded group as the source reports them."""

    group: str
    members: Sequence[str]
    complete: bool
    read_at: datetime

    def __repr__(self) -> str:
        return f"<Membership {_count(self.members)} members>"


@dataclass(frozen=True, repr=False)
class UserState:
    """Whether the user with this ``userKey`` is active, as read at ``read_at``."""

    key: str
    active: bool
    read_at: datetime

    def __repr__(self) -> str:
        return "<UserState>"


@dataclass(frozen=True, repr=False)
class AccessInput:
    """Everything the mapping needs for one item. ``ancestors`` are root first; ``container`` is
    the page or blog post of an attachment or comment (whose ancestors are the container's).

    ``ancestors`` is keyword-only and has no default: an omitted chain would widen access, so
    every caller states it, ``()`` for a root page or a blog post."""

    instance: str
    space: Space
    site: SiteAnonymous
    content: Node
    container: Node | None = None
    ancestors: Sequence[Node] = field(kw_only=True)
    memberships: Sequence[Membership] = ()
    user_states: Sequence[UserState] = ()

    def __repr__(self) -> str:
        return f"<AccessInput {_count(self.ancestors)} ancestors>"


def unknown(message: str) -> PermissionUnknown:
    """A :class:`PermissionUnknown` with ``message``, which is always fixed text."""
    return PermissionUnknown(message)


def text(value: object) -> str:
    if type(value) is not str:
        raise unknown("a text field of the permission input is not exactly a string")
    return value


def flag(value: object) -> bool:
    if type(value) is not bool:
        raise unknown("a flag of the permission input is not exactly a bool")
    return value


def optional_flag(value: object) -> bool | None:
    return None if value is None else flag(value)


def items(value: object) -> tuple[object, ...]:
    if type(value) is not tuple and type(value) is not list:
        raise unknown("a collection of the permission input is not exactly a tuple or list")
    return tuple(value)


def folded(value: object) -> str:
    name = text(value)
    if name.lower() != name:
        raise unknown("a group name of the permission input is not folded")
    return name


def of_type[T](value: object, cls: type[T]) -> T:
    if type(value) is not cls:
        raise unknown("a value of the permission input has the wrong type")
    return value


def utc_time(value: object) -> datetime:
    """A new stdlib UTC datetime for an exact, aware, past ``value``."""
    if type(value) is not datetime:
        raise unknown("a read time of the permission input is not exactly a datetime")
    zone = value.tzinfo
    if type(zone) is not timezone and type(zone) is not ZoneInfo:
        raise unknown("a read time of the permission input is naive or has a foreign time zone")
    offset = value.utcoffset()
    if type(offset) is not timedelta or abs(offset) >= _DAY:
        raise unknown("a read time of the permission input has no valid offset")
    moment = value.replace(tzinfo=None) - offset
    result = datetime(
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second,
        moment.microsecond,
        tzinfo=UTC,
    )
    if result > datetime.now(UTC):
        raise unknown("a read time of the permission input is in the future")
    return result
