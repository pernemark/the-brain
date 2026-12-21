"""The strict reader of decoded GitHub REST records (``docs/work/M05-1.md`` criterion 3).

Containers are exactly ``dict`` (with ``str`` keys) and ``list`` (or ``tuple`` for
:attr:`Listing.entries`), never a subclass or another iterable; strings exactly ``str``; flags
exactly ``bool``; ids exactly ``int`` from 1 to 2^63 - 1. Only the fields the mapping needs are
read, and only ids, flags and fixed words are kept: logins, names, slugs, URLs, timestamps,
``archived``, ``fork`` and a fork's ``parent`` and ``source`` are never read. Anything else raises
:class:`PermissionUnknown` with a fixed message.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.principal_ids_policy import valid_id

MAX_ENTRIES = 100_000
Visibility = Literal["public", "private", "internal"]
VISIBILITIES: tuple[Visibility, ...] = ("public", "private", "internal")
USER_OWNER = "User"
ORG_OWNER = "Organization"


@dataclass(frozen=True, repr=False)
class Listing:
    """Every decoded JSON object of every page of one listing, in order, and whether the client
    read every page. It validates nothing itself; ``repr`` shows only the entry count."""

    entries: object
    complete: object

    def __repr__(self) -> str:
        entries = self.entries
        count = len(entries) if type(entries) is tuple or type(entries) is list else "?"
        return f"<Listing {count} entries>"


@dataclass(frozen=True, repr=False)
class TeamTree:
    """The organisation's complete team listing (``id`` and ``parent`` of every team) and the
    organisation it belongs to. ``repr`` hides the organisation id and the entries."""

    org_id: object
    listing: object

    def __repr__(self) -> str:
        return "<TeamTree>"


@dataclass(frozen=True, repr=False)
class RepositoryRecord:
    """What the mapping reads of one repository. ``repr`` hides the ids."""

    id: int
    visibility: Visibility
    disabled: bool
    owner_id: int
    owner_is_user: bool

    def __repr__(self) -> str:
        return f"<RepositoryRecord {self.visibility}>"


def as_object(value: object, message: str) -> dict[str, object]:
    """``value`` when it is exactly a ``dict`` whose keys are exactly ``str``."""
    if type(value) is not dict or not all(type(key) is str for key in value):
        raise fail.unknown(message)
    return value


def required(record: dict[str, object], key: str, message: str) -> object:
    if key not in record:
        raise fail.unknown(message)
    return record[key]


def required_id(record: dict[str, object], key: str, message: str) -> int:
    value = required(record, key, message)
    if type(value) is not int or not valid_id(value):
        raise fail.unknown(message)
    return value


def required_bool(record: dict[str, object], key: str, message: str) -> bool:
    value = required(record, key, message)
    if type(value) is not bool:
        raise fail.unknown(message)
    return value


def entries_of(listing: object) -> tuple[object, ...]:
    """The entries of a complete, bounded :class:`Listing`; unknown for anything else."""
    if type(listing) is not Listing or listing.complete is not True:
        raise fail.unknown(fail.LISTING)
    entries = listing.entries
    if type(entries) is not tuple and type(entries) is not list:
        raise fail.unknown(fail.LISTING)
    if len(entries) > MAX_ENTRIES:
        raise fail.unknown(fail.LISTING_SIZE)
    return tuple(entries)


def _visibility(record: dict[str, object], private: bool) -> Visibility:
    """``visibility`` when given (it must agree with ``private``), else what ``private`` says."""
    if "visibility" not in record:
        return "private" if private else "public"
    given = record["visibility"]
    if type(given) is not str:
        raise fail.unknown(fail.VISIBILITY)
    for visibility in VISIBILITIES:
        if given == visibility and (visibility != "public") is private:
            return visibility
    raise fail.unknown(fail.VISIBILITY)


def read_repository(value: object, repository_id: int) -> RepositoryRecord:
    """The repository record; unknown unless it is readable and its ``id`` is ``repository_id``."""
    record = as_object(value, fail.REPOSITORY)
    if required_id(record, "id", fail.REPOSITORY) != repository_id:
        raise fail.unknown(fail.OTHER_REPOSITORY)
    private = required_bool(record, "private", fail.REPOSITORY)
    disabled = required_bool(record, "disabled", fail.REPOSITORY)
    owner = as_object(required(record, "owner", fail.REPOSITORY), fail.REPOSITORY)
    owner_id = required_id(owner, "id", fail.REPOSITORY)
    owner_type = required(owner, "type", fail.REPOSITORY)
    if type(owner_type) is not str:
        raise fail.unknown(fail.REPOSITORY)
    if owner_type != USER_OWNER and owner_type != ORG_OWNER:
        raise fail.unknown(fail.OWNER)
    visibility = _visibility(record, private)
    owner_is_user = owner_type == USER_OWNER
    if visibility == "internal" and owner_is_user:
        raise fail.unknown(fail.VISIBILITY)
    return RepositoryRecord(repository_id, visibility, disabled, owner_id, owner_is_user)
