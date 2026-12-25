"""Only the core builds a store, and a source holds only its own (M05-7 criterion 2)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.config import Settings
from brain.core import engine_source
from brain.core.catalog import sources
from brain.core.connector_api import Mirror, MirrorStore, Source
from brain.core.connector_errors import FetchFailed, InvalidValue, MirrorFailed
from brain.core.engine_source import Loaded, source_for
from brain.core.fetch_client import Fetcher, no_network
from brain.core.git_mirror import _NoRemote, no_mirrors, open_for_read, real_mirrors
from brain.core.secret_refs import no_secrets
from brain.testing.fake_connector import make_source
from brain.testing.fake_fetch import replay_fetcher
from brain.testing.fake_git import local_mirrors, make_repository
from tests.core.git_support import (
    HOST,
    OTHER_SOURCE,
    SOURCE,
    RecordingRunner,
    entry,
    git,  # noqa: F401
    pinned,
)

pytestmark = pytest.mark.anyio
URL = "https://git.test/org/repo.git"


async def test_default_store_is_unavailable_without_touching_the_disk(tmp_path: Path) -> None:
    source = make_source()
    assert type(source.mirrors) is MirrorStore
    assert source.mirrors.source_id == source.id
    assert not source.mirrors.available
    for call in (
        source.mirrors.open("r1"),
        source.mirrors.remove("r1"),
        source.mirrors.sync("r1", URL, branches=["main"]),
    ):
        with pytest.raises(MirrorFailed) as info:
            await call
        assert info.value.reason == "unavailable"
    plain = Source(uuid4(), "fake", {}, no_secrets())
    assert plain.mirrors.source_id == plain.id
    assert not plain.mirrors.available
    assert "mirror" not in repr(plain).lower()
    assert list(tmp_path.iterdir()) == []


def test_source_refuses_another_sources_store_or_fetcher(tmp_path: Path) -> None:
    ours = local_mirrors(SOURCE, tmp_path, {})
    theirs = local_mirrors(OTHER_SOURCE, tmp_path, {})
    assert Source(SOURCE, "fake", {}, no_secrets(), mirrors=ours).mirrors is ours
    for bad in (theirs, no_mirrors(OTHER_SOURCE)):
        with pytest.raises(InvalidValue):
            Source(SOURCE, "fake", {}, no_secrets(), mirrors=bad)

    class Lookalike(MirrorStore):
        pass

    for wrong in (Lookalike(SOURCE, None), object(), None, "store"):
        with pytest.raises(InvalidValue):
            Source(SOURCE, "fake", {}, no_secrets(), mirrors=wrong)  # type: ignore[arg-type]
    other_fetcher = replay_fetcher([], source_id=OTHER_SOURCE)
    with pytest.raises(InvalidValue):
        Source(SOURCE, "fake", {}, no_secrets(), fetcher=other_fetcher)
    assert Source(SOURCE, "fake", {}, no_secrets(), fetcher=no_network()).fetcher.source_id is None


def test_store_must_pin_through_the_sources_own_fetcher(tmp_path: Path) -> None:
    rig = pinned(tmp_path, allow=[entry(HOST, 443)])
    assert rig.fetcher.source_id == SOURCE
    Source(SOURCE, "fake", {}, no_secrets(), fetcher=rig.fetcher, mirrors=rig.store)
    another = replay_fetcher([], source_id=SOURCE)
    with pytest.raises(InvalidValue):
        Source(SOURCE, "fake", {}, no_secrets(), fetcher=another, mirrors=rig.store)
    with pytest.raises(InvalidValue):
        Source(SOURCE, "fake", {}, no_secrets(), mirrors=rig.store)  # the no-network fetcher


async def test_pin_only_through_the_sources_fetcher(tmp_path: Path) -> None:
    """The store obtains its ``PinnedTarget`` only from ``source.fetcher.pin`` (carry-over 7)."""
    asked: list[tuple[str, int]] = []
    rig = pinned(tmp_path, allow=[entry(HOST, 8443)], answers={})
    original = Fetcher.pin

    async def spy(self: Fetcher, host: str, port: int) -> Any:
        asked.append((host, port))
        assert self is rig.fetcher
        return await original(self, host, port)

    runner = RecordingRunner()
    store = real_mirrors(rig.settings, SOURCE, rig.fetcher, runner)
    source = Source(SOURCE, "fake", {}, no_secrets(), fetcher=rig.fetcher, mirrors=store)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Fetcher, "pin", spy)
        with pytest.raises(FetchFailed) as info:
            await source.mirrors.sync("r1", "https://git.test:8443/org/repo.git", branches=["m"])
    assert asked == [("git.test", 8443)]
    assert rig.resolver.calls == [("git.test", 8443)]
    assert info.value.reason == "dns"  # the fake resolver has no answer
    assert runner.calls == []


def test_make_source_takes_the_id_it_is_given(tmp_path: Path) -> None:
    fetcher = replay_fetcher([], source_id=SOURCE)
    assert make_source(fetcher=fetcher).id == SOURCE
    assert make_source(mirrors=local_mirrors(SOURCE, tmp_path, {})).id == SOURCE
    assert make_source(fetcher=fetcher, mirrors=local_mirrors(SOURCE, tmp_path, {})).id == SOURCE
    with pytest.raises(InvalidValue):
        make_source(fetcher=fetcher, mirrors=local_mirrors(OTHER_SOURCE, tmp_path, {}))
    with pytest.raises(InvalidValue):
        make_source(source_id=OTHER_SOURCE, fetcher=fetcher)


def _row(source_id: Any = SOURCE) -> sources.Source:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return sources.Source(source_id, "fake", "synthetic", {}, None, None, True, now, now)


async def test_engine_passes_the_real_store_with_the_rows_fetcher(tmp_path: Path) -> None:
    assert engine_source.mirrors_factory is real_mirrors
    settings = Settings.model_validate({"git_mirror_dir": str(tmp_path)})
    built = await source_for(Loaded(_row(), None), settings)
    assert built.mirrors.source_id == SOURCE
    assert built.mirrors.available
    assert built.mirrors.uses_fetcher(built.fetcher)
    assert built.fetcher.source_id == SOURCE
    unset = await source_for(Loaded(_row(), None), Settings())
    assert unset.mirrors.source_id == SOURCE
    assert not unset.mirrors.available


async def test_open_for_read_gives_reads_only(git: None, tmp_path: Path) -> None:  # noqa: F811
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}])
    root = tmp_path / "mirrors"
    root.mkdir()
    await local_mirrors(SOURCE, root, {URL: repo}).sync("r1", URL, branches=["main"])
    settings = Settings.model_validate({"git_mirror_dir": str(root)})
    mirror = await open_for_read(settings, SOURCE, "r1")
    assert type(mirror) is Mirror
    assert await mirror.head("main") == ids[0]
    assert not hasattr(mirror, "sync")
    assert not hasattr(mirror, "remove")
    assert await open_for_read(settings, OTHER_SOURCE, "r1") is None
    assert await open_for_read(settings, SOURCE, "r2") is None
    with pytest.raises(InvalidValue):
        await open_for_read(settings, str(SOURCE), "r1")  # type: ignore[arg-type]
    # The read-only store's remote reaches nothing.
    with pytest.raises(MirrorFailed):
        await _NoRemote().prepare(URL, None)
