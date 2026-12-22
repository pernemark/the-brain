"""The mirror store's API as connectors import it (M05-7 criterion 1)."""

from __future__ import annotations

import dataclasses
import inspect
import pickle
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from brain.config import Settings
from brain.core import connector_api, git_mirror, git_reads, git_values
from brain.core.connector_errors import FetchRefused, InvalidValue, MirrorFailed
from brain.core.fetch_values import Credential
from brain.core.secret_refs import Secret
from brain.testing.fake_git import local_mirrors, make_repository
from tests.core.git_support import SOURCE, RecordingRunner, git  # noqa: F401

pytestmark = pytest.mark.anyio
URL = "https://git.test/org/repo.git"
NAMES = (
    "Mirror",
    "MirrorStore",
    "CommitInfo",
    "TreeEntry",
    "TreeChange",
    "MirrorFailed",
    "MIRROR_FAILED_REASONS",
    "MAX_TREE_ENTRIES",
    "MAX_CHANGES",
)


def test_exports() -> None:
    for name in NAMES:
        assert name in connector_api.__all__
    assert connector_api.MirrorStore is git_mirror.MirrorStore
    assert connector_api.Mirror is git_reads.Mirror
    assert connector_api.CommitInfo is git_values.CommitInfo
    assert set(connector_api.MIRROR_FAILED_REASONS) == {
        "unavailable",
        "git",
        "denied",
        "not_found",
        "integrity",
        "busy",
        "storage",
        "too_many",
        "bad_object",
        "unrelated",
    }
    assert connector_api.MAX_TREE_ENTRIES == 1_000_000
    assert connector_api.MAX_CHANGES == 100_000
    # Nothing else of the store: no builder, no transport, no process module.
    for name in ("build_store", "real_mirrors", "open_for_read", "local_mirrors", "Context"):
        assert name not in connector_api.__all__


def test_signatures() -> None:
    sync = inspect.signature(connector_api.MirrorStore.sync)
    assert list(sync.parameters) == [
        "self",
        "key",
        "url",
        "branches",
        "credential",
        "require_related",
    ]
    assert sync.parameters["branches"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sync.parameters["credential"].default is None
    assert sync.parameters["require_related"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sync.parameters["require_related"].default is False
    for name in ("sync", "open", "remove", "keys"):
        assert inspect.iscoroutinefunction(getattr(connector_api.MirrorStore, name))
    assert list(inspect.signature(connector_api.MirrorStore.keys).parameters) == ["self"]
    for name in ("head", "has_commit", "commit", "log", "tree", "changes", "blob", "read_path"):
        assert inspect.iscoroutinefunction(getattr(connector_api.Mirror, name))
    blob = inspect.signature(connector_api.Mirror.blob)
    assert blob.parameters["max_bytes"].kind is inspect.Parameter.KEYWORD_ONLY
    log = inspect.signature(connector_api.Mirror.log)
    assert list(log.parameters) == ["self", "head_sha", "limit"]
    assert log.parameters["limit"].kind is inspect.Parameter.KEYWORD_ONLY
    assert log.parameters["limit"].default is inspect.Parameter.empty


def test_reason_table() -> None:
    table = connector_api.MIRROR_FAILED_REASONS
    assert table["unrelated"] == "the fetched Git history is unrelated to the mirror"
    error = MirrorFailed("unrelated")
    assert error.reason == "unrelated"
    assert str(error) == "the fetched Git history is unrelated to the mirror"


def test_errors() -> None:
    for reason in connector_api.MIRROR_FAILED_REASONS:
        error = MirrorFailed(reason)
        assert error.reason == reason
        assert issubclass(MirrorFailed, connector_api.ConnectorError)
    with pytest.raises(ValueError, match="unknown"):
        MirrorFailed("LEAK-CANARY-REASON")


SHA = "a" * 40
SHA2 = "b" * 40


def test_values_exact_and_quiet() -> None:
    when = datetime(2026, 1, 1, tzinfo=UTC)
    commit = git_values.CommitInfo(SHA, (SHA2,), SHA2, when, b"secret message", b"Name", b"Name")
    entry = git_values.TreeEntry(b"secret/path", "100644", "blob", SHA, 3)
    change = git_values.TreeChange("renamed", b"secret/a", b"secret/b", SHA, SHA2)
    for value in (commit, entry, change):
        assert dataclasses.is_dataclass(value)
        with pytest.raises(dataclasses.FrozenInstanceError):
            value.sha = SHA2  # type: ignore[misc, union-attr]
        for text in (repr(value), str(value)):
            assert b"secret" not in text.encode()
            assert "Name" not in text
    bad_commits: list[dict[str, object]] = [
        {"sha": "HEAD"},
        {"parents": [SHA2]},
        {"tree": "x"},
        {"committed_at": datetime(2026, 1, 1)},
        {"committed_at": datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=1)))},
        {"message": "text"},
        {"author_name": b"x" * (64 * 1024 + 1)},
    ]
    base: dict[str, object] = {
        "sha": SHA,
        "parents": (SHA2,),
        "tree": SHA2,
        "committed_at": when,
        "message": b"m",
        "author_name": b"a",
        "committer_name": b"c",
    }
    for bad in bad_commits:
        with pytest.raises(InvalidValue):
            git_values.CommitInfo(**{**base, **bad})  # type: ignore[arg-type]
    entry_args: tuple[tuple[object, ...], ...] = (
        (b"p", "100644", "blob", SHA, None),
        (b"p", "120000", "symlink", SHA, 3),
        (b"", "100644", "blob", SHA, 3),
        ("p", "100644", "blob", SHA, 3),
        (b"p", "100644", "tree", SHA, None),
        (b"p", "100644", "blob", SHA, True),
    )
    for args in entry_args:
        with pytest.raises(InvalidValue):
            git_values.TreeEntry(*args)  # type: ignore[arg-type]
    change_args: tuple[tuple[object, ...], ...] = (
        ("copied", b"a", b"b", SHA, SHA2),
        ("added", b"a", None, None, SHA),
        ("deleted", None, b"a", SHA, None),
        ("modified", b"a", b"a", "HEAD", SHA),
    )
    for args in change_args:
        with pytest.raises(InvalidValue):
            git_values.TreeChange(*args)  # type: ignore[arg-type]


