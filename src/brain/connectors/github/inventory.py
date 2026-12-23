"""The repository inventory of a GitHub source (``docs/work/M05-3.md`` decisions 3 and 4).

For each configured organisation, in configuration order: :func:`check_organisation` reads
``GET /orgs/{login}`` and requires its ``id`` to be the configured id (and its ``type``, when
present, to be exactly ``Organization``), then ``GET /orgs/{login}/repos?type=all&sort=created&
direction=asc`` is read through ``get_listing``. Creation order puts new repositories at the end,
so growth during the read shifts nothing. This module caches nothing: every call reads everything.
``changes`` keeps a complete inventory for the rest of its pass (``kept_inventory``).

Fail closed (spec D5): a listing with ``complete`` not exactly ``True`` is
:class:`ListingIncomplete`, never the last page; gone or denied (a 403 whose rate-limit headers
were dropped included) on the organisation or its listing is :class:`ListingUnavailable`, never an
organisation without repositories; an entry without a valid id or owner is :class:`ListingInvalid`
and one of another owner :class:`ScopeMismatch`, never left out (reconcile would delete it).
Operational errors propagate unchanged. An id listed twice keeps the last entry (across
organisations too, in configuration order); more than :data:`MAX_REPOSITORIES` is incomplete.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from brain.connectors.github.api_config_policy import Query
from brain.connectors.github.principal_ids_policy import valid_id
from brain.connectors.github.records_policy import ORG_OWNER, Listing
from brain.connectors.github.rest_values import ApiObject, NotModified
from brain.connectors.github.sync_config_policy import Organisation, SyncSettings
from brain.connectors.github.sync_errors import (
    ListingIncomplete,
    ListingInvalid,
    ListingUnavailable,
    ScopeMismatch,
)
from brain.core.connector_api import ItemDenied, ItemGone

MAX_REPOSITORIES = 100_000
REPOS_QUERY: Query = (("type", "all"), ("sort", "created"), ("direction", "asc"))
Path = tuple[str | int, ...]


class RestApi(Protocol):
    """The two requests of ``GitHubClient`` the connector uses (tests inject a stub)."""

    async def get_object(
        self, path: Path, query: Query = (), *, etag: object = None
    ) -> ApiObject | NotModified: ...

    async def get_listing(
        self, path: Path, query: Query = (), *, items_key: str | None = None
    ) -> Listing: ...


@dataclass(frozen=True, repr=False)
class Repository:
    """One listed repository: its id and its listing entry (``owner.id`` already checked)."""

    id: int
    record: dict[str, object]

    def __repr__(self) -> str:
        return "<Repository>"


async def check_organisation(client: RestApi, organisation: Organisation) -> None:
    """``GET /orgs/{login}`` must answer the configured id (and type); :class:`ScopeMismatch`
    otherwise. Gone, denied and operational errors propagate for the caller to map."""
    answer = await client.get_object(("orgs", organisation.login))
    matches = False
    if type(answer) is ApiObject and type(answer.data) is dict:
        data = answer.data
        same_id = type(data.get("id")) is int and data.get("id") == organisation.id
        type_ok = "type" not in data or (type(data["type"]) is str and data["type"] == ORG_OWNER)
        matches = same_id and type_ok
    if not matches:
        raise ScopeMismatch()


def _entry(value: object, organisation: Organisation) -> Repository:
    if type(value) is not dict:
        raise ListingInvalid()
    repository_id = value.get("id")
    owner = value.get("owner")
    if not valid_id(repository_id) or type(owner) is not dict or not valid_id(owner.get("id")):
        raise ListingInvalid()
    if owner.get("id") != organisation.id:
        raise ScopeMismatch()
    assert type(repository_id) is int  # for the type checker: valid_id checked the exact type
    return Repository(repository_id, value)


async def organisation_repositories(
    client: RestApi, organisation: Organisation
) -> tuple[Repository, ...]:
    """Every repository of one organisation's complete listing, in listing order."""
    unavailable = False
    listing: Listing | None = None
    try:
        await check_organisation(client, organisation)
        listing = await client.get_listing(("orgs", organisation.login, "repos"), REPOS_QUERY)
    except (ItemGone, ItemDenied):
        unavailable = True
    if unavailable or listing is None:
        raise ListingUnavailable()
    if listing.complete is not True:
        raise ListingIncomplete()
    entries = listing.entries
    if type(entries) is not tuple and type(entries) is not list:
        raise ListingInvalid()
    assert isinstance(entries, Sequence)  # for the type checker: exact already
    if len(entries) > MAX_REPOSITORIES:
        raise ListingIncomplete()
    return tuple(_entry(entry, organisation) for entry in entries)


async def inventory(client: RestApi, settings: SyncSettings) -> tuple[Repository, ...]:
    """Every repository of every configured organisation, each id once: the last entry, at the
    place of the first."""
    found: dict[int, Repository] = {}
    for organisation in settings.organisations:
        for repository in await organisation_repositories(client, organisation):
            found[repository.id] = repository
            if len(found) > MAX_REPOSITORIES:
                raise ListingIncomplete()
    return tuple(found.values())
