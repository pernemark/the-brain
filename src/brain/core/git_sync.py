"""``MirrorStore.sync``: named branches from a remote into a mirror (``docs/work/M05-7.md`` 3, 7).

Under the mirror's lock, and after the lock files that a killed ``update-ref`` left in it are
removed (``docs/work/M12-114.md`` decision 2):

1. ``ls-remote --heads`` (traced, smart protocol v2 required) says which requested branches the
   remote has, matched on the full refname.
2. One atomic ``fetch`` of exactly those branches into a quarantine (``git_quarantine``), traced
   again, watched for the size bound while it runs; the quarantine is then checked and its packs
   installed.
3. The mirror's refs move in one ``update-ref --stdin`` transaction, each with the old value read
   under the lock. A branch the remote no longer has is deleted. This ``git`` inherits the lock's
   descriptor, so the lock is held until it has ended, also where its worker has not.

The same transaction ends with the line of ``refs/brain/synced`` (``docs/work/M05-14.md``
decisions 1 and 2), the head the last sync installed: when ``branches`` names exactly one branch,
that branch's head after the sync, also when the branch itself did not move, or no ref when the
remote no longer has it; when it names several, no ref. No line is written when the ref is already
so. Its old value is read under the lock, before anything is fetched. Only this module writes it,
with an id the sync has just checked; ``Mirror.synced`` reads it.

The transaction also keeps ``refs/brain/history/<name>`` (``docs/work/M12-108.md``), the name of
the branch's history: kept while the synced head stays or is an ancestor of the new one (asked in
the quarantine before ``install``), else a new one, and none without a synced head
(``git_history``). A name that is kept moves to the new head, and only one whose ref names the
synced head is kept (``docs/work/M12-114.md`` decision 1).

With ``require_related`` (``docs/work/M05-9.md`` decision 5) a changed branch must share history
with the key's previous heads, checked in the quarantine before ``install``
(``git_ancestry``), and the transaction keeps ``refs/brain/previous/*``. Without it nothing of
that runs.

A first sync builds the mirror in a temporary sibling (``.n-``) renamed into place at the end.
Every temporary repository is removed on every exit path. The URL is given to ``git`` on the
command line only (after ``--end-of-options``), never written to a config.
"""

from __future__ import annotations

import os
from pathlib import Path

from brain.core import git_ancestry, git_history
from brain.core.connector_errors import MirrorFailed, ResponseTooLarge
from brain.core.git_calls import RemoteSpec
from brain.core.git_context import Context, checked_binary, failure
from brain.core.git_location import Location, remove_tree, tree_bytes
from brain.core.git_process import remote_call
from brain.core.git_quarantine import check_complete, create, install, verify_packs
from brain.core.git_ref_policy import check_branches, check_key
from brain.core.git_trace_policy import (
    SYNCED_REF,
    local_heads,
    negotiated_v2,
    remote_heads,
    synced_ref,
)

SYNCED_BYTES = 4096
FETCH_OPTIONS = (
    "fetch",
    "--quiet",
    "--atomic",
    "--no-tags",
    "--no-recurse-submodules",
    "--no-write-fetch-head",
    "--no-auto-gc",
    "--no-auto-maintenance",
    "--no-show-forced-updates",
)


async def sync(
    context: Context,
    key: object,
    url: object,
    branches: object,
    credential: object,
    require_related: bool = False,
) -> dict[str, str | None]:
    checked_key = check_key(key)
    names = check_branches(branches)
    spec = await context.remote.prepare(url, credential)
    await checked_binary(context)
    location = context.location
    async with location.lock(checked_key, context.lock_timeout) as held:
        location.clean(checked_key)
        fresh = not location.exists(checked_key)
        if not fresh:
            location.unlock_refs(checked_key)
        target = location.temporary("n", checked_key) if fresh else location.mirror(checked_key)
        try:
            if fresh:
                args = ("init", "--quiet", "--bare", "--template=", str(target))
                await context.local(None, args)
            result = await _into(
                context, location, checked_key, target, spec, names, require_related, held
            )
            mirror = location.mirror(checked_key)
            if fresh:
                os.rename(target, mirror)
            if tree_bytes(mirror) > context.max_bytes:
                remove_tree(mirror)
                raise ResponseTooLarge()
            return result
        finally:
            location.clean(checked_key)


