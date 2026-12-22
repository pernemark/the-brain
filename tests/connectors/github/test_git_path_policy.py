"""M05-4 criterion 1: ids, paths and escapes (decision 2). Synthetic repositories only."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github import item_ids_policy as item_ids
from brain.connectors.github.sync_config_policy import parse_settings
from brain.core.connector_api import (
    MAX_KEY_BYTES,
    MAX_TITLE_BYTES,
    Change,
    DiscoveredItem,
    ItemGone,
    ItemRef,
    Mirror,
    MirrorStore,
    PermissionUnknown,
    text_ok,
)
from tests.connectors.github.git_support import (
    GHES_API,
    WEB,
    git,  # noqa: F401
    git_run,
    git_url,
    items_of,
    listing,
    name_of,
    repository,
)
from tests.connectors.github.sync_support import config, ok, record, repo_url

pytestmark = pytest.mark.anyio
SHA = "a" * 40
FULL = "synthetic-org/synthetic-repo-7"
ESCAPES = [
    (b"a b", "a%20b"),
    (b"a%b", "a%25b"),
    (b"a\\b", "a%5Cb"),
    (b"C:x", "C%3Ax"),
    (b"...", "%2E%2E%2E"),
    (b".github/x", ".github/x"),
    (b"x/..y", "x/..y"),
    ("ü".encode(), "%C3%BC"),
    (b"\xff", "%FF"),
    (b"a\nb", "a%0Ab"),
    ("a\u00a0b".encode(), "a%C2%A0b"),
    ("a\u2215b".encode(), "a%E2%88%95b"),
    ("\uff21".encode(), "%EF%BC%A1"),
    ("a\u200db".encode(), "a%E2%80%8Db"),
    (b"*", "%2A"),
    (b":(glob)x", "%3A%28glob%29x"),
]
NON_CANONICAL = [
    "repo/7/file/a%2fb",
    "repo/7/file/%41",
    "repo/7/file/a%",
    "repo/7/file/%G0",
    "repo/07/file/a",
    "repo/7/file/",
    "repo/7/file//a",
    "repo/7/commit/" + "ABC" + "D" * 37,
    "repo/7/commit/" + "a" * 39,
    "repo/7/tree/",
    "repo/7/blob/a",
]
DOT_SEGMENTS = [
    "repo/7/file/%2E%2E",
    "repo/7/file/a/%2E/b",
    "repo/7/file/a/%2E%2E/b",
    "repo/7/file/a/%00",
]


def test_escape_round_trip() -> None:
    rng = random.Random(4)
    alphabet = list(range(1, 256))
    seen: dict[str, bytes] = {}
    for _ in range(4000):
        size = rng.randint(1, 24)
        sample = bytes(rng.choice(alphabet) for _ in range(size))
        escaped = paths.escape(sample)
        assert escaped.isascii()
        assert paths.unescape(escaped) == sample
        assert paths.escape(paths.unescape(escaped) or b"") == escaped
        assert seen.setdefault(escaped, sample) == sample  # injective over the sample
    for sample in (b"%", b"%%", b"%25", b"a%2Fb", b"%2E"):
        assert paths.unescape(paths.escape(sample)) == sample


@pytest.mark.parametrize(("raw", "escaped"), ESCAPES)
def test_escape_cases(raw: bytes, escaped: str) -> None:
    assert paths.escape(raw) == escaped
    assert paths.unescape(escaped) == raw


@pytest.mark.parametrize(("raw", "escaped"), ESCAPES)
def test_path_passes_contract(raw: bytes, escaped: str) -> None:
    external_id, reason = paths.file_item(7, raw)
    assert reason is None
    assert external_id == f"repo/7/file/{escaped}"
    path = paths.file_path(FULL, raw)
    item = DiscoveredItem(ItemRef(external_id, path, "git:" + SHA), "repo/7", "available")
    change = Change(
        "added", external_id, "gh1:" + SHA, path, "git:" + SHA, paths.file_title(raw), "repo/7"
    )
    for text in (external_id, path, paths.file_title(raw), item.ref.external_id, change.path):
        assert text_ok(text, MAX_KEY_BYTES if text == external_id else 16384)
    parsed = item_ids.parse(external_id)
    assert parsed is not None
    assert parsed.form == "file"
    assert parsed.path == raw


@pytest.mark.parametrize("value", NON_CANONICAL)
def test_non_canonical_refused(value: str) -> None:
    assert item_ids.parse(value) is None


def test_long_path_digest_id() -> None:
    prefix = len("repo/1001/file/")
    fits = b"/".join([b"d" * 200] * 9) + b"/" + b"f" * (MAX_KEY_BYTES - prefix - 9 * 201)
    external_id, reason = paths.file_item(1001, fits)
    assert reason is None
    assert len(external_id) == MAX_KEY_BYTES
    longer, reason = paths.file_item(1001, fits + b"g")
    assert reason == paths.PATH_TOO_LONG
    assert longer.startswith("repo/1001/file-sha256/")
    assert len(longer) == 22 + 64
    escaped = b"%" * ((MAX_KEY_BYTES - prefix) // 3)
    assert paths.file_item(1001, escaped)[1] is None
    assert paths.file_item(1001, escaped + b"%")[1] == paths.PATH_TOO_LONG


@pytest.mark.usefixtures("git")
async def test_long_path_listed_and_fetched(tmp_path: Path) -> None:
    """Through the store: the longest file id is ``available`` and fetched (its link falls back
    to the commit's, the core's URL bound); one byte more is the ``file-sha256`` item,
    ``skipped`` with ``path_too_long``."""
    prefix = len("repo/1001/file/")
    fits = b"/".join([b"d" * 200] * 9) + b"/" + b"f" * (MAX_KEY_BYTES - prefix - 9 * 201)
    over = fits + b"g"  # one byte more
    await repository(tmp_path / "r.git", [{fits: b"fits\n", over: b"over\n"}])
    value = record(1001)
    built = git_run(
        tmp_path,
        [*listing(value), ok(repo_url(1001), value)],
        {git_url(name_of(1001)): tmp_path / "r.git"},
    )
    found = items_of(await built.connector.discover(built.source), 1001)
    long_id = "repo/1001/file/" + fits.decode()
    assert found[long_id].status == "available"
    digest = paths.digest_id(1001, over)
    assert (found[digest].status, found[digest].reason) == ("skipped", "path_too_long")
    assert found[digest].ref.source_revision.startswith("git:")
    fetched = await built.connector.fetch(built.source, found[long_id].ref)
    assert fetched.content == b"fits\n"
    assert "/commit/" in fetched.canonical_url
    assert paths.MAX_LINK_CHARS == 2048


def test_titles() -> None:
    assert paths.file_title(b"dir/a\x00b.md") == "ab.md"
    assert paths.file_title(b"dir/\xffx") == "\ufffdx"
    assert paths.file_title(b"dir/\x00") == "%00"
    long = "ü".encode() * (MAX_TITLE_BYTES // 2) + b"x"
    title = paths.file_title(long)
    assert len(title.encode()) <= MAX_TITLE_BYTES
    assert title == "ü" * (MAX_TITLE_BYTES // 2)
    odd = b"a" + "ü".encode() * (MAX_TITLE_BYTES // 2)
    assert paths.file_title(odd).encode() == b"a" + "ü".encode() * (MAX_TITLE_BYTES // 2 - 1)
    assert paths.commit_title(b"\nsecond line\n", SHA) == "commit " + SHA[:12]
    assert paths.commit_title(b"first \x00line\nmore", SHA) == "first line"
    assert paths.commit_title(b"\xfe\n", SHA) == "\ufffd"


@pytest.mark.parametrize(
    ("api_url", "origin"),
    [
        ("https://api.github.com", "https://github.com"),
        (GHES_API, "https://ghes.example.test:8443"),
        ("https://ghes.example.test/api/v3", "https://ghes.example.test"),
    ],
)
def test_links(api_url: str, origin: str) -> None:
    settings: Any = parse_settings(config(api_url=api_url))
    assert settings.web_origin == origin
    sha = "0123456789abcdef" * 2 + "01234567"
    link = paths.file_link(settings.web_origin, FULL, sha, b"docs/a b.md")
    assert link == f"{origin}/{FULL}/blob/{sha}/docs/a%20b.md"
    assert ":443" not in link
    assert paths.commit_link(origin, FULL, sha) == f"{origin}/{FULL}/commit/{sha}"
    assert WEB == "https://github.com"


@pytest.mark.parametrize("value", DOT_SEGMENTS)
@pytest.mark.usefixtures("git")
async def test_dot_segments_refused(
    value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert item_ids.parse(value) is None
    touched: list[str] = []

    def spy(name: str) -> Any:
        async def call(*_args: Any, **_kwargs: Any) -> Any:
            touched.append(name)
            raise AssertionError(name)

        return call

    for name in ("open", "sync", "remove"):
        monkeypatch.setattr(MirrorStore, name, spy(name))
    for name in ("head", "read_path", "blob", "tree", "has_commit", "commit"):
        monkeypatch.setattr(Mirror, name, spy(name))
    built = git_run(tmp_path, [])
    with pytest.raises(ItemGone) as gone:
        await built.connector.fetch(built.source, ItemRef(value, "x", "git:" + SHA))
    assert type(gone.value) is ItemGone
    with pytest.raises(PermissionUnknown):
        await built.connector.permissions(built.source, ItemRef(value))
    assert touched == []
    assert built.urls() == []


@pytest.mark.usefixtures("git")
async def test_case_distinct_paths(tmp_path: Path) -> None:
    await repository(tmp_path / "r.git", [{b"A.md": b"upper\n", b"a.md": b"lower\n"}])
    value = record(1001)
    built = git_run(
        tmp_path,
        [*listing(value), ok(repo_url(1001), value, times=2)],
        {git_url(name_of(1001)): tmp_path / "r.git"},
    )
    found = items_of(await built.connector.discover(built.source), 1001)
    assert {"repo/1001/file/A.md", "repo/1001/file/a.md"} <= set(found)
    upper = await built.connector.fetch(built.source, found["repo/1001/file/A.md"].ref)
    lower = await built.connector.fetch(built.source, found["repo/1001/file/a.md"].ref)
    assert (upper.content, lower.content) == (b"upper\n", b"lower\n")
    full = f"synthetic-org/{name_of(1001)}"
    assert (upper.path, lower.path) == (f"{full}/A.md", f"{full}/a.md")
    assert upper.source_revision != lower.source_revision
