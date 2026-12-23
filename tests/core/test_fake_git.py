"""The Git mirror store's fake (M05-7 criterion 13). Synthetic repositories only."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from brain.core.connector_api import Source
from brain.core.connector_errors import FetchRefused, InvalidValue, ResponseTooLarge
from brain.testing.fake_connector import make_source
from brain.testing.fake_git import Commit, Content, add_commits, local_mirrors, make_repository
from tests.core.git_support import SOURCE, git  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
URL = "https://git.test/org/repo.git"
SNAPSHOTS: list[Mapping[bytes, Content]] = [
    {b"README.md": b"synthetic\n"},
    {b"docs/a.md": b"a\n", b"README.md": None},
]


async def test_make_repository_is_deterministic(tmp_path: Path) -> None:
    first = await make_repository(tmp_path / "one.git", SNAPSHOTS)
    second = await make_repository(tmp_path / "two.git", SNAPSHOTS)
    assert first == second
    assert len(first) == 2
    third = await make_repository(tmp_path / "three.git", [Commit(SNAPSHOTS[0], message=b"x\n")])
    assert third[0] != first[0]
    more = await add_commits(tmp_path / "one.git", [{b"b": b"b"}])
    assert len(more) == 1


async def test_only_mapped_urls(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    await make_repository(repo, SNAPSHOTS)
    root = tmp_path / "mirrors"
    root.mkdir()
    store = local_mirrors(SOURCE, root, {URL: repo})
    for url, reason in (
        ("https://git.test/org/other.git", "url"),
        ("https://other.test/org/repo.git", "url"),
        (str(repo), "url"),
        (f"file://{repo}", "scheme"),
        ("http://git.test/org/repo.git", "scheme"),
        ("https://git.test/org/../repo.git", "url"),
    ):
        with pytest.raises(FetchRefused) as info:
            await store.sync("r1", url, branches=["main"])
        assert info.value.reason in (reason, "url", "scheme")
    assert not (root / str(SOURCE) / "r1.git").exists()


async def test_rules_apply_through_the_fake(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"big": b"x" * 100}])
    root = tmp_path / "mirrors"
    root.mkdir()
    store = local_mirrors(SOURCE, root, {URL: repo}, max_item_bytes=1024)
    for key, branches in (("R1", ["main"]), ("r1", ["a..b"]), ("r1", []), ("-x", ["main"])):
        with pytest.raises(InvalidValue):
            await store.sync(key, URL, branches=branches)
    await store.sync("r1", URL, branches=["main"])
    mirror = await store.open("r1")
    assert mirror is not None
    tree = await mirror.tree(ids[0])
    with pytest.raises(ResponseTooLarge):
        await mirror.blob(tree[0].sha, max_bytes=99)
    with pytest.raises(InvalidValue):
        await mirror.blob(tree[0].sha, max_bytes=1025)  # above the source's item limit
    assert await mirror.blob(tree[0].sha, max_bytes=100) == b"x" * 100


class GitConnector:
    """A connector-style user of ``source.mirrors`` (test only)."""

    async def mirror_files(self, source: Source) -> dict[bytes, bytes]:
        heads = await source.mirrors.sync("r1", URL, branches=["main"])
        mirror = await source.mirrors.open("r1")
        assert mirror is not None
        head = heads["main"]
        assert head is not None
        assert await mirror.head("main") == head
        found: dict[bytes, bytes] = {}
        for entry in await mirror.tree(head):
            if entry.kind == "blob":
                found[entry.path] = await mirror.blob(entry.sha, max_bytes=1024)
        await source.mirrors.remove("r1")
        return found


async def test_connector_style_use(tmp_path: Path) -> None:
    repo = tmp_path / "repo.git"
    await make_repository(repo, SNAPSHOTS)
    root = tmp_path / "mirrors"
    root.mkdir()
    source = make_source(mirrors=local_mirrors(SOURCE, root, {URL: repo}))
    assert source.id == SOURCE
    files = await GitConnector().mirror_files(source)
    assert files == {b"docs/a.md": b"a\n"}
    assert await source.mirrors.open("r1") is None
