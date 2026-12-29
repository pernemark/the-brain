"""Parsers of group members and users (M06-14). Pure: no I/O.

From the vendor's public reference:

- "Get group members" (REST API version 1, ``membersByGroupId``): ``results`` of users with
  ``accountId``, ``accountType`` and the guest flags ``isGuest`` and the deprecated
  ``isExternalCollaborator`` and ``externalCollaborator``; paged by ``start`` and ``limit``. It
  gives **no account status**.
- "Create bulk user lookup using ids" (version 2, ``users-bulk``): ``accountId``,
  ``accountStatus``, ``accountType`` and ``isExternalCollaborator``.

An account is a guest when any flag says so, is no guest only when at least one is given and every
one given is exactly ``false``, and is unknown otherwise. Names and e-mail addresses are not read.
"""

from __future__ import annotations

from datetime import datetime

from brain.connectors.confluencecloud.access_model import Account
from brain.connectors.confluencecloud.shape_policy import (
    Page,
    obj,
    optional_string,
    results,
)

_GUEST_FLAGS = ("isGuest", "isExternalCollaborator", "externalCollaborator")


def _guest(entry: dict[object, object]) -> bool | None:
    said = [entry[key] for key in _GUEST_FLAGS if key in entry]
    if any(value is True for value in said):
        return True
    return False if said and all(value is False for value in said) else None


def _account(entry: dict[object, object], read_at: datetime) -> Account | None:
    ident = optional_string(entry.get("accountId"))
    if ident is None:
        return None  # an entry without an account names nobody
    return Account(
        ident,
        optional_string(entry.get("accountStatus")),
        optional_string(entry.get("accountType")),
        _guest(entry),
        read_at,
    )


def _accounts(entries: list[dict[object, object]], read_at: datetime) -> tuple[Account, ...]:
    found = (_account(entry, read_at) for entry in entries)
    return tuple(account for account in found if account is not None)


def parse_group_members(payload: object, read_at: datetime) -> Page[Account]:
    """One answer of a group's members. The list ends only with an answer that has no ``next``
    link and says that it holds fewer than its ``limit``."""
    entries, links = results(payload)
    answer = obj(payload)
    size, limit = answer.get("size"), answer.get("limit")
    ended = (
        "next" not in links
        and type(size) is int
        and type(limit) is int
        and size == len(entries)
        and size < limit
    )
    return Page(_accounts(entries, read_at), not ended)


def parse_users(payload: object, read_at: datetime) -> tuple[Account, ...]:
    """The accounts of one lookup. An id that is not in the answer stays unknown."""
    entries, _ = results(payload)
    return _accounts(entries, read_at)