async def test_invalid_arguments_before_git(git: None, tmp_path: Path) -> None:  # noqa: F811
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}])
    root = tmp_path / "mirrors"
    root.mkdir()
    runner = RecordingRunner()
    store = local_mirrors(SOURCE, root, {URL: repo}, runner=runner)
    assert store.source_id == SOURCE
    assert await store.open("r1") is None
    await store.sync("r1", URL, branches=["main"])
    mirror = await store.open("r1")
    assert mirror is not None
    with pytest.raises(TypeError):
        pickle.dumps(store)
    with pytest.raises(TypeError):
        pickle.dumps(mirror)
    runner.calls.clear()

    class Text(str):
        pass

    bad_calls = [
        lambda: store.sync("R1", URL, branches=["main"]),
        lambda: store.sync(Text("r1"), URL, branches=["main"]),
        lambda: store.sync("r1", URL, branches="main"),  # type: ignore[arg-type]
        lambda: store.sync("r1", URL, branches=["a..b"]),
        lambda: store.sync("r1", URL, branches=[]),
        lambda: store.open("../r1"),
        lambda: store.remove("r1/x"),
        lambda: mirror.head("HEAD"),
        lambda: mirror.has_commit("HEAD~1"),
        lambda: mirror.commit(ids[0].upper()),
        lambda: mirror.tree(":/x"),
        lambda: mirror.changes(ids[0], "main"),
        lambda: mirror.blob(ids[0], max_bytes=0),
        lambda: mirror.blob(ids[0], max_bytes=True),
        lambda: mirror.blob(ids[0], max_bytes=10**12),
        lambda: mirror.read_path(ids[0], "a", max_bytes=10),  # type: ignore[arg-type]
        lambda: mirror.read_path(ids[0], b"../a", max_bytes=10),
        lambda: mirror.read_path(ids[0], b"a\x00b", max_bytes=10),
        lambda: mirror.read_path("a..b", b"a", max_bytes=10),
    ]
    for call in bad_calls:
        with pytest.raises(InvalidValue):
            await call()  # type: ignore[no-untyped-call]
    assert runner.calls == []
    # A credential of the wrong type or origin is refused before Git runs, too.
    for credential in (
        "token",
        Credential.bearer("https://other.test", Secret("LEAK-CANARY-GIT")),
    ):
        with pytest.raises(FetchRefused) as info:
            await store.sync("r1", URL, branches=["main"], credential=credential)
        assert info.value.reason == "credential"
    assert runner.calls == []


async def test_store_for_purge(
    git: None,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": b"1"}])
    root = tmp_path / "mirrors"
    root.mkdir()
    await local_mirrors(SOURCE, root, {URL: repo}).sync("r1", URL, branches=["main"])
    runner = RecordingRunner()
    monkeypatch.setattr(git_mirror, "_runner", lambda _count: runner)
    settings = Settings.model_validate({"git_mirror_dir": str(root)})
    store = git_mirror.store_for_purge(settings, SOURCE)
    with pytest.raises(MirrorFailed) as info:
        await store.sync("r1", URL, branches=["main"])
    assert info.value.reason == "unavailable"
    with pytest.raises(MirrorFailed) as info:
        await store.sync("r2", URL, branches=["main"], require_related=True)
    assert info.value.reason == "unavailable"
    assert runner.calls == []
    assert not (root / str(SOURCE) / "r2.lock").exists()
    assert await store.keys() == ("r1",)
    mirror = await store.open("r1")
    assert mirror is not None
    assert await mirror.head("main") == ids[0]
    await store.remove("r1")
    assert await store.keys() == ()
    assert await store.open("r1") is None
    for bad in (str(SOURCE), None, 1):
        with pytest.raises(InvalidValue):
            git_mirror.store_for_purge(settings, bad)  # type: ignore[arg-type]
