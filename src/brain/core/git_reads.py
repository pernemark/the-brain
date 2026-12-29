"""``Mirror``: reads of one mirror by object id only (``docs/work/M05-7.md`` decision 8).

Every id is a full lower-case hex id (``git_ref_policy.sha_ok``) and its type is checked with
``cat-file -t`` before it is used; a caller's string is never a revision expression and comes
after ``--end-of-options``. A path is looked up literally (``GIT_LITERAL_PATHSPECS=1``, exact
match on the returned entry's bytes), and only a regular file gives content. Output is read with
``-z`` and bounded: a listing over its byte cap or entry bound is ``MirrorFailed("too_many")``,
a blob over ``max_bytes`` is ``ResponseTooLarge`` before any content is read. Reads take no lock.
That blob is an answer and writes no log record (``docs/work/M12-61.md``); a failed read does.

``log(head_sha, *, limit)`` (``docs/work/M05-9.md`` decision 1) gives the first-parent chain from
``head_sha``, newest first, at most ``limit`` commits, in three ``git`` processes whatever
``limit`` is: ``cat-file -t``, ``rev-list --first-parent`` and one ``cat-file --batch`` fed only
the checked ids of ``rev-list``. A broken or short chain is an error, never a shorter window.
``synced()`` (``docs/work/M05-14.md``) gives the head the mirror's last sync installed for the one
branch it named. ``history(head)`` (``docs/work/M12-108.md``) gives the name of that branch's
history, for the synced head only.
``read_path`` reads only the regular-file modes ``git_object_policy.REGULAR_FILE_MODES``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from brain.core import git_history
from brain.core.connector_errors import InvalidValue, MirrorFailed, ResponseTooLarge
from brain.core.git_context import Context, checked_binary, guarded
from brain.core.git_object_policy import (
    REGULAR_FILE_MODES,
    batch_bodies,
    commit_of,
    entry_records,
    first_parent_chain,
    log_ids,
    tree_changes,
    tree_entries,
)
from brain.core.git_ref_policy import (
    branch_ok,
    check_max_bytes,
    check_path,
    check_sha,
)
from brain.core.git_sync import heads, read_synced
from brain.core.git_values import CommitInfo, TreeChange, TreeEntry

LISTING_BYTES = 256 * 1024 * 1024
COMMIT_BYTES = 16 * 1024 * 1024
MAX_LOG_COMMITS = 1000


class _OverBound:
    """A blob over the caller's ``max_bytes``: an answer, so it passes ``guarded`` as a value
    and writes no log record. A limit of the store is raised inside and does."""


def _within[T](found: T | _OverBound) -> T:
    if isinstance(found, _OverBound):
        raise ResponseTooLarge()
    return found


class Mirror:
    """The read methods of one mirror. Built only by the core (``MirrorStore.open`` or
    ``git_mirror.open_for_read``); a connector never constructs one."""

    __slots__ = ("_context", "_path")

    def __init__(self, context: Context, path: Path) -> None:
        if type(context) is not Context:
            raise TypeError("a Mirror is built by the core's store")
        self._context = context
        self._path = path

    def __repr__(self) -> str:
        return "<Mirror>"

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("a Mirror cannot be pickled")

    async def head(self, branch: str) -> str | None:
        if not branch_ok(branch):
            raise InvalidValue("a branch name is not valid")
        return await self._guard("head", lambda: self._head(branch))

    async def synced(self) -> str | None:
        """The head the last sync installed for the one branch it named (``refs/brain/synced``,
        written in the sync's own ref transaction), also when that branch had not moved. None when
        there is no such head: the last sync named several branches, or its branch was gone from
        the remote, or no sync has recorded one. None as well when the ref names something that is
        not a commit of this mirror. A malformed ref listing is ``MirrorFailed("integrity")``."""
        return await self._guard("synced", self._synced)

    async def history(self, head: str) -> str | None:
        """The name of the history that ``head`` belongs to: 32 hex digits, the same for as long
        as every head synced under it is still in the branch, another one after a rewrite, a lost
        mirror or an unrelated history. None, to be taken as closed, unless ``head`` is what
        :meth:`synced` gives and the mirror holds exactly one well-formed name."""
        checked = check_sha(head)
        return await self._guard(
            "history", lambda: git_history.of_head(self._context, self._path, checked)
        )

    async def has_commit(self, sha: str) -> bool:
        checked = check_sha(sha)
        return await self._guard("has_commit", lambda: self._has_commit(checked))

    async def commit(self, sha: str) -> CommitInfo:
        checked = check_sha(sha)
        return await self._guard("commit", lambda: self._commit(checked))

    async def log(self, head_sha: str, *, limit: int) -> tuple[CommitInfo, ...]:
        checked = check_sha(head_sha)
        if type(limit) is not int or not 1 <= limit <= MAX_LOG_COMMITS:
            raise InvalidValue("limit must be an int from 1 to 1000")
        return await self._guard("log", lambda: self._log(checked, limit))

    async def tree(self, sha: str) -> tuple[TreeEntry, ...]:
        checked = check_sha(sha)
        return await self._guard("tree", lambda: self._tree(checked))

    async def changes(self, old_sha: str, new_sha: str) -> tuple[TreeChange, ...]:
        old, new = check_sha(old_sha), check_sha(new_sha)
        return await self._guard("changes", lambda: self._changes(old, new))

    async def blob(self, blob_sha: str, *, max_bytes: int) -> bytes:
        checked = check_sha(blob_sha)
        limit = check_max_bytes(max_bytes, self._context.max_item_bytes)
        return _within(await self._guard("blob", lambda: self._blob(checked, limit)))

    async def read_path(self, commit_sha: str, path: bytes, *, max_bytes: int) -> bytes | None:
        checked = check_sha(commit_sha)
        literal = check_path(path)
        limit = check_max_bytes(max_bytes, self._context.max_item_bytes)
        return _within(
            await self._guard("read_path", lambda: self._read_path(checked, literal, limit))
        )

    async def _guard[T](self, operation: str, work: Callable[[], Awaitable[T]]) -> T:
        async def run() -> T:
            await checked_binary(self._context)
            return await work()

        return await guarded(self._context, operation, run)

    async def _head(self, branch: str) -> str | None:
        return (await heads(self._context, self._path)).get(branch)

    async def _synced(self) -> str | None:
        sha = await read_synced(self._context, self._path)
        return sha if sha is not None and await self._has_commit(sha) else None

    async def _type(self, sha: str) -> str | None:
        args = ("cat-file", "-t", "--end-of-options", sha)
        result = await self._context.local(self._path, args, ok=True)
        return result.stdout.decode("ascii", "replace").strip() if result.status == 0 else None

    async def _expect(self, sha: str, kind: str) -> None:
        found = await self._type(sha)
        if found is None:
            raise MirrorFailed("not_found")
        if found != kind:
            raise MirrorFailed("bad_object")

    async def _has_commit(self, sha: str) -> bool:
        return await self._type(sha) == "commit"

    async def _commit(self, sha: str) -> CommitInfo:
        await self._expect(sha, "commit")
        args = ("cat-file", "commit", "--end-of-options", sha)
        result = await self._context.local(self._path, args, stdout_limit=COMMIT_BYTES)
        if result.stdout_over:
            raise MirrorFailed("bad_object")
        return commit_of(sha, result.stdout)

    async def _log(self, sha: str, limit: int) -> tuple[CommitInfo, ...]:
        await self._expect(sha, "commit")
        args = ("rev-list", "--first-parent", f"--max-count={limit}", "--end-of-options", sha)
        ids = log_ids(await self._listing(args), sha)
        stdin = "".join(f"{item}\n" for item in ids).encode("ascii")
        batch = await self._context.local(
            self._path, ("cat-file", "--batch"), stdin=stdin, stdout_limit=LISTING_BYTES
        )
        if batch.stdout_over:
            raise MirrorFailed("too_many")
        bodies = batch_bodies(batch.stdout, ids, COMMIT_BYTES)
        commits = tuple(commit_of(item, body) for item, body in zip(ids, bodies, strict=True))
        return first_parent_chain(commits, sha, limit)

    async def _listing(self, args: tuple[str | bytes, ...]) -> bytes:
        result = await self._context.local(self._path, args, stdout_limit=LISTING_BYTES)
        if result.stdout_over:
            raise MirrorFailed("too_many")
        return result.stdout

    async def _tree(self, sha: str) -> tuple[TreeEntry, ...]:
        await self._expect(sha, "commit")
        args = ("ls-tree", "-r", "-z", "-l", "--full-tree", "--end-of-options", sha)
        return tree_entries(await self._listing(args))

    async def _changes(self, old: str, new: str) -> tuple[TreeChange, ...]:
        await self._expect(old, "commit")
        await self._expect(new, "commit")
        args = (
            "diff-tree",
            "-r",
            "-z",
            "-M",
            "--raw",
            "--no-abbrev",
            "--no-commit-id",
            "--no-ext-diff",
            "--no-textconv",
            "--end-of-options",
            old,
            new,
        )
        return tree_changes(await self._listing(args))

    async def _blob(self, sha: str, limit: int) -> bytes | _OverBound:
        await self._expect(sha, "blob")
        sized = await self._context.local(self._path, ("cat-file", "-s", "--end-of-options", sha))
        text = sized.stdout.strip()
        if not text.isdigit():
            raise MirrorFailed("git")
        if int(text) > limit:
            return _OverBound()
        args = ("cat-file", "blob", "--end-of-options", sha)
        result = await self._context.local(self._path, args, stdout_limit=limit)
        if result.stdout_over:
            return _OverBound()
        return result.stdout

    async def _read_path(self, sha: str, path: bytes, limit: int) -> bytes | _OverBound | None:
        await self._expect(sha, "commit")
        args = ("ls-tree", "-z", "-l", "--full-tree", "--end-of-options", sha, "--", path)
        result = await self._context.local(self._path, args, stdout_limit=64 * 1024)
        if result.stdout_over:
            raise MirrorFailed("too_many")
        for mode, kind, entry_sha, _size, entry_path in entry_records(result.stdout):
            if entry_path == path:
                if kind == b"blob" and mode in REGULAR_FILE_MODES:
                    return await self._blob(entry_sha, limit)
                return None
        return None
