"""Binding a thread to its repository, its ``fetch`` and its ``permissions()``
(``docs/work/M05-8.md`` decisions 4, 5 and 7; ``docs/work/M05-22.md`` decision 6).

:func:`bound_thread`, in a fixed order:

1. ``GET /repositories/{id}`` without an ETag: the record's ``id`` must be the repository id, its
   ``owner.id`` a configured organisation's, and its login and name usable;
2. ``GET /repositories/{id}/issues/{number}`` or ``GET /repositories/{id}/pulls/{number}``, no
   ETag;
3. the record must be an object whose ``number`` is the requested number, and: an issue has no
   ``pull_request`` key and its ``repository_url`` is exactly the API base plus
   ``/repos/<login>/<name>`` of step 1 (this catches a transferred issue answered through a
   followed redirect, also one with the same number); a pull request's ``base.repo.id`` is the
   repository id and its ``issue_url`` exactly a ``str``;
4. the thread's issue API URL: the issue's ``url`` or the pull request's ``issue_url``.

Nothing is compared case-folded or normalised. A failed step 1 or 3 gives None (not bound).
:func:`bind` is the same from the record of step 1 on.

:func:`fetch_thread`: not bound is ``ItemGone``; 404 and 410 are ``ItemGone`` and 403 ``ItemDenied``
(the client's own errors, unchanged); ``ResponseTooLarge`` is ``ItemTooLarge``. Then every page of
``GET /repositories/{id}/issues/{number}/comments``: not complete is :class:`ListingIncomplete`, an
entry that is not an object :class:`ListingInvalid`, and an entry whose ``issue_url`` is not exactly
the bound thread's issue API URL :class:`ScopeMismatch` (never ``ItemGone``).

:func:`thread_permissions` takes the repository's record and evidence together, those that
``kept_evidence`` keeps or a new read of both, then reads the thread's own record and binds it with
that repository record. If it does not bind with a **kept** one, the repository may have been
renamed: both are read again (the kept pair is dropped first), and so is the thread's record, and
only that answer counts, with its own evidence and ``read_at``. Not bound, ``ApiError`` and
``NotModified`` are ``PermissionUnknown`` (fixed text, no chain); ``ItemGone`` and ``ItemDenied``
propagate. Whatever it raises, the next item of the repository reads again. No principal comes from
the thread.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from brain.connectors.github import repository_policy as repos
from brain.connectors.github import thread_policy as threads
from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.evidence_reads import read_repository
from brain.connectors.github.inventory import RestApi
from brain.connectors.github.item_fetch import in_scope
from brain.connectors.github.kept_evidence import KeptEvidence, Observed
from brain.connectors.github.records_policy import Listing
from brain.connectors.github.rest_errors import ApiError
from brain.connectors.github.rest_values import ApiObject
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.connectors.github.sync_errors import ListingIncomplete, ListingInvalid, ScopeMismatch
from brain.connectors.github.thread_policy import ThreadId
from brain.connectors.github.thread_view_policy import MEDIA_TYPE, text_digest, view
from brain.core.connector_api import (
    FetchedItem,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionEvidence,
    ResponseTooLarge,
    Source,
)

THREAD_GONE = "the GitHub issue or pull request is not an item of this repository"
THREAD_TOO_LARGE = "the GitHub issue or pull request is too large"
_RESOURCE = {"issue": "issues", "pull": "pulls"}
Clock = Callable[[], datetime]


@dataclass(frozen=True, repr=False)
class BoundThread:
    """A thread record bound to its repository (module docstring). ``repr`` shows nothing."""

    id: ThreadId
    repository: dict[str, object]
    record: dict[str, object]
    full: str
    issue_url: str

    def __repr__(self) -> str:
        return "<BoundThread>"


async def _object(client: RestApi, path: tuple[str | int, ...]) -> dict[str, object] | None:
    answer = await client.get_object(path)
    if type(answer) is not ApiObject:
        raise ApiError("status")  # never: no ETag was sent
    data = answer.data
    return data if type(data) is dict else None


def issue_url_of(thread: ThreadId, record: dict[str, object], api_base: str, full: str) -> object:
    """The issue API URL of a record of ``thread`` in the repository ``full``, or None when it is
    not bound."""
    if thread.kind == "issue":
        if "pull_request" in record:
            return None
        url = record.get("repository_url")
        if type(url) is not str or url != f"{api_base}/repos/{full}":
            return None
        return record.get("url")
    base = record.get("base")
    repo = base.get("repo") if type(base) is dict else None
    base_id = repo.get("id") if type(repo) is dict else None
    if type(base_id) is not int or base_id != thread.repository_id:
        return None
    return record.get("issue_url")


async def bound_thread(
    client: RestApi, settings: SyncSettings, thread: ThreadId
) -> BoundThread | None:
    """The thread bound to its repository, or None (module docstring)."""
    repository = await _object(client, ("repositories", thread.repository_id))
    return None if repository is None else await bind(client, settings, thread, repository)


async def bind(
    client: RestApi, settings: SyncSettings, thread: ThreadId, repository: dict[str, object]
) -> BoundThread | None:
    """The thread bound to the repository of the record ``repository``, or None."""
    if not in_scope(repository, thread.repository_id, settings):
        return None
    described = repos.describe(repository, thread.repository_id, settings.web_origin)
    if not described.usable:
        return None
    path = ("repositories", thread.repository_id, _RESOURCE[thread.kind], thread.number)
    record = await _object(client, path)
    if record is None:
        return None
    number = record.get("number")
    if not threads.number_ok(number) or number != thread.number:
        return None
    issue_url = issue_url_of(thread, record, settings.api.base, described.path)
    if type(issue_url) is not str:
        return None
    return BoundThread(thread, repository, record, described.path, issue_url)


def _comments(listing: Listing, bound: BoundThread) -> list[dict[str, object]]:
    if listing.complete is not True:
        raise ListingIncomplete()
    entries = listing.entries
    if type(entries) is not tuple and type(entries) is not list:
        raise ListingInvalid()
    assert isinstance(entries, tuple | list)  # for the type checker: exact already
    found: list[dict[str, object]] = []
    for entry in entries:
        if type(entry) is not dict:
            raise ListingInvalid()
        url = entry.get("issue_url")
        if type(url) is not str or url != bound.issue_url:
            raise ScopeMismatch()
        found.append(entry)
    return found


async def _read(
    client: RestApi, settings: SyncSettings, thread: ThreadId
) -> tuple[BoundThread, list[dict[str, object]]]:
    bound = await bound_thread(client, settings, thread)
    if bound is None:
        raise ItemGone(THREAD_GONE)
    path = ("repositories", thread.repository_id, "issues", thread.number, "comments")
    return bound, _comments(await client.get_listing(path), bound)


async def fetch_thread(
    source: Source, client: RestApi, settings: SyncSettings, thread: ThreadId, now: Clock
) -> FetchedItem:
    """``fetch`` of an issue or pull request item (module docstring)."""
    too_large = False
    read: tuple[BoundThread, list[dict[str, object]]] | None = None
    try:
        read = await _read(client, settings, thread)
    except ResponseTooLarge:
        too_large = True
    if too_large or read is None:
        raise ItemTooLarge(THREAD_TOO_LARGE)
    bound, comments = read
    digest = text_digest(thread, bound.record, bound.full)
    facts = threads.facts(bound.full, settings.web_origin, thread, bound.record, digest)
    return FetchedItem(
        ref=ItemRef(facts.external_id, facts.path, facts.revision),
        source_revision=facts.revision,
        content=view(thread, bound.record, bound.full, comments, source.limits.max_item_bytes),
        media_type=MEDIA_TYPE,
        title=facts.label,
        path=facts.path,
        canonical_url=facts.link,
        owner=None,
        fetched_at=now(),
    )


async def _binds(
    client: RestApi, settings: SyncSettings, thread: ThreadId, repository: dict[str, object]
) -> bool:
    unreadable = False
    bound: BoundThread | None = None
    try:
        bound = await bind(client, settings, thread, repository)
    except ApiError:
        unreadable = True
    if unreadable:
        raise fail.unknown(fail.UNREADABLE)
    return bound is not None


async def thread_permissions(
    kept: KeptEvidence,
    source: Source,
    client: RestApi,
    settings: SyncSettings,
    thread: ThreadId,
    *,
    now: Clock,
) -> PermissionEvidence:
    """The evidence of ``thread``: its repository's, once bound (module docstring)."""

    async def read() -> Observed:
        return await kept.read(
            source,
            thread.repository_id,
            lambda: read_repository(client, settings, thread.repository_id, now=now),
        )

    try:
        found = kept.get(source, thread.repository_id)
        again = found is not None
        if found is None:
            found = await read()
        binds = await _binds(client, settings, thread, found.record)
        if not binds and again:
            found = await read()
            binds = await _binds(client, settings, thread, found.record)
        if not binds:
            raise fail.unknown(fail.THREAD)
    except BaseException:  # cancellation included
        kept.drop(thread.repository_id)
        raise
    return found.evidence
