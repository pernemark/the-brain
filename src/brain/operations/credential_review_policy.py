"""Where each credential of a source would go (``docs/work/M13-28.md`` decision 3, "credentials").
Pure, no I/O; what the catalog says about the other sources comes from ``credential_uses``.

A client can read the name of a mounted file in one source and write it into a draft with an
address of its own, and a person who approves the draft would send that credential there. So each
name is compared with the other sources that use it.

``first`` says that no other source uses the credential *now*, not that none ever did: a client
that may add sources can also take one away, or change a draft (amendment of 2026-12-25). Whatever
nobody looked at makes nothing ``known``: a client can make an answer stricter and never milder.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

from brain.core.secret_binding_policy import MAX_BOUND_NAMES, Binding, is_current
from brain.core.source_secret_names_policy import is_field
from brain.operations.address_policy import READ, Address
from brain.operations.console_settings_policy import CONSOLE_PREFIX

# A source with more names can never be approved. Without the bound one answer had 64 MB.
MAX_NAMES: Final = MAX_BOUND_NAMES
MAX_USERS: Final = 5  # sources named for one credential
MAX_PLACES: Final = 5  # addresses named for one of them
MAX_NAME: Final = 200  # characters of a source's name

OWN: Final = "own"
APPROVED: Final = "approved"
CHANGED: Final = "changed"
FIRST: Final = "first"
KNOWN: Final = "known"
NEW: Final = "new"


@dataclass(frozen=True, repr=False)
class User:
    """Another source that uses a credential. ``current``: its approval of this credential is for
    its settings of now; None when nobody looked. ``read``: where it reads from, only then."""

    id: UUID
    name: str
    state: str
    current: bool | None
    read: Sequence[Address] = ()

    def __repr__(self) -> str:
        return f"<User {self.id}>"

    def as_dict(self) -> dict[str, Any]:
        places = list(dict.fromkeys(each.origin for each in self.read))
        return {
            "id": str(self.id),
            "name": self.name[:MAX_NAME],
            "name_cut": len(self.name) > MAX_NAME,
            "state": self.state,
            "current": self.current,
            "addresses": [
                {"scheme": scheme, "host": host, "port": port, "subdomains": subdomains}
                for scheme, host, port, subdomains in places[:MAX_PLACES]
            ],
            "addresses_more": max(0, len(places) - MAX_PLACES),
        }


@dataclass(frozen=True, repr=False)
class Uses:
    """The other sources of one credential: the first ones, how many there are, and where those
    read from whose approval is for their settings of now."""

    users: Sequence[User] = ()
    count: int = 0
    read: frozenset[tuple[Any, ...]] = field(default=frozenset())

    def __repr__(self) -> str:
        return f"<Uses {self.count}>"


def placed(names: Sequence[str]) -> list[str]:
    """Of the sorted shown ``names``, those that an answer names and that are files the operator
    placed: only these can be another source's too."""
    return [name for name in names[:MAX_NAMES] if not name.startswith(CONSOLE_PREFIX)]


def _use(
    name: str, own: Binding | None, digest: str, uses: Uses, read: Sequence[Address], fits: bool
) -> str:
    if own is not None and name in own.names:
        return APPROVED if is_current(own, digest) else CHANGED
    if not uses.count:
        return FIRST
    if fits and all(each.origin in uses.read for each in read):
        return KNOWN
    return NEW


def credentials(
    names: Sequence[str],
    own: Binding | None,
    digest: str,
    uses: Mapping[str, Uses],
    addresses: Sequence[Address],
    *,
    whole: bool,
) -> dict[str, Any]:
    """``credentials`` and ``credentials_more`` for the sorted shown ``names``. ``own`` is this
    source's binding and ``digest`` its ``config_digest`` of now; ``addresses`` are all of the
    review, and ``whole`` says that none was left out of it. ``console:`` and what follows is this
    source's alone, unless it is the text for a name that the source may not use: that is ``new``.
    """
    read = [each for each in addresses if each.use == READ]
    fits = whole and bool(read) and all(each.understood and each.host is not None for each in read)
    found = []
    for name in names[:MAX_NAMES]:
        held = uses.get(name, Uses())
        if not name.startswith(CONSOLE_PREFIX):
            use = _use(name, own, digest, held, read, fits)
        else:
            use = OWN if is_field(name.removeprefix(CONSOLE_PREFIX)) else NEW
        found.append(
            {
                "name": name,
                "use": use,
                "used_by": [user.as_dict() for user in held.users[:MAX_USERS]],
                "more": max(0, held.count - MAX_USERS),
            }
        )
    return {"credentials": found, "credentials_more": max(0, len(names) - MAX_NAMES)}
