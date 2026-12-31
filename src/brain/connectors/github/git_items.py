"""The Git part of one repository for ``discover`` and ``changes`` (``docs/work/M05-4.md``
decisions 6, 8 and 9; ``docs/work/M05-10.md`` decisions 1 to 3;
``docs/work/M05-19.md`` decisions 2 to 4; ``docs/work/M05-23.md`` decisions 3 and 4).

- :func:`discovered_git`: the tree marker ``repo/<id>/tree`` (``skipped``, with its reason, at
  M05-3's repository revision) when the repository has a marker; nothing when the checked head is
  None (an empty repository, or the branch missing on the remote); otherwise every file and
  commit item at the head this call's own sync returned, and the name of that head's history
  (``Mirror.history``, ``docs/work/M05-26.md`` decision 2).
- :func:`resumed_list`: the Git list of a ``changes`` pass, from the two SHAs of a ``v3:git:``
  checkpoint, the full one for a ``:full`` suffix (no sync; None when the mirror no longer holds
  them, so the caller syncs again). Without a mirror the list is empty: the Git part is over for
  this pass, and the next pass syncs with no ``old`` and lists every file. It has the name of the
  history of ``new``, none for an empty list or when the mirror has moved on. Within a run only
  ``fetch`` and a failed sync remove a mirror, so a sync here could repeat without end.
- :func:`synced_heads`: one checked sync of a ``changes`` pass, and only its heads and the name of
  the new one's history: nothing is
  listed from it in the batch that synced (``docs/work/M05-11.md`` decision 1). The caller ends
  the batch at a checkpoint from which the next batch lists without a sync.

Each of :func:`discovered_git` and :func:`synced_heads` makes one call of
``mirror_sync.sync_checked``, which counts as one sync: ``store.sync`` with
``require_related=True``, and at most one recovery from an unrelated history inside it. After a
recovery the sync's ``old`` is None, so the list is a first listing (``added`` for every file of
``tree(new)`` and the window) and its checkpoints read ``v3:git:<id>:-:<new>:<n>``; files only in
the replaced (pre-recovery) history are not reported ``deleted`` (reconcile deletes them). The
window is one ``Mirror.log`` read.

``MirrorFailed("too_many")`` and ``MirrorFailed("integrity")`` from a listing read (``tree``,
``changes`` or the window's ``log``) are markers (the repository's files are not listed); every
other error raises, so no transient or credential failure shrinks a listing. ``RepositoryGone``
from a sync propagates from :func:`discovered_git` (``discover`` leaves the repository's items out)
and ends the Git part, as a marker does, in :func:`synced_heads`. ``RepositoryDenied`` propagates
from both.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github import repository_policy as repos
from brain.connectors.github.git_auth import GitCredentials
from brain.connectors.github.git_target_policy import INTEGRITY, TOO_MANY, GitTarget
from brain.connectors.github.inventory import Repository, RestApi
from brain.connectors.github.mirror_sync import sync_checked
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.connectors.github.sync_errors import RepositoryGone
from brain.connectors.github.tree_listing import discovered, git_list
from brain.core.connector_api import Change, DiscoveredItem, ItemRef, Mirror, MirrorFailed, Source

LISTING_MARKERS = frozenset({TOO_MANY, INTEGRITY})


@dataclass(frozen=True, repr=False)
class SyncedHeads:
    """What a sync of a ``changes`` pass found: ``(old, new)``, None for a marker or a gone
    repository, and the name of the history of ``new``."""

    heads: tuple[str | None, str | None] | None
    history: str | None = None

    def __repr__(self) -> str:
        return "<SyncedHeads>"


@dataclass(frozen=True, repr=False)
class GitList:
    """A repository's Git list for ``(old, new)``, the full one with ``full``; empty with a marker
    reason. ``history`` is the name of the history of ``new``, None to tell the core nothing, as
    for an empty list, which reads no name (``docs/work/M05-26.md`` decision 10)."""

    old: str | None
    new: str | None
    changes: list[Change]
    full: bool = False
    history: str | None = None

    def __repr__(self) -> str:
        return "<GitList>"


def marker(repository: Repository, web_origin: str, reason: str) -> DiscoveredItem:
    described = repos.describe(repository.record, repository.id, web_origin)
    ref = ItemRef(paths.tree_id(repository.id), paths.tree_path(described.path), described.revision)
    return DiscoveredItem(ref, described.external_id, "skipped", reason)


def listing_marker(error: MirrorFailed) -> str | None:
    return error.reason if error.reason in LISTING_MARKERS else None


async def discovered_git(
    source: Source,
    client: RestApi,
    repository: Repository,
    found: GitTarget | str,
    credentials: GitCredentials,
    settings: SyncSettings,
) -> tuple[list[DiscoveredItem], str | None]:
    """The Git part of ``repository`` in ``discover``, and the history of the files listed
    (module docstring)."""
    web_origin = settings.web_origin
    if isinstance(found, str):
        return [marker(repository, web_origin, found)], None
    synced = await sync_checked(source, client, found, credentials, settings)
    if isinstance(synced, str):
        return [marker(repository, web_origin, synced)], None
    if synced.new is None:
        return [], None
    history = await synced.mirror.history(synced.new)  # of the head that is listed
    reason: str | None = None
    try:
        return await discovered(synced.mirror, found, synced.new), history
    except MirrorFailed as error:
        reason = listing_marker(error)
        if reason is None:
            raise
    return [marker(repository, web_origin, reason)], None


async def _listed(
    mirror: Mirror, found: GitTarget, old: str | None, new: str | None, full: bool
) -> GitList:
    try:
        listed = await git_list(mirror, found, old, new, full=full)
    except MirrorFailed as error:
        if listing_marker(error) is None:
            raise
        return GitList(old, new, [], full)
    history = None
    if new is not None and listed:  # of the batch's head; an empty list has no link to name
        history = await mirror.history(new)
    return GitList(old, new, listed, full, history)


async def resumed_list(
    source: Source, found: GitTarget, old: str | None, new: str | None, *, full: bool = False
) -> GitList | None:
    """The Git list of a ``v3:git:`` resume, read without a sync: empty when there is no mirror,
    None when the mirror no longer holds both SHAs as commits."""
    mirror = await source.mirrors.open(found.key)
    if mirror is None:
        return GitList(old, new, [], full)
    for sha in (old, new):
        if sha is not None and not await mirror.has_commit(sha):
            return None
    return await _listed(mirror, found, old, new, full)


async def synced_heads(
    source: Source,
    client: RestApi,
    found: GitTarget,
    credentials: GitCredentials,
    settings: SyncSettings,
) -> SyncedHeads:
    """``(old, new)`` of a new checked sync and the history of ``new``; no heads when the sync gave
    a decision 9 marker or found the repository gone."""
    try:
        synced = await sync_checked(source, client, found, credentials, settings)
    except RepositoryGone:
        return SyncedHeads(None)
    if isinstance(synced, str):
        return SyncedHeads(None)
    history = None if synced.new is None else await synced.mirror.history(synced.new)
    return SyncedHeads((synced.old, synced.new), history)
