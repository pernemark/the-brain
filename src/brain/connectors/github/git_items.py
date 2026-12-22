"""The Git part of one repository for ``discover`` and ``changes`` (``docs/work/M05-4.md``
decisions 6, 8 and 9).

- :func:`discovered_git`: the tree marker ``repo/<id>/tree`` (``skipped``, with its reason, at
  M05-3's repository revision) when the repository has a marker; nothing when the checked head is
  None (an empty repository, or the branch missing on the remote); otherwise every file and
  commit item at the head this call's own sync returned.
- :func:`resumed_list` and :func:`synced_list`: the Git list of a ``changes`` pass, from the two
  SHAs of a ``v3:git:`` checkpoint (no sync; None when the mirror no longer holds them, so the
  caller syncs again) or from a new checked sync.

``MirrorFailed("too_many")`` and ``MirrorFailed("integrity")`` from a listing read are markers
(the repository's files are not listed); every other error raises, so no transient or credential
failure shrinks a listing.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github import repository_policy as repos
from brain.connectors.github.git_auth import GitCredentials
from brain.connectors.github.git_target_policy import INTEGRITY, TOO_MANY, GitTarget
from brain.connectors.github.inventory import Repository, RestApi
from brain.connectors.github.mirror_sync import sync_checked
from brain.connectors.github.tree_listing import discovered, git_list
from brain.core.connector_api import Change, DiscoveredItem, ItemRef, Mirror, MirrorFailed, Source

LISTING_MARKERS = frozenset({TOO_MANY, INTEGRITY})


@dataclass(frozen=True, repr=False)
class GitList:
    """A repository's Git list for ``(old, new)``; empty with a marker reason."""

    old: str | None
    new: str | None
    changes: list[Change]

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
    web_origin: str,
) -> list[DiscoveredItem]:
    """The Git part of ``repository`` in ``discover`` (module docstring)."""
    if isinstance(found, str):
        return [marker(repository, web_origin, found)]
    synced = await sync_checked(source, client, found, credentials)
    if isinstance(synced, str):
        return [marker(repository, web_origin, synced)]
    if synced.new is None:
        return []
    reason: str | None = None
    try:
        return await discovered(synced.mirror, found, synced.new)
    except MirrorFailed as error:
        reason = listing_marker(error)
        if reason is None:
            raise
    return [marker(repository, web_origin, reason)]


async def _listed(mirror: Mirror, found: GitTarget, old: str | None, new: str | None) -> GitList:
    try:
        return GitList(old, new, await git_list(mirror, found, old, new))
    except MirrorFailed as error:
        if listing_marker(error) is None:
            raise
    return GitList(old, new, [])


async def resumed_list(
    source: Source, found: GitTarget, old: str | None, new: str | None
) -> GitList | None:
    """The Git list of a ``v3:git:`` resume, read without a sync; None when the mirror is gone
    or no longer holds both SHAs as commits."""
    mirror = await source.mirrors.open(found.key)
    if mirror is None:
        return None
    for sha in (old, new):
        if sha is not None and not await mirror.has_commit(sha):
            return None
    return await _listed(mirror, found, old, new)


async def synced_list(
    source: Source, client: RestApi, found: GitTarget, credentials: GitCredentials
) -> GitList:
    """The Git list after a new checked sync (empty for a marker)."""
    synced = await sync_checked(source, client, found, credentials)
    if isinstance(synced, str):
        return GitList(None, None, [])
    return await _listed(synced.mirror, found, synced.old, synced.new)
