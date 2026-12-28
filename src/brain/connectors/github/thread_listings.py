"""The issues and pull requests of one repository (``docs/work/M05-8.md`` decisions 2 and 3,
as ``docs/work/M05-19.md`` decision 1 and ``docs/work/M05-23.md`` decision 1 amend decision 2, and
``docs/work/M05-25.md`` decision 4).

For a repository whose record's ``disabled`` is not exactly ``True`` (the caller has already
checked that its login and name are usable):

- issues: ``GET /repositories/{id}/issues?state=all&sort=created&direction=asc`` through
  ``get_listing``, unless ``has_issues`` is exactly ``False``. An entry with a ``pull_request`` key
  is a pull request, never an issue item;
- pull requests: ``GET /repositories/{id}/pulls?state=all&sort=created&direction=asc``; each
  entry's ``base.repo.id`` must be the repository id, else :class:`ScopeMismatch`.

The digest of each thread's text, which its revision states, is worked out here, and the event loop
gets a turn before each :data:`PER_PAGE` entries: a body can be as long as a page of the API may be,
and a listing can hold :data:`MAX_THREADS` of them. The text is not kept.

Fail closed (spec D5): a listing with ``complete`` not exactly ``True``, or with more than
:data:`MAX_THREADS` entries, is :class:`ListingIncomplete`; gone or denied on either listing is
:class:`ListingUnavailable` (raised outside the ``except`` block); an entry that is not an object or
has no valid ``number``, and a number listed as both an issue and a pull request, are
:class:`ListingInvalid`. A number listed twice in one listing keeps the last entry. Operational
errors propagate unchanged. Nothing is kept between calls.

A listing that answers gone or denied is followed by a read of the repository's record
(``denied_repository.raise_unreadable``): when that says so too, the repository is gone
(:class:`RepositoryGone`) or denied (``RepositoryDenied``), and no thread of it is returned. A rate
limit there is raised in the place of :class:`ListingUnavailable`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

from brain.connectors.github import repository_policy as repos
from brain.connectors.github import thread_policy as threads
from brain.connectors.github.api_config_policy import Query
from brain.connectors.github.denied_repository import raise_unreadable
from brain.connectors.github.inventory import Repository, RestApi
from brain.connectors.github.paging_policy import PER_PAGE
from brain.connectors.github.records_policy import Listing
from brain.connectors.github.sync_config_policy import Organisation, SyncSettings
from brain.connectors.github.sync_errors import (
    ListingIncomplete,
    ListingInvalid,
    ListingUnavailable,
    ScopeMismatch,
)
from brain.connectors.github.thread_policy import Kind, ThreadFacts, ThreadId
from brain.connectors.github.thread_view_policy import text_digest
from brain.core.connector_api import Change, DiscoveredItem, ItemDenied, ItemGone, ItemRef

MAX_THREADS = 500_000
THREADS_QUERY: Query = (("state", "all"), ("sort", "created"), ("direction", "asc"))
_RESOURCE = {"issue": "issues", "pull": "pulls"}


@dataclass(frozen=True, repr=False)
class Thread:
    """One listed thread: its id, its listing entry and the digest of its text."""

    id: ThreadId
    record: dict[str, object]
    text_digest: str

    def __repr__(self) -> str:
        return "<Thread>"


@dataclass(repr=False)
class Tally:
    """The threads read so far in one call, bounded by :data:`MAX_THREADS`."""

    count: int = 0

    def add(self, found: int) -> None:
        self.count += found
        if self.count > MAX_THREADS:
            raise ListingIncomplete()

    def __repr__(self) -> str:
        return "<Tally>"


def _owner(repository: Repository, settings: SyncSettings) -> Organisation | None:
    """The configured organisation the listing entry belongs to (``inventory`` checked it)."""
    owner = repository.record.get("owner")
    return settings.organisation(owner.get("id")) if type(owner) is dict else None


async def _entries(
    client: RestApi, settings: SyncSettings, repository: Repository, kind: Kind
) -> Sequence[object]:
    listing: Listing | None = None
    try:
        listing = await client.get_listing(
            ("repositories", repository.id, _RESOURCE[kind]), THREADS_QUERY
        )
    except (ItemGone, ItemDenied):
        listing = None
    if listing is None:
        await raise_unreadable(client, _owner(repository, settings), repository.id)
        raise ListingUnavailable()
    if listing.complete is not True:
        raise ListingIncomplete()
    entries = listing.entries
    if type(entries) is not tuple and type(entries) is not list:
        raise ListingInvalid()
    assert isinstance(entries, Sequence)  # for the type checker: exact already
    if len(entries) > MAX_THREADS:
        raise ListingIncomplete()
    return entries


def _number(entry: object) -> tuple[dict[str, object], int]:
    if type(entry) is not dict:
        raise ListingInvalid()
    number = entry.get("number")
    if not threads.number_ok(number):
        raise ListingInvalid()
    assert type(number) is int  # for the type checker: number_ok checked the exact type
    return entry, number


def _base_repository(entry: dict[str, object]) -> object:
    base = entry.get("base")
    repo = base.get("repo") if type(base) is dict else None
    return repo.get("id") if type(repo) is dict else None


async def _listed(
    client: RestApi, settings: SyncSettings, repository: Repository, kind: Kind
) -> dict[int, Thread]:
    found: dict[int, Thread] = {}
    full = repos.describe(repository.record, repository.id, settings.web_origin).path
    for index, entry in enumerate(await _entries(client, settings, repository, kind)):
        if index % PER_PAGE == 0:
            await asyncio.sleep(0)
        record, number = _number(entry)
        if kind == "issue" and "pull_request" in record:
            continue
        if kind == "pull":
            base = _base_repository(record)
            if type(base) is not int or base != repository.id:
                raise ScopeMismatch()
        thread = ThreadId(kind, repository.id, number)
        found[number] = Thread(thread, record, text_digest(thread, record, full))
    return found


def lists_threads(repository: Repository) -> bool:
    """A disabled repository (``disabled`` exactly ``True``) lists no threads of either kind."""
    return repository.record.get("disabled") is not True


async def repository_threads(
    client: RestApi, settings: SyncSettings, repository: Repository
) -> tuple[Thread, ...]:
    """Every issue and pull request of ``repository`` in number order (module docstring)."""
    if not lists_threads(repository):
        return ()
    issues: dict[int, Thread] = {}
    if repository.record.get("has_issues") is not False:
        issues = await _listed(client, settings, repository, "issue")
    pulls = await _listed(client, settings, repository, "pull")
    if not issues.keys().isdisjoint(pulls.keys()):
        raise ListingInvalid()
    merged = {**issues, **pulls}
    if len(merged) > MAX_THREADS:
        raise ListingIncomplete()
    return tuple(merged[number] for number in sorted(merged))


def thread_facts(full: str, web_origin: str, thread: Thread) -> ThreadFacts:
    """``full``: the path of the repository that the listing was read for."""
    return threads.facts(full, web_origin, thread.id, thread.record, thread.text_digest)


def discovered_item(facts: ThreadFacts) -> DiscoveredItem:
    ref = ItemRef(facts.external_id, facts.path, facts.revision)
    return DiscoveredItem(ref, facts.collection_id, "available")


def thread_change(facts: ThreadFacts) -> Change:
    return Change(
        kind="added",
        external_id=facts.external_id,
        change_key=facts.change_key,
        path=facts.path,
        source_revision=facts.revision,
        title=facts.label,
        collection_id=facts.collection_id,
    )
