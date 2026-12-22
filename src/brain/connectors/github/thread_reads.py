"""Binding a thread to its repository, its ``fetch`` and its ``permissions()``
(``docs/work/M05-8.md`` decisions 4, 5 and 7).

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

:func:`fetch_thread`: not bound is ``ItemGone``; 404 and 410 are ``ItemGone`` and 403 ``ItemDenied``
(the client's own errors, unchanged); ``ResponseTooLarge`` is ``ItemTooLarge``. Then every page of
``GET /repositories/{id}/issues/{number}/comments``: not complete is :class:`ListingIncomplete`, an
entry that is not an object :class:`ListingInvalid`, and an entry whose ``issue_url`` is not exactly
the bound thread's issue API URL :class:`ScopeMismatch` (never ``ItemGone``).

:func:`thread_permissions`: ``read_at = now()`` before the first request; not bound, ``ApiError``
and ``NotModified`` are ``PermissionUnknown`` (fixed text, no chain); ``ItemGone`` and
``ItemDenied`` propagate; then :func:`repository_permissions` unchanged, with ``read_at`` as its
clock. No principal comes from the thread. Nothing is kept between calls.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from brain.connectors.github import repository_policy as repos
from brain.connectors.github import thread_policy as threads
from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.evidence_reads import repository_permissions
from brain.connectors.github.inventory import RestApi
from brain.connectors.github.item_fetch import in_scope
from brain.connectors.github.records_policy import Listing
from brain.connectors.github.rest_errors import ApiError
from brain.connectors.github.rest_values import ApiObject
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.connectors.github.sync_errors import ListingIncomplete, ListingInvalid, ScopeMismatch
from brain.connectors.github.thread_policy import ThreadId
from brain.connectors.github.thread_view_policy import MEDIA_TYPE, view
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


def _issue_url(thread: ThreadId, record: dict[str, object], api_base: str, full: str) -> object:
    """The issue API URL of a record of ``thread``, or None when it is not bound."""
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
    if repository is None or not in_scope(repository, thread.repository_id, settings):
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
    issue_url = _issue_url(thread, record, settings.api.base, described.path)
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
    facts = threads.facts(bound.full, settings.web_origin, thread, bound.record)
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


async def thread_permissions(
    client: RestApi, settings: SyncSettings, thread: ThreadId, *, now: Clock
) -> PermissionEvidence:
    """The evidence of ``thread``: its repository's, once bound (module docstring)."""
    read_at = now()
    unreadable = False
    bound: BoundThread | None = None
    try:
        bound = await bound_thread(client, settings, thread)
    except ApiError:
        unreadable = True
    if unreadable:
        raise fail.unknown(fail.UNREADABLE)
    if bound is None:
        raise fail.unknown(fail.THREAD)
    return await repository_permissions(client, settings, thread.repository_id, now=lambda: read_at)
