"""Whether GitHub still gives items as they were read (``docs/work/M05-24.md``; the contract's
``StillGives``). Every yes rests on an answer asked in this call and on the ref's revision and path;
whatever cannot be told is a no.

- **A file or a commit** (also a ``file-sha256`` id) is read from the mirror at ``head``, the head
  its last sync installed (``Mirror.synced``). It is never synced or written here. The head holds
  a file's path with exactly the ref's blob (one ``tree`` for the call), or the commit is among the
  items of ``tree_listing`` (the first parents, one ``log``). Then GitHub says whether ``head`` is
  still part of the default branch, at most two requests for a repository and call: the first entry
  of ``GET /repositories/{id}/commits?per_page=1`` is ``head``; else
  ``GET /repositories/{id}/compare/{head}...{tip}`` says ``identical`` or ``ahead``
  (``per_page=1&page=2``: the changed files are only on the first page). No branch is named. The
  repository's record is not read: that a repository is denied or disabled is GitHub's answer to
  these two requests. That the repository still has the ``<login>/<name>`` of the ref's path is
  stated by the same first entry: its ``url`` is exactly the commit's under that name. A renamed
  or transferred repository is a no, also at the same blob.
- **The repository's item and the tree marker** are given when the record, read now (one request),
  is in scope and has the ref's complete revision. The kept record is not used.
- **An issue or a pull request** is given when its record, read now (one request), has the ref's
  revision. It is bound as in ``thread_reads`` to the ``<login>/<name>`` of the ref's path, which
  the record itself has to state: a renamed or transferred repository is a no. A pull request's
  ``base.repo`` states its owner and that it is not disabled too.

The path of a ref is compared in every case, its ``<login>/<name>`` too.

A 403, 404 or 410, or a record that does not bind, says less than the evidence ``kept_evidence``
may hold, so the repository's kept pair is dropped. Nothing else here uses or drops it. An error of
one request is a no for what depends on it and nothing else; only ``RateLimited`` and a cancellation
leave, so there is never a partial answer for a limit. Nothing is logged here.
"""

from __future__ import annotations

from collections.abc import Awaitable

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github import repository_policy as repos
from brain.connectors.github import thread_policy as threads
from brain.connectors.github.git_target_policy import mirror_key
from brain.connectors.github.inventory import RestApi
from brain.connectors.github.item_fetch import in_scope
from brain.connectors.github.item_ids_policy import ItemId, parse
from brain.connectors.github.kept_evidence import KeptEvidence
from brain.connectors.github.rest_values import ApiObject
from brain.connectors.github.sync_config_policy import SyncSettings, login_ok
from brain.connectors.github.thread_policy import ThreadId
from brain.connectors.github.thread_reads import issue_url_of
from brain.connectors.github.thread_view_policy import text_digest
from brain.connectors.github.tree_listing import COMMIT_WINDOW
from brain.core.connector_api import (
    ItemDenied,
    ItemGone,
    ItemRef,
    Mirror,
    MirrorStore,
    RateLimited,
)

STILL_PART = ("identical", "ahead")
_RESOURCE = {"issue": "issues", "pull": "pulls"}
Asked = list[tuple[ItemRef, ItemId]]


async def still_given(
    kept: KeptEvidence,
    mirrors: MirrorStore,
    client: RestApi,
    settings: SyncSettings,
    refs: tuple[ItemRef, ...],
) -> frozenset[str]:
    """The ids of the ``refs`` GitHub still gives (module docstring)."""
    repositories: dict[int, Asked] = {}
    for ref in refs:
        item = parse(ref.external_id)
        if item is not None:
            repositories.setdefault(item.repository_id, []).append((ref, item))
    given: set[str] = set()
    for repository_id, asked in repositories.items():
        history: Asked = []
        records: Asked = []
        for ref, item in asked:
            if item.form == "issue" or item.form == "pull":
                thread = ThreadId(item.form, repository_id, item.number)
                work = _thread(kept, client, settings, thread, ref)
                given |= await _answer(kept, repository_id, work)
            elif item.form == "repo" or item.form == "tree":
                records.append((ref, item))
            else:
                history.append((ref, item))
        if history:
            work = _history(kept, mirrors, client, settings.api.base, repository_id, history)
            given |= await _answer(kept, repository_id, work)
        if records:
            work = _records(kept, client, settings, repository_id, records)
            given |= await _answer(kept, repository_id, work)
    return frozenset(given)


async def _answer(kept: KeptEvidence, repository_id: int, work: Awaitable[set[str]]) -> set[str]:
    """What ``work`` gives; nothing for any error but a rate limit."""
    try:
        return await work
    except RateLimited:
        raise
    except (ItemGone, ItemDenied):
        kept.drop(repository_id)
    except Exception:  # unreadable, unavailable, no mirror to read: a no, never a yes
        pass
    return set()


async def _object(client: RestApi, path: tuple[str | int, ...]) -> dict[str, object] | None:
    answer = await client.get_object(path)
    data = answer.data if type(answer) is ApiObject else None
    return data if type(data) is dict else None


def _repository_name(path: str | None) -> tuple[str, str] | None:
    """``(<login>/<name>, the rest)`` of an item path, or None."""
    parts = (path or "").split("/", 2)
    if len(parts) != 3 or not login_ok(parts[0]) or not repos.name_ok(parts[1]):
        return None
    return f"{parts[0]}/{parts[1]}", parts[2]


