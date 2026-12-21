"""The ``github`` principal shapes and the host check (``docs/work/M05-1.md`` decisions 1 and 2).

The contract for the deployment's mapping provider, which gives callers their ``github:``
principals: it must produce exactly these strings, from current GitHub membership.

- ``github:user/<host>/<user_id>``: one account;
- ``github:team/<host>/<team_id>``: the members of one team;
- ``github:org-members/<host>/<org_id>``: the members of one organisation;
- ``github:instance-users/<host>``: every signed-in user of a host whose public repositories are
  not readable anonymously.

``<host>`` is the configured web host, already canonical: lower-case ASCII letters, digits, ``-``
and ``.``, at least two labels of 1 to 63 characters that neither start nor end with ``-``, no
empty label, no trailing dot, no port, at most 200 characters in all; an internationalised name is
given in its ``xn--`` form. ``<user_id>``, ``<team_id>`` and ``<org_id>`` are GitHub's numeric ids
in decimal, no sign, no leading zero, 1 to 2^63 - 1. Logins, team names and slugs can be renamed
and reused, so they never enter a principal. Nothing here repairs a value: a host that is not
canonical, or an id that is not exactly a positive ``int`` in range, is refused, never converted.
"""

from __future__ import annotations

import re

from brain.connectors.github import unknown_policy as fail

CONNECTOR_TYPE = "github"
NAMESPACE = "github"
USER_KIND = "user"
TEAM_KIND = "team"
ORG_MEMBERS_KIND = "org-members"
INSTANCE_USERS_KIND = "instance-users"
KINDS = frozenset({USER_KIND, TEAM_KIND, ORG_MEMBERS_KIND, INSTANCE_USERS_KIND})

MAX_HOST_LENGTH = 200
MAX_ID = 2**63 - 1
# Literal ASCII classes: `re` never lets a non-ASCII letter or digit match `[a-z0-9]`.
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})+")


def valid_host(value: object) -> bool:
    """True when ``value`` is exactly a ``str`` holding a canonical host name (module docstring)."""
    if type(value) is not str or not 1 <= len(value) <= MAX_HOST_LENGTH:
        return False
    return _HOST.fullmatch(value) is not None


def valid_id(value: object) -> bool:
    """True when ``value`` is exactly an ``int`` (never a ``bool``) from 1 to 2^63 - 1."""
    return type(value) is int and 1 <= value <= MAX_ID


def checked_host(host: object) -> str:
    """``host`` when it is canonical; :class:`PermissionUnknown` otherwise."""
    if type(host) is not str or not valid_host(host):
        raise fail.unknown(fail.HOST)
    return host


def checked_id(value: object) -> int:
    """``value`` when it is a valid id; :class:`PermissionUnknown` otherwise."""
    if type(value) is not int or not valid_id(value):
        raise fail.unknown(fail.ID)
    return value


def user_principal(host: object, user_id: object) -> str:
    """``github:user/<host>/<user_id>``; :class:`PermissionUnknown` for an invalid host or id."""
    return f"{NAMESPACE}:{USER_KIND}/{checked_host(host)}/{checked_id(user_id)}"


def team_principal(host: object, team_id: object) -> str:
    """``github:team/<host>/<team_id>``; :class:`PermissionUnknown` for an invalid host or id."""
    return f"{NAMESPACE}:{TEAM_KIND}/{checked_host(host)}/{checked_id(team_id)}"


def org_members_principal(host: object, org_id: object) -> str:
    """``github:org-members/<host>/<org_id>``; :class:`PermissionUnknown` when invalid."""
    return f"{NAMESPACE}:{ORG_MEMBERS_KIND}/{checked_host(host)}/{checked_id(org_id)}"


def instance_users_principal(host: object) -> str:
    """``github:instance-users/<host>``; :class:`PermissionUnknown` for an invalid host."""
    return f"{NAMESPACE}:{INSTANCE_USERS_KIND}/{checked_host(host)}"
