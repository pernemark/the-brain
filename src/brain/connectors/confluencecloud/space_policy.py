"""Parsers of the space shapes of the Confluence Cloud REST API version 2 (M06-14). Pure: no I/O.

From the vendor's public reference: "Get space role mode" (``mode``), "Get space permissions
assignments" (``principal.type`` and ``id``, ``operation.key`` and ``targetType``), "Get space role
assignments" (``principal.principalType`` ``USER``, ``GROUP`` or ``ACCESS_CLASS`` with
``principalId``, and ``roleId``) and "Get available space roles" (``id``, ``spacePermissions``).

A principal of a type that is not listed, or without an id, is kept as a holder that names nobody.
"""

from __future__ import annotations

from types import MappingProxyType

from brain.connectors.confluencecloud.access_model import (
    ACCESS_CLASS,
    GROUP,
    ROLE,
    USER,
    Holder,
    Role,
    RoleAssignment,
    SpaceEntry,
)
from brain.connectors.confluencecloud.shape_policy import (
    Page,
    cursor_page,
    obj,
    optional_string,
    string,
    strings,
)

_PERMISSION_KINDS = MappingProxyType({"user": USER, "group": GROUP, "role": ROLE})
_ASSIGNMENT_KINDS = MappingProxyType({"USER": USER, "GROUP": GROUP, "ACCESS_CLASS": ACCESS_CLASS})
_OTHER = "other"


def parse_role_mode(payload: object) -> str:
    """The site's role mode word. A word the mapping does not know makes it raise there."""
    return string(obj(payload).get("mode"))


def _holder(kinds: MappingProxyType[str, str], kind: object, ident: object) -> Holder:
    known = kinds.get(kind, _OTHER) if type(kind) is str else _OTHER
    return Holder(known, optional_string(ident))


def parse_space_permissions(payload: object) -> Page[SpaceEntry]:
    entries, more = cursor_page(payload)
    found = []
    for entry in entries:
        principal, operation = obj(entry.get("principal")), obj(entry.get("operation"))
        holder = _holder(_PERMISSION_KINDS, principal.get("type"), principal.get("id"))
        found.append(
            SpaceEntry(holder, string(operation.get("key")), string(operation.get("targetType")))
        )
    return Page(tuple(found), more)


def parse_role_assignments(payload: object) -> Page[RoleAssignment]:
    entries, more = cursor_page(payload)
    found = []
    for entry in entries:
        principal = obj(entry.get("principal"))
        holder = _holder(
            _ASSIGNMENT_KINDS, principal.get("principalType"), principal.get("principalId")
        )
        found.append(RoleAssignment(holder, string(entry.get("roleId"))))
    return Page(tuple(found), more)


def parse_roles(payload: object) -> Page[Role]:
    entries, more = cursor_page(payload)
    found = tuple(
        Role(string(entry.get("id")), strings(entry.get("spacePermissions"))) for entry in entries
    )
    return Page(found, more)