async def _tip(client: RestApi, repository_id: int) -> dict[str, object] | None:
    """The first commit of the default branch at GitHub now, or None."""
    answer = await client.get_object(("repositories", repository_id, "commits"), (("per_page", 1),))
    data = answer.data if type(answer) is ApiObject else None
    first = data[0] if type(data) is list and data else None
    if type(first) is not dict:
        return None
    sha = first.get("sha")
    return first if type(sha) is str and paths.sha_ok(sha) else None


async def _part_of_branch(client: RestApi, repository_id: int, head: str, tip: str) -> bool:
    """``head`` and all behind it are part of the default branch, whose head is ``tip``."""
    if tip == head:
        return True
    compared = await client.get_object(
        ("repositories", repository_id, "compare", f"{head}...{tip}"),
        (("per_page", 1), ("page", 2)),
    )
    data = compared.data if type(compared) is ApiObject else None
    status = data.get("status") if type(data) is dict else None
    return type(status) is str and status in STILL_PART


async def _held(mirror: Mirror, head: str, repository_id: int, asked: Asked) -> dict[str, str]:
    """The ids of those files and commits that the mirror's ``head`` holds as the ref says, each
    with the ``<login>/<name>`` of its path."""
    forms = {item.form for _, item in asked}
    entries = await mirror.tree(head) if forms & {"file", "digest"} else ()
    by_path = {entry.path: entry for entry in entries}
    by_digest = (
        {paths.digest_id(repository_id, entry.path): entry for entry in entries}
        if "digest" in forms
        else {}
    )
    commits: set[str] = set()
    if "commit" in forms:
        commits = {info.sha for info in await mirror.log(head, limit=COMMIT_WINDOW)}
    held: dict[str, str] = {}
    for ref, item in asked:
        named = _repository_name(ref.path)
        if named is None:
            continue
        sha: str | None = None
        rest = ""
        if item.form == "commit" and item.sha in commits:
            sha, rest = item.sha, f"commit/{item.sha}"
        elif item.form == "file" and item.path is not None:
            entry = by_path.get(item.path)
            if entry is not None and entry.kind == "blob":
                sha, rest = entry.sha, paths.escape(item.path)
        elif item.form == "digest":
            entry = by_digest.get(ref.external_id)
            if entry is not None and entry.kind == "blob":
                sha, rest = entry.sha, paths.digest_path("", entry.path)[1:]
        if sha is not None and ref.source_revision == paths.revision(sha) and named[1] == rest:
            held[ref.external_id] = named[0]
    return held


async def _history(
    kept: KeptEvidence,
    mirrors: MirrorStore,
    client: RestApi,
    api_base: str,
    repository_id: int,
    asked: Asked,
) -> set[str]:
    mirror = await mirrors.open(mirror_key(repository_id))
    if mirror is None:
        return set()
    head = await mirror.synced()
    if head is None:
        return set()
    held = await _held(mirror, head, repository_id, asked)
    tip = await _tip(client, repository_id) if held else None
    if tip is None:
        return set()
    sha, url = tip["sha"], tip.get("url")
    named: set[str] = set()
    for external_id, full in held.items():
        if type(url) is str and url == f"{api_base}/repos/{full}/commits/{sha}":
            named.add(external_id)
    if len(named) < len(held):  # a record that does not bind says less than the kept pair
        kept.drop(repository_id)
    if not named or not await _part_of_branch(client, repository_id, head, str(sha)):
        return set()
    return named


async def _records(
    kept: KeptEvidence,
    client: RestApi,
    settings: SyncSettings,
    repository_id: int,
    asked: Asked,
) -> set[str]:
    record = await _object(client, ("repositories", repository_id))
    if record is None or not in_scope(record, repository_id, settings):
        kept.drop(repository_id)
        return set()
    described = repos.describe(record, repository_id, settings.web_origin)
    given: set[str] = set()
    for ref, item in asked:
        if item.form == "repo":
            path = described.path if described.usable else None
        else:
            path = paths.tree_path(described.path)
        if ref.source_revision == described.revision and ref.path == path:
            given.add(ref.external_id)
    return given


def _states_owner(record: dict[str, object], full: str, settings: SyncSettings) -> bool:
    """A pull request's ``base.repo`` (its id is bound already) is ``full``, of a configured
    organisation and not disabled."""
    base = record.get("base")
    repo = base.get("repo") if type(base) is dict else None
    if type(repo) is not dict or repo.get("full_name") != full or repo.get("disabled") is not False:
        return False
    owner = repo.get("owner")
    return type(owner) is dict and settings.organisation(owner.get("id")) is not None


async def _thread(
    kept: KeptEvidence,
    client: RestApi,
    settings: SyncSettings,
    thread: ThreadId,
    ref: ItemRef,
) -> set[str]:
    named = _repository_name(ref.path)
    if named is None or ref.path != threads.path(named[0], thread):
        return set()
    full = named[0]
    path = ("repositories", thread.repository_id, _RESOURCE[thread.kind], thread.number)
    record = await _object(client, path)
    if (
        record is None
        or not threads.number_ok(record.get("number"))
        or record.get("number") != thread.number
        or type(issue_url_of(thread, record, settings.api.base, full)) is not str
        or (thread.kind == "pull" and not _states_owner(record, full, settings))
    ):
        kept.drop(thread.repository_id)
        return set()
    digest = text_digest(thread, record, full)
    if ref.source_revision != threads.revision(thread.kind, record, digest):
        return set()
    return {ref.external_id}
