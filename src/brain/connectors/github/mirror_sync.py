"""One repository's sync and its post-sync check (``docs/work/M05-4.md`` decisions 6 and 9, as
``docs/work/M05-10.md`` decisions 1 and 2, ``docs/work/M05-19.md`` decision 1 and
``docs/work/M05-23.md`` decision 1 amend them).

:func:`sync_checked`:

1. ``old``, of the mirror ``open("r<id>")`` returns (``docs/work/M05-15.md`` decision 1):
   ``synced()``, the head the last sync installed; when that is None (a mirror not synced since
   M05-14, or whose branch was gone), ``head(<default branch>)``; None without a mirror. So after a
   default-branch switch, in either direction, the list is from the last synced branch's head to
   the new one's. Commit items of the former branch are not deleted by the switch: the commit
   window runs to its bound and they age out at reconcile. A branch the store refuses is
   ``branch_unusable`` (the mirror is kept).
2. The Git credential (decision 7), obtained only now and only once per call.
3. ``sync("r<id>", <web origin>/<login>/<name>.git, branches=[<default branch>], credential=...,
   require_related=True)``. Every sync of ``r<id>`` passes ``require_related=True``; there is no
   setting and no path without it, so the store keeps the key's previous heads and refuses a
   changed branch whose history shares no merge base with them (``MirrorFailed("unrelated")``,
   nothing installed).
4. **Recovery**, at most once per call: after ``MirrorFailed("unrelated")`` the mirror is removed
   (:func:`remove_mirror`), ``old`` becomes None (the removed head is no longer a commit of the
   mirror, so it is never listed as ``old`` nor written into a checkpoint), and ``sync`` runs once
   more with the same key, URL, branch and credential, and ``require_related=True``. The key has
   no previous heads then, so that sync is not checked. A second ``unrelated`` is an error like
   any other (below): the mirror is removed and the call raises; there is no loop. A recovery is
   one call of this function, so it counts as one sync against ``SYNCS_PER_BATCH``.
5. ``GET /repositories/{id}`` again, with no ETag: its ``id``, ``owner.id``, ``owner.login`` and
   ``name`` must be the ones the URL was built from, else :class:`MirrorMoved`.

**A gone repository** (M05-19 decision 1) is one whose record itself answers 404 or 410:
:class:`RepositoryGone`. That is the read of step 5, or, after a sync that failed with
``MirrorFailed`` ``not_found`` or ``denied``, one read of the record: GitHub answers Git so too
when the record is 404. Git's answer alone is never evidence: when that read gives anything else, an
error included, the sync's own error is raised. Only a rate limit takes its place
(``docs/work/M05-21.md`` decision 6). The mirror is removed before any of them.

**A denied repository** (M05-23 decision 1) is :class:`RepositoryDenied`: the record of either read
answered 403, and ``denied_repository.raise_unreadable`` then found the organisation readable and
the record 403 again.

From the moment the first ``sync`` is called until the check passes, every other outcome removes
the mirror before the call raises or a marker is listed: any exception of either sync, of
``remove`` or of the check, a mismatch, cancellation. One exception: a cancellation inside
``remove`` itself may leave the earlier checked mirror as it was before the refusal (the refused
history was never installed, so it holds only earlier checked content of the same repository).
``MirrorFailed("unavailable")`` from ``remove`` is ignored; any other ``MirrorFailed`` from it is
raised in its place (fixed text, no chain). Only ``InvalidValue`` for the branch, raised by the
store before Git runs, is ``branch_unusable`` and keeps whatever mirror is there.

Markers (the repository's files are not listed): ``too_large`` for ``ResponseTooLarge`` and
``integrity`` for ``MirrorFailed("integrity")`` from either sync. Every other error raises. The
result's ``new`` is the head this call's own (last) sync returned, never a later ``head()`` read,
so a concurrent sync of the same key never supplies a listing; its content is listed only after
the check passes. The store's error reasons choose only between a marker, a recovery, the read of
the record and a raise; they are never evidence.

What the refusal does not do: it is not the binding of content to a repository. A fork, or any
history built on a known previous head, passes it, and a key after ``remove`` is checked against
nothing. The post-sync check and ``fetch``'s blob-id comparison stay the trust boundary. Files
only in the replaced (pre-recovery) history are not reported ``deleted``; reconcile deletes them.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.github.denied_repository import raise_unreadable
from brain.connectors.github.git_auth import GitCredentials
from brain.connectors.github.git_target_policy import (
    BRANCH_UNUSABLE,
    INTEGRITY,
    TOO_LARGE,
    GitTarget,
    same_repository,
)
from brain.connectors.github.inventory import RestApi
from brain.connectors.github.rest_values import ApiObject
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.connectors.github.sync_errors import MirrorMoved, MirrorNotReady, RepositoryGone
from brain.core.connector_api import (
    Credential,
    InvalidValue,
    ItemDenied,
    ItemGone,
    Mirror,
    MirrorFailed,
    MirrorStore,
    ResponseTooLarge,
    Source,
)

Heads = dict[str, str | None]


@dataclass(frozen=True, repr=False)
class Synced:
    """A passing sync: the head before it, the head it returned, and the mirror to read."""

    old: str | None
    new: str | None
    mirror: Mirror

    def __repr__(self) -> str:
        return "<Synced>"


async def remove_mirror(store: MirrorStore, key: str) -> None:
    """``remove(key)``; ``MirrorFailed("unavailable")`` is ignored, any other ``MirrorFailed``
    raised afresh (outside the handler, so with no chain)."""
    failed: str | None = None
    try:
        await store.remove(key)
    except MirrorFailed as error:
        if error.reason != "unavailable":
            failed = error.reason
    if failed is not None:
        raise MirrorFailed(failed)


async def head_before(store: MirrorStore, found: GitTarget) -> str | None:
    """``old`` (module docstring, step 1). The branch's head is read first in every case, so a
    branch the store refuses propagates as ``InvalidValue`` before anything else runs."""
    mirror = await store.open(found.key)
    if mirror is None:
        return None
    head = await mirror.head(found.branch)
    synced = await mirror.synced()
    return head if synced is None else synced


async def check(client: RestApi, found: GitTarget) -> None:
    """The post-sync read (module docstring, step 5)."""
    answer = await client.get_object(("repositories", found.repository_id))
    record = answer.data if type(answer) is ApiObject else None
    if not same_repository(record, found):
        raise MirrorMoved()


def _marker(error: BaseException) -> str | None:
    if isinstance(error, ResponseTooLarge):
        return TOO_LARGE
    if isinstance(error, MirrorFailed) and error.reason == "integrity":
        return INTEGRITY
    return None


UNRELATED = "unrelated"
ASK_THE_RECORD = frozenset({"not_found", "denied"})


async def _raise_unreadable(
    client: RestApi, settings: SyncSettings, found: GitTarget, error: BaseException, synced: bool
) -> None:
    """Raise when the record says that the repository is gone or denied: the check's own answer
    after a sync that passed, else the reads after a sync that failed as Git does for such a
    repository."""
    if synced and isinstance(error, ItemGone):
        raise RepositoryGone()
    denied = synced and isinstance(error, ItemDenied)
    asks = isinstance(error, MirrorFailed) and error.reason in ASK_THE_RECORD
    if denied or (asks and not synced):
        owner = settings.organisation(found.owner_id)
        await raise_unreadable(client, owner, found.repository_id, denied=denied)


async def _sync(store: MirrorStore, found: GitTarget, credential: Credential) -> Heads:
    return await store.sync(
        found.key, found.url, branches=[found.branch], credential=credential, require_related=True
    )


async def sync_checked(
    source: Source,
    client: RestApi,
    found: GitTarget,
    credentials: GitCredentials,
    settings: SyncSettings,
) -> Synced | str:
    """The checked sync of ``found`` (module docstring), or a marker reason."""
    store = source.mirrors
    try:
        old = await head_before(store, found)
    except InvalidValue:
        return BRANCH_UNUSABLE
    credential = await credentials.credential()
    heads: Heads | None = None
    error: BaseException | None = None
    refused = False
    try:
        heads = await _sync(store, found, credential)
    except InvalidValue:
        return BRANCH_UNUSABLE
    except BaseException as caught:  # cancellation included: the mirror is removed below
        if isinstance(caught, MirrorFailed) and caught.reason == UNRELATED:
            refused = True
        else:
            error = caught
    if refused:
        old = None  # the head before the removal is no longer a commit of the mirror
        try:
            await remove_mirror(store, found.key)
            heads = await _sync(store, found, credential)
        except InvalidValue:
            return BRANCH_UNUSABLE
        except BaseException as caught:  # a second refusal included: no second recovery
            error = caught
    if error is None:
        try:
            await check(client, found)
        except BaseException as caught:
            error = caught
    if error is not None:
        await remove_mirror(store, found.key)
        marker = _marker(error) if heads is None else None
        if marker is not None:
            return marker
        await _raise_unreadable(client, settings, found, error, heads is not None)
        raise error
    assert heads is not None  # for the type checker: no error means a sync returned
    mirror = await store.open(found.key)
    if mirror is None:
        raise MirrorNotReady()
    return Synced(old, heads.get(found.branch), mirror)
