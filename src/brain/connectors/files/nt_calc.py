"""NT evidence (pure; ``docs/work/M04-20.md`` decisions 11 and 12; D5).

The Windows access check of MS-DTYP 2.5.3.2, without privileges, for ``FILE_READ_DATA`` on the
file and ``FILE_TRAVERSE`` on every directory from the share root to the file's parent, over the
nodes of an ``NtItemAccess`` and the operator's ``share_access``. Principals cannot express a
denial, so whatever could deny, or whose subject set depends on the request or on how a session
logs on, makes the whole result unknown (``None``):

- a deny entry that applies to the node and whose mask holds the node's bit;
- an applying entry, allow or deny, whose mask holds ``MAXIMUM_ALLOWED``,
  ``ACCESS_SYSTEM_SECURITY`` or a generic bit (MS-DTYP matches an entry's mask against the mapped
  desired access and never maps generic bits held in an entry, so they never grant);
- an applying entry for a SID in :func:`dependent` (creator, owner rights, principal self,
  restricted code; local, console, dialup, batch, interactive, service, terminal server, remote
  interactive, this or other organization, authentication package or authority);
- a node with no descriptor, or one ``sd_calc`` refuses; ``share_access`` absent.

Entries with ``INHERIT_ONLY`` do not apply to the node and are skipped; inherited entries apply.
The owner's implicit rights grant nothing. Everyone (``S-1-1-0``), Authenticated Users
(``S-1-5-11``) and Network (``S-1-5-2``) are :data:`UNIVERSAL`: every subject reaching the share
over SMB holds all three, so a set that meets them holds all three. A SID is in the result when it
is in every set (the share's, each directory's, the file's) or that set is universal; a universal
SID only when every set is. Principals are ``fs:sid/<host>/<SID>``, never ``public``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from brain.connectors.files import sd_calc

FILE_READ_DATA = 0x0000_0001
FILE_TRAVERSE = 0x0000_0020
ACCESS_SYSTEM_SECURITY = 0x0100_0000
MAXIMUM_ALLOWED = 0x0200_0000
GENERIC_ALL = 0x1000_0000
GENERIC_EXECUTE = 0x2000_0000
GENERIC_WRITE = 0x4000_0000
GENERIC_READ = 0x8000_0000
UNKNOWN_BITS = (
    ACCESS_SYSTEM_SECURITY
    | MAXIMUM_ALLOWED
    | GENERIC_ALL
    | GENERIC_EXECUTE
    | GENERIC_WRITE
    | GENERIC_READ
)
EVERYONE = "S-1-1-0"
NETWORK = "S-1-5-2"
AUTHENTICATED_USERS = "S-1-5-11"
UNIVERSAL = frozenset({EVERYONE, NETWORK, AUTHENTICATED_USERS})
# SIDs whose subject set depends on the request (creator owner and group, owner rights, creator
# server, principal self, restricted code) or on how a session logs on.
_DEPENDENT = frozenset(
    {
        "S-1-5-1",  # dialup
        "S-1-5-3",  # batch
        "S-1-5-4",  # interactive
        "S-1-5-6",  # service
        "S-1-5-10",  # principal self
        "S-1-5-12",  # restricted code
        "S-1-5-13",  # terminal server user
        "S-1-5-14",  # remote interactive logon
        "S-1-5-15",  # this organization
        "S-1-5-1000",  # other organization
    }
)
_DEPENDENT_PREFIXES = ("S-1-2-", "S-1-3-", "S-1-5-64-", "S-1-18-")
PRINCIPAL_PREFIX = "fs:sid/"


def dependent(sid: str) -> bool:
    """Whether the SID's subject set depends on the request or on the logon (decision 11)."""
    return sid in _DEPENDENT or sid.startswith(_DEPENDENT_PREFIXES)


def principal(host: str, sid: str) -> str:
    return f"{PRINCIPAL_PREFIX}{host}/{sid}"


def universal(sids: frozenset[str]) -> frozenset[str]:
    """The universal rule: a set that meets :data:`UNIVERSAL` holds all of it."""
    return sids | UNIVERSAL if sids & UNIVERSAL else sids


def node_grants(descriptor: bytes | None, bit: int) -> frozenset[str] | None:
    """The SIDs one node grants ``bit`` to, or ``None`` when unknown."""
    parsed = None if descriptor is None else sd_calc.parse(descriptor)
    if parsed is None:
        return None
    granted: set[str] = set()
    for ace in parsed.dacl:
        if ace.flags & sd_calc.INHERIT_ONLY:
            continue
        if ace.mask & UNKNOWN_BITS or dependent(ace.sid):
            return None
        if ace.type == sd_calc.DENY:
            if ace.mask & bit:
                return None
        elif ace.mask & bit:
            granted.add(ace.sid)
    return universal(frozenset(granted))


def combine(sets: Iterable[frozenset[str]]) -> frozenset[str]:
    """In every set, or that set universal; a universal SID only when every set is."""
    every = list(sets)
    candidates = frozenset().union(*every) - UNIVERSAL
    found = {sid for sid in candidates if all(sid in s or s >= UNIVERSAL for s in every)}
    if every and all(s >= UNIVERSAL for s in every):
        found |= UNIVERSAL
    return frozenset(found)


def share_set(share_access: Sequence[str] | None) -> frozenset[str] | None:
    """The share node's set (decision 12): the operator's declaration, universal rule applied."""
    if share_access is None or not share_access:
        return None
    if not all(sd_calc.sid_ok(sid) for sid in share_access):
        return None
    return universal(frozenset(share_access))


def evidence(
    nodes: Sequence[tuple[str, bytes | None]], host: str, share_access: Sequence[str] | None
) -> frozenset[str] | None:
    """The principals that may read the file, or ``None`` when unknown. ``nodes`` are
    ``(kind, descriptor)`` from the share root to the file: directories, then one file."""
    if len(nodes) < 2 or nodes[-1][0] != "file":
        return None
    if any(kind != "directory" for kind, _ in nodes[:-1]):
        return None
    share = share_set(share_access)
    if share is None:
        return None
    sets = [share]
    for kind, descriptor in nodes:
        grants = node_grants(descriptor, FILE_READ_DATA if kind == "file" else FILE_TRAVERSE)
        if grants is None:
            return None
        sets.append(grants)
    return frozenset(principal(host, sid) for sid in combine(sets))
