"""``fetch`` of repository, file and commit items (``docs/work/M05-3.md`` decision 8 and
``docs/work/M05-4.md`` decision 10).

The id is parsed first (``item_ids_policy``); the ``file-sha256`` and ``tree`` forms and every
unknown form are ``ItemGone`` before any request or store call. Then:

1. ``GET /repositories/{id}`` with M05-3's scope rule: another id, an owner that is not a
   configured organisation, an unusable name, 404 and 410 are ``ItemGone``; for a file or commit
   item also ``disabled`` and a name starting with ``-`` (a default branch that is not a
   non-empty ``str`` is ``ItemGone`` without removal). A 403 stays ``ItemDenied``;
   ``ResponseTooLarge`` is ``ItemTooLarge``. Before an ``ItemGone`` of this step the mirror
   ``r<id>`` is removed (``MirrorFailed("unavailable")`` from ``remove`` ignored). A repository
   item ends here: a revision in its ref that does not state the record's access facts is
   :class:`RevisionMismatch`, so content of one access state is never stored for another
   (``docs/work/M05-18.md`` decision 3); a ref with no revision is served.
2. ``open("r<id>")``; None is :class:`MirrorNotReady`.
3. A file, presence first (the M05-13 amendment of decision 10): ``head(default branch)``
   (None or a refused branch: ``ItemGone``); ``read_path`` bounded by ``max_item_bytes`` (None:
   ``ItemGone``; ``ResponseTooLarge`` and ``MirrorFailed("too_many")``: ``ItemTooLarge``). Only
   then must ``ItemRef.source_revision`` be ``git:<object id>`` (else :class:`RevisionMismatch`),
   and the blob id of what was read must be that object id, else :class:`RevisionMismatch`; only
   then is the content returned, at that revision, linked at the head. So a path the head does not
   hold is ``ItemGone`` whatever the ref's revision (a ``deleted`` change carries none).
   A branch missing from the mirror is ``ItemGone`` here but ``PermissionUnknown`` in
   ``permissions`` (``presence_reads``): deleting the asset is safe, as the next pass lists it
   again if it is back, while a permission answer must not claim more than it observed.
4. A commit: ``has_commit`` false is ``ItemGone``; else the commit view, with the files changed
   from its first parent (left out on ``MirrorFailed("too_many")``).

Every other error propagates. Content is data: nothing in it is followed.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github import media_policy as media
from brain.connectors.github import repository_policy as repos
from brain.connectors.github.git_target_policy import (
    BRANCH_UNUSABLE,
    GitTarget,
    mirror_key,
    target,
)
from brain.connectors.github.inventory import RestApi
from brain.connectors.github.item_ids_policy import ItemId
from brain.connectors.github.mirror_sync import remove_mirror
from brain.connectors.github.rest_errors import ApiError
from brain.connectors.github.rest_values import ApiObject
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.connectors.github.sync_errors import MirrorNotReady, RevisionMismatch
from brain.core.connector_api import (
    FetchedItem,
    InvalidValue,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    Mirror,
    MirrorFailed,
    ResponseTooLarge,
    Source,
)

GONE = "the GitHub repository is not an item of this source"
TOO_LARGE = "the GitHub repository record is too large"
ITEM_GONE = "the GitHub item is not at the head of its repository"
ITEM_TOO_LARGE = "the GitHub file is too large"
REPOSITORY_MEDIA_TYPE = "text/plain; charset=utf-8"
Clock = Callable[[], datetime]


def in_scope(record: dict[str, object], repository_id: int, settings: SyncSettings) -> bool:
    """The record is of ``repository_id`` and owned by a configured organisation."""
    record_id = record.get("id")
    owner = record.get("owner")
    if type(record_id) is not int or record_id != repository_id or type(owner) is not dict:
        return False
    return settings.organisation(owner.get("id")) is not None


async def _record(client: RestApi, repository_id: int) -> dict[str, object] | None:
    """The repository record, None when it is gone (404, 410, not an object)."""
    too_large = gone = False
    answer: object = None
    try:
        answer = await client.get_object(("repositories", repository_id))
    except ResponseTooLarge:
        too_large = True
    except ItemGone:
        gone = True
    if too_large:
        raise ItemTooLarge(TOO_LARGE)
    if gone:
        return None
    if type(answer) is not ApiObject:
        raise ApiError("status")  # never: no ETag was sent
    record = answer.data
    return record if type(record) is dict else None


async def _gone(source: Source, repository_id: int) -> ItemGone:
    """Remove the mirror of a repository observed gone, and give the error to raise."""
    await remove_mirror(source.mirrors, mirror_key(repository_id))
    return ItemGone(GONE)


def repository_item(
    record: dict[str, object], described: repos.Described, limit: int, fetched_at: datetime
) -> FetchedItem:
    assert described.link is not None  # for the type checker: a usable record has a link
    return FetchedItem(
        ref=ItemRef(described.external_id, described.path, described.revision),
        source_revision=described.revision,
        content=repos.view(record, described.path, limit),
        media_type=REPOSITORY_MEDIA_TYPE,
        title=described.label,
        path=described.path,
        canonical_url=described.link,
        owner=None,
        fetched_at=fetched_at,
    )


async def _file(
    mirror: Mirror, found: GitTarget, item: ItemId, ref: ItemRef, limit: int, now: Clock
) -> FetchedItem:
    assert item.path is not None  # for the type checker: a file id has a path
    head: str | None = None
    refused = too_large = False
    try:
        head = await mirror.head(found.branch)
    except InvalidValue:
        refused = True
    if refused or head is None:
        raise ItemGone(ITEM_GONE)
    content: bytes | None = None
    try:
        content = await mirror.read_path(head, item.path, max_bytes=limit)
    except ResponseTooLarge:
        too_large = True
    except MirrorFailed as error:
        if error.reason != "too_many":
            raise
        too_large = True
    if too_large:
        raise ItemTooLarge(ITEM_TOO_LARGE)
    if content is None:
        raise ItemGone(ITEM_GONE)
    wanted = paths.revision_sha(ref.source_revision)
    if wanted is None or len(head) != len(wanted) or paths.blob_id(content, len(head)) != wanted:
        raise RevisionMismatch()
    path = paths.file_path(found.full, item.path)
    return FetchedItem(
        ref=ItemRef(paths.file_id(found.repository_id, item.path), path, ref.source_revision),
        source_revision=paths.revision(wanted),
        content=content,
        media_type=media.media_type(item.path, content),
        title=paths.file_title(item.path),
        path=path,
        canonical_url=paths.file_link(found.origin, found.full, head, item.path),
        owner=None,
        fetched_at=now(),
    )


async def _commit(
    mirror: Mirror, found: GitTarget, item: ItemId, limit: int, now: Clock
) -> FetchedItem:
    sha = item.sha
    assert sha is not None  # for the type checker: a commit id has a SHA
    if not await mirror.has_commit(sha):
        raise ItemGone(ITEM_GONE)
    info = await mirror.commit(sha)
    files: list[bytes] | None = None
    if info.parents:
        try:
            changed = await mirror.changes(info.parents[0], sha)
        except MirrorFailed as error:
            if error.reason != "too_many":
                raise
        else:
            touched = {path for entry in changed for path in (entry.old_path, entry.new_path)}
            files = sorted(path for path in touched if path is not None)
    path = paths.commit_path(found.full, sha)
    revision = paths.revision(sha)
    return FetchedItem(
        ref=ItemRef(paths.commit_id(found.repository_id, sha), path, revision),
        source_revision=revision,
        content=media.commit_view(info, files, limit),
        media_type=media.TEXT,
        title=paths.commit_title(info.message, sha),
        path=path,
        canonical_url=paths.commit_link(found.origin, found.full, sha),
        owner=None,
        fetched_at=now(),
    )


async def fetch_item(
    source: Source,
    client: RestApi,
    settings: SyncSettings,
    item: ItemId,
    ref: ItemRef,
    now: Clock,
) -> FetchedItem:
    """``fetch`` of a parsed repository, file or commit id (module docstring)."""
    if item.form not in ("repo", "file", "commit"):
        raise ItemGone(GONE)
    repository_id = item.repository_id
    record = await _record(client, repository_id)
    if record is None or not in_scope(record, repository_id, settings):
        raise await _gone(source, repository_id)
    described = repos.describe(record, repository_id, settings.web_origin)
    if not described.usable:
        raise await _gone(source, repository_id)
    limit = source.limits.max_item_bytes
    if item.form == "repo":
        stated = ref.source_revision
        if stated is not None and not repos.states_access(stated, record):
            raise RevisionMismatch()
        return repository_item(record, described, limit, now())
    found = target(record, repository_id, settings.web_origin)
    if found == BRANCH_UNUSABLE:
        raise ItemGone(ITEM_GONE)
    if isinstance(found, str):
        raise await _gone(source, repository_id)
    mirror = await source.mirrors.open(found.key)
    if mirror is None:
        raise MirrorNotReady()
    if item.form == "file":
        return await _file(mirror, found, item, ref, limit, now)
    return await _commit(mirror, found, item, limit, now)
