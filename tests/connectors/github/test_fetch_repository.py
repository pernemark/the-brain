"""M05-3 criterion 6: ``fetch`` of a repository item (decision 8). Synthetic fixtures."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.connectors.github.item_fetch import REPOSITORY_MEDIA_TYPE as MEDIA_TYPE
from brain.connectors.github.repository_policy import revision
from brain.core.connector_api import (
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    Source,
    SourceLimits,
)
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.git_support import (
    GitRig,
    git_run,
    git_url,
    name_of,
    repository,
)
from tests.connectors.github.rest_support import Reads
from tests.connectors.github.sync_support import (
    START,
    StubClient,
    answer,
    config,
    ok,
    record,
    ref,
    repo_url,
    run,
    stub_connector,
)
from tests.core.git_support import need_git

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-GH-DESC"
DROPPED_LIMIT = (("X-RateLimit-Remaining", "0\x01"), ("Retry-After", "5\x01"))


async def mirrored(tmp_path: Path, exchanges: list[Exchange]) -> GitRig:
    """A source whose mirror ``r1001`` exists (M05-4 decision 10: ``ItemGone`` removes it)."""
    need_git()
    await repository(tmp_path / "1001.git", [{b"a.md": b"synthetic\n"}])
    url = git_url(name_of(1001))
    built = git_run(tmp_path, exchanges, {url: tmp_path / "1001.git"})
    await built.store.sync("r1001", url, branches=["main"])
    assert await built.mirror(1001) is not None
    return built


async def test_view() -> None:
    value = record(1001, description=f"A synthetic description {CANARY}")
    built = run([ok(repo_url(1001), value)])
    item = await built.connector.fetch(built.source, ref(1001))
    assert item.content == (
        b"Repository: synthetic-org/synthetic-repo-1001\n"
        b"Default branch: main\n"
        b"Visibility: private\n"
        b"Archived: no\n"
        b"\n"
        b"A synthetic description LEAK-CANARY-GH-DESC"
    )
    assert item.media_type == MEDIA_TYPE == "text/plain; charset=utf-8"
    assert item.title == "synthetic-org/synthetic-repo-1001"
    assert item.path == "synthetic-org/synthetic-repo-1001"
    assert item.canonical_url == "https://github.com/synthetic-org/synthetic-repo-1001"
    assert item.source_revision == revision(value)
    assert item.ref == ItemRef("repo/1001", item.path, item.source_revision)
    assert item.owner is None
    assert item.fetched_at == START
    assert item.untrusted is True
    for text in (item.title, item.path, item.canonical_url, item.source_revision, repr(item)):
        assert CANARY not in text
    assert built.urls() == [repo_url(1001)]


async def test_view_leaves_out_values_of_other_types() -> None:
    value = record(1001, description=None, default_branch=7, visibility=None, archived="yes")
    built = run([ok(repo_url(1001), value)])
    item = await built.connector.fetch(built.source, ref(1001))
    assert item.content == b"Repository: synthetic-org/synthetic-repo-1001\n"


@pytest.mark.parametrize("status", [404, 410])
async def test_gone(tmp_path: Path, status: int) -> None:
    built = await mirrored(tmp_path, [answer(repo_url(1001), status)])
    with pytest.raises(ItemGone):
        await built.connector.fetch(built.source, ref(1001))
    assert await built.mirror(1001) is None


@pytest.mark.parametrize("owner_id", [999, True, "500", None])
async def test_transferred_out_is_gone(tmp_path: Path, owner_id: Any) -> None:
    built = await mirrored(tmp_path, [ok(repo_url(1001), record(1001, owner_id=owner_id))])
    with pytest.raises(ItemGone):
        await built.connector.fetch(built.source, ref(1001))
    assert await built.mirror(1001) is None


@pytest.mark.parametrize("record_id", [1002, True, "1001", None])
async def test_other_id_is_gone(tmp_path: Path, record_id: Any) -> None:
    built = await mirrored(tmp_path, [ok(repo_url(1001), record(1001) | {"id": record_id})])
    with pytest.raises(ItemGone):
        await built.connector.fetch(built.source, ref(1001))
    assert await built.mirror(1001) is None


async def test_not_an_object_is_gone(tmp_path: Path) -> None:
    built = await mirrored(tmp_path, [ok(repo_url(1001), [record(1001)])])
    with pytest.raises(ItemGone):
        await built.connector.fetch(built.source, ref(1001))
    assert await built.mirror(1001) is None


@pytest.mark.parametrize("value", ["repo/07", "file/1", "repo/1001/x"])
async def test_unknown_id_is_gone_without_request(value: str) -> None:
    built = run([])
    with pytest.raises(ItemGone):
        await built.connector.fetch(built.source, ItemRef(value))
    assert built.urls() == []


@pytest.mark.parametrize("headers", [(), DROPPED_LIMIT], ids=["plain", "limit-dropped"])
async def test_403_is_denied_never_gone(
    tmp_path: Path, headers: tuple[tuple[str, str], ...]
) -> None:
    built = await mirrored(tmp_path, [answer(repo_url(1001), 403, headers)])
    with pytest.raises(ItemDenied) as raised:
        await built.connector.fetch(built.source, ref(1001))
    assert not isinstance(raised.value, ItemGone)
    assert await built.mirror(1001) is not None


async def test_too_large() -> None:
    built = run([ok(repo_url(1001), record(1001))], max_item_bytes=100)
    with pytest.raises(ItemTooLarge) as raised:
        await built.connector.fetch(built.source, ref(1001))
    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None


def _limited(max_item_bytes: int) -> Source:
    return Source(
        uuid4(),
        "github",
        config(),
        Reads().reader(),
        SourceLimits(max_item_bytes),
    )


async def test_text_cleaned() -> None:
    value = record(1001, description="a\x00b\ud800c", default_branch="ma\x00in")
    built = run([ok(repo_url(1001), value)])
    item = await built.connector.fetch(built.source, ref(1001))
    assert item.content.endswith("\n\nab\ufffdc".encode())
    assert b"Default branch: main\n" in item.content
    assert b"\x00" not in item.content
    head = b"Repository: synthetic-org/synthetic-repo-1001\nDefault branch: main\n"
    head += b"Visibility: private\nArchived: no\n\n"
    long = record(1001, description="\u00e9" * 1000)
    stub = StubClient({("repositories", 1001): long}, {})
    limit = len(head) + 11  # five two-byte characters and one byte of a sixth
    item = await stub_connector(stub).fetch(_limited(limit), ref(1001))
    assert item.content == head + ("\u00e9" * 5).encode()
    item.content.decode("utf-8")


async def test_no_etag_sent() -> None:
    etag = (("ETag", '"synthetic-etag-1"'),)
    built = run([ok(repo_url(1001), record(1001), etag, times=2)])
    await built.connector.fetch(built.source, ref(1001))
    await built.connector.fetch(built.source, ref(1001))
    assert len(built.transport.sent) == 2
    for hop in built.transport.sent:
        assert hop.header("If-None-Match") is None
