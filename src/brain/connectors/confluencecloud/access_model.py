"""The input of the Confluence Cloud permission mapping: one item's access as plain values (M06-14).

Construction checks nothing; :mod:`access_check` checks every field when the mapping runs, with
exact types and exact times. Every value carries ids and words the source gave, never a name or an
e-mail address. ``None`` always means "not read" or "not said", never "empty". ``repr`` and ``str``
of every value show counts only.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from brain.core.connector_api import PermissionUnknown

CONTENT_TYPES = ("page", "blogpost")
ANCESTOR_TYPES = ("page", "folder", "whiteboard", "database")  # an `embed` cannot be read
RESTRICTION_STATES = ("OPEN", "EDIT_RESTRICTED", "VIEW_RESTRICTED")
PRE_ROLES = "PRE_ROLES"
ROLES = "ROLES"
# The permission of a role that lets its holder view the space, and the access class of all
# licensed users, as the vendor's REST API version 2 writes them. Every other word counts for
# nothing.
VIEW_PERMISSION = "read/space"
LICENSED_CLASS = "all-licensed-users"
USER = "user"
GROUP = "group"
ACCESS_CLASS = "access_class"
ROLE = "role"


def _count(value: object) -> str:
    """The length of a tuple or list for a ``repr``, ``?`` for anything else (never raises)."""
    return str(len(value)) if type(value) is tuple or type(value) is list else "?"


@dataclass(frozen=True, repr=False)
class Holder:
    """Whom an entry names: ``kind`` (``user``, ``group``, ``access_class``, ``role`` or a word
    of the source's) and the id (None when the source gave none)."""

    kind: str
    id: str | None

    def __repr__(self) -> str:
        return "<Holder>"


@dataclass(frozen=True, repr=False)
class SpaceEntry:
    """One entry of the space permissions (before roles): who may do which operation on what."""

    holder: Holder
    operation: str
    target: str

    def __repr__(self) -> str:
        return "<SpaceEntry>"


@dataclass(frozen=True, repr=False)
class RoleAssignment:
    """One role assignment of the space."""

    holder: Holder
    role_id: str

    def __repr__(self) -> str:
        return "<RoleAssignment>"


@dataclass(frozen=True, repr=False)
class Role:
    """One space role and the permissions it is made of."""

    id: str
    permissions: Sequence[str]

    def __repr__(self) -> str:
        return "<Role>"


@dataclass(frozen=True, repr=False)
class Listing[T]:
    """What was read of one list: its entries and whether it was read to its end."""

    entries: Sequence[T]
    complete: bool

    def __repr__(self) -> str:
        return f"<Listing {_count(self.entries)} entries>"


@dataclass(frozen=True, repr=False)
class Space:
    """The space of the item: its type and status, the site's role mode (None: no answer) and the
    lists of the system that mode names (None: not read)."""

    type: str
    status: str
    mode: str | None
    read_at: datetime
    permissions: Listing[SpaceEntry] | None = None
    assignments: Listing[RoleAssignment] | None = None
    roles: Listing[Role] | None = None

    def __repr__(self) -> str:
        return "<Space>"


@dataclass(frozen=True, repr=False)
class Node:
    """A folder, whiteboard, database or page: its own restriction state (None: unknown) and, when
    it is ``VIEW_RESTRICTED``, whom its ``read`` entries name (None: not read)."""

    id: str
    type: str
    state: str | None
    read_at: datetime
    readers: Listing[Holder] | None = None

    def __repr__(self) -> str:
        return "<Node>"


@dataclass(frozen=True, repr=False)
class Membership:
    """The members (``accountId``) of one group, by group id."""

    group: str
    members: Sequence[str]
    complete: bool
    read_at: datetime

    def __repr__(self) -> str:
        return f"<Membership {_count(self.members)} members>"


@dataclass(frozen=True, repr=False)
class Account:
    """What one answer of the source says about an account; None where it says nothing. An account
    may appear more than once (the user lookup and member lists say different things): what
    narrows wins."""

    id: str
    status: str | None
    type: str | None
    guest: bool | None
    read_at: datetime

    def __repr__(self) -> str:
        return "<Account>"


@dataclass(frozen=True, repr=False)
class AccessInput:
    """Everything the mapping needs for one item.

    ``content`` is the page or blog post: the item itself, or what holds the attachment.
    ``ancestors`` are what stands above it, top first, and ``reaches_top`` says that the list was
    read up to the top. ``attachment_status`` is set for an attachment only. ``content_status`` is
    the status of the page or blog post. All three are keyword-only without a default."""

    instance: str
    space: Space
    content: Node
    content_status: str = field(kw_only=True)
    ancestors: Sequence[Node] = field(kw_only=True)
    reaches_top: bool = field(kw_only=True)
    attachment_status: str | None = None
    memberships: Sequence[Membership] = ()
    accounts: Sequence[Account] = ()

    def __repr__(self) -> str:
        return f"<AccessInput {_count(self.ancestors)} ancestors>"


def unknown(message: str) -> PermissionUnknown:
    """A :class:`PermissionUnknown` with ``message``, which is always fixed text."""
    return PermissionUnknown(message)
