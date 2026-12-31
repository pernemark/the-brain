"""Helpers of the history tests (``docs/work/M12-106.md`` criteria 10 to 16). Synthetic only.

Every item is in the collection ``A``, whose history the fake backend names. The link of a capture
carries a commit in its path, as a source that pins links into a history gives it.
"""

from __future__ import annotations

import json
from typing import Any

from tests.core.engine_support import Rig
from tests.mcp.older_support import BEFORE, Readers, extract

HOME = "A"


def pinned(commit: str, ext: str = "a") -> str:
    """A link of one of the Git forms: an older revision keeps the commit of its own link."""
    return f"https://github.com/octo/docs/blob/{commit.rjust(40, '0')}/{ext}.txt"


def hold(rig: Rig, ext: str, history: str | None, commit: str, collection: str = HOME) -> None:
    """A new item that the source gives with a link into ``history``."""
    rig.backend.collection(collection, f"Collection {collection}")
    name(rig, history, collection)
    rig.backend.links[ext] = pinned(commit, ext)
    content = f"{ext} at {commit}".encode()
    rig.backend.add(
        ext, f"{ext}.txt", content, principals=[rig.principal("g")], collection=collection
    )


def name(rig: Rig, history: str | None, collection: str = HOME) -> None:
    """What every later batch and listing names for the collection; None names nothing."""
    if history is None:
        rig.backend.histories.pop(collection, None)
    else:
        rig.backend.histories[collection] = history


def edit(rig: Rig, ext: str, commit: str) -> None:
    rig.backend.links[ext] = pinned(commit, ext)
    rig.backend.change(ext, f"{ext} at {commit}".encode())


async def revision(rig: Rig, ext: str, commit: str) -> str:
    """The source revision of the text of ``commit``."""
    for source_revision, link, _ in await rig.rows(
        "SELECT r.source_revision, r.canonical_url, r.link_history FROM asset_revisions r "
        "JOIN assets a ON a.id = r.asset_id WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        ext,
    ):
        if link == pinned(commit, ext):
            return str(source_revision)
    raise AssertionError("no revision has this link")


async def cited(seen: Readers, ext: str, older: str | None = None, who: str = BEFORE) -> Any:
    """The citation of the one result, over HTTP and both MCP modes."""
    await extract(seen.rig)
    found = json.loads(await seen.body(who, ext, older))
    assert found["status"] == "ok", found["status"]
    (result,) = found["results"]
    return result["citation"]


async def stored(rig: Rig, ext: str = HOME) -> tuple[str | None, str | None]:
    """``history`` and ``history_listed`` of a collection."""
    ((history, listed),) = await rig.rows(
        "SELECT history, history_listed FROM collections WHERE source_id = %s AND external_id = %s",
        rig.source_id,
        ext,
    )
    return history, listed


async def asked(rig: Rig) -> list[tuple[str, str]]:
    """(state, idempotency_key) of the reconcile jobs that a new history asked for."""
    return [
        (str(state), str(key))
        for state, key in await rig.rows(
            "SELECT state, idempotency_key FROM jobs WHERE kind = 'reconcile' "
            "AND payload->>'source_id' = %s AND idempotency_key LIKE '%%:history:%%' "
            "ORDER BY created_at, idempotency_key",
            str(rig.source_id),
        )
    ]