async def heads(context: Context, git_dir: Path) -> dict[str, str]:
    args = ("for-each-ref", "--format=%(objectname) %(refname)", "refs/heads/")
    return local_heads((await context.local(git_dir, args)).stdout)


async def read_synced(context: Context, git_dir: Path) -> str | None:
    """The id ``refs/brain/synced`` names, whatever object that is, or None without the ref."""
    args = ("for-each-ref", "--format=%(objectname) %(refname)", SYNCED_REF)
    result = await context.local(git_dir, args, stdout_limit=SYNCED_BYTES)
    return synced_ref(result.stdout, result.stdout_over)


async def _into(
    context: Context,
    location: Location,
    key: str,
    target: Path,
    spec: RemoteSpec,
    names: tuple[str, ...],
    require_related: bool,
    held: int,
) -> dict[str, str | None]:
    setup = context.setup()
    refs = tuple(f"refs/heads/{name}" for name in names)
    args = ("ls-remote", "--heads", "--end-of-options", spec.target, *refs)
    listed = await context.runner.run(remote_call(setup, target, spec, args))
    if listed.status != 0 or listed.stdout_over:
        raise failure(listed)
    if not negotiated_v2(listed.trace or b""):
        raise MirrorFailed("integrity")
    found = remote_heads(listed.stdout, names)
    old = await heads(context, target)
    refs_before = await git_history.read(context, target)
    synced = refs_before.synced_sha
    previous: dict[int, str] = {}
    if require_related:
        previous = await git_ancestry.read_previous(context, target)
        known = git_ancestry.previous_heads(old, previous)
    new: dict[str, str] = {}
    keep = False
    if found:
        quarantine = location.temporary("q", key)
        await create(context, quarantine, target)
        refspecs = tuple(f"+refs/heads/{name}:refs/heads/{name}" for name in found)
        fetch = (*FETCH_OPTIONS, "--end-of-options", spec.target, *refspecs)

        def over() -> bool:
            return tree_bytes(quarantine, target) > context.max_bytes

        fetched = await context.runner.run(remote_call(setup, quarantine, spec, fetch, watch=over))
        if fetched.status != 0 or fetched.too_large:
            # A file stopped at RLIMIT_FSIZE leaves the quarantine at the bound: too large.
            raise ResponseTooLarge() if over() else failure(fetched)
        if not negotiated_v2(fetched.trace or b""):
            raise MirrorFailed("integrity")
        new = await heads(context, quarantine)
        if set(new) != set(found):
            raise MirrorFailed("integrity")
        packs = await verify_packs(context, quarantine, target)
        await check_complete(context, quarantine, tuple(new.values()), tuple(old.values()))
        if require_related:
            await git_ancestry.check_related(context, quarantine, old, new, names, known)
        if len(names) == 1:
            keep = await git_history.keeps_name(context, quarantine, refs_before, new[names[0]])
        if over():
            raise ResponseTooLarge()
        install(quarantine, target, packs)
        remove_tree(quarantine)
    extra = git_ancestry.previous_lines(old, new, names, previous) if require_related else []
    after = new.get(names[0]) if len(names) == 1 else None
    first, last = git_history.lines(refs_before, after, keep)
    extra = [*extra, *_synced_lines(after, synced), *last]
    transaction = _transaction(first, old, new, names, extra)
    if transaction:
        args = ("update-ref", "--stdin")
        await context.local(target, args, stdin=transaction, pass_fds=(held,))
    return {name: new.get(name) for name in names}


def _synced_lines(after: str | None, before: str | None) -> list[str]:
    """The ``refs/brain/synced`` command of one sync: the one named branch's head, else no ref."""
    if after == before:
        return []
    if after is None:
        return [f"delete {SYNCED_REF} {before}"]
    return [f"update {SYNCED_REF} {after} {before or '0' * len(after)}"]


def _transaction(
    first: list[str],
    old: dict[str, str],
    new: dict[str, str],
    names: tuple[str, ...],
    extra: list[str],
) -> bytes:
    lines = list(first)
    for name in names:
        ref = f"refs/heads/{name}"
        before, after = old.get(name), new.get(name)
        if after is None and before is not None:
            lines.append(f"delete {ref} {before}")
        elif after is not None and before is None:
            lines.append(f"create {ref} {after}")
        elif after is not None and before is not None and after != before:
            lines.append(f"update {ref} {after} {before}")
    lines.extend(extra)
    if not lines:
        return b""
    return "\n".join(["start", *lines, "prepare", "commit", ""]).encode("ascii")
