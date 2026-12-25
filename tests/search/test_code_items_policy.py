"""The Git file convention, archive names and the snapshot id (M08-5 criteria 1 and 2)."""

from __future__ import annotations

import random
from collections.abc import Callable
from uuid import UUID

import pytest

from brain.connectors.github import git_path_policy as github
from brain.connectors.github import item_ids_policy
from brain.core.connector_api import MAX_KEY_BYTES
from brain.search import code_items_policy as items
from brain.search.code_items_policy import CodeFile

SHA = "ab" * 20
REVISION = f"git:{SHA}"
ONE = UUID(int=1)


def corpus() -> list[bytes]:
    """At least 200 synthetic paths."""
    chance = random.Random(85)
    fixed = [
        b"README.md",
        b"src/a b.py",
        b"100%/x%2Fy",
        b"...",
        b"a/..../b",
        b".git-like",
        b"\xff\xfe",
        "åäö/日本語.txt".encode(),
        b"x" * 255,
        b"\n\t\x01/\x7f",
        b"q\"'\\`$(x)",
        b"~-_.",
        b"PK\x03\x04",
    ]
    made = [
        b"/".join(
            bytes(chance.randrange(1, 256) for _ in range(chance.choice((1, 3, 20, 255)))).replace(
                b"/", b"%"
            )
            for _ in range(chance.randrange(1, 4))
        )
        for _ in range(240)
    ]
    return fixed + [path for path in made if github.usable(path)]


def test_the_convention_is_the_connectors() -> None:
    paths = corpus()
    assert len(paths) >= 200
    for path in paths:
        assert items.escape(path) == github.escape(path)
        external_id = github.file_id(7, path)
        found = items.code_id("github", external_id, github.revision(SHA))
        assert found is not None
        assert (found.repo_key, found.path, found.blob_sha) == ("r7", path, SHA)
        assert found.escaped == github.escape(path)
        if len(external_id) <= MAX_KEY_BYTES:
            parsed = item_ids_policy.parse(external_id)
            assert parsed is not None
            assert parsed.path == found.path


def test_what_the_connector_refuses_is_refused() -> None:
    chance = random.Random(58)
    alphabet = "aZ09._~-/% %25%2E%2F%c3%C3é\n"
    for _ in range(3000):
        escaped = "".join(chance.choice(alphabet) for _ in range(chance.randrange(0, 8)))
        external_id = f"repo/7/file/{escaped}"
        parsed = item_ids_policy.parse(external_id)
        found = items.code_id("github", external_id, REVISION)
        named = None if found is None else items.archive_name(found.path)
        if parsed is None:  # an unusable path has a canonical form here, and no archive name
            assert named is None, external_id
        else:
            assert found is not None
            assert found.path == parsed.path


@pytest.mark.parametrize("sha", [SHA, "0" * 64])
def test_accepted_revisions(sha: str) -> None:
    found = items.code_id("github", "repo/12/file/a", f"git:{sha}")
    assert found is not None
    assert (found.repo_key, found.blob_sha) == ("r12", sha)
    assert repr(found) == "<CodeId>"


@pytest.mark.parametrize(
    ("connector_type", "external_id", "revision"),
    [
        ("github", "repo/1/file/%61", REVISION),
        ("github", "repo/1/file/%c3", REVISION),
        ("github", "repo/1/file/a%", REVISION),
        ("github", "repo/1/file/a%2", REVISION),
        ("github", "repo/1/file/a b", REVISION),
        ("github", "repo/1/file/é", REVISION),
        ("github", "repo/1/file/a\n", REVISION),
        ("github", "repo/1/file/", REVISION),
        ("github", "repo/1/file/..", REVISION),
        ("github", f"repo/1/file-sha256/{'0' * 64}", REVISION),
        ("github", f"repo/1/commit/{SHA}", REVISION),
        ("github", "repo/01/file/a", REVISION),
        ("github", "repo/0/file/a", REVISION),
        ("github", f"repo/{2**63}/file/a", REVISION),
        ("github", "repo/1/file/a", f"git:{SHA.upper()}"),
        ("github", "repo/1/file/a", f"git:{SHA[:-1]}"),
        ("github", "repo/1/file/a", f"git:{SHA}\n"),
        ("github", "repo/1/file/a", SHA),
        ("github", "repo/1/file/a", None),
        ("web", "repo/1/file/a", REVISION),
        ("GitHub", "repo/1/file/a", REVISION),
        (None, "repo/1/file/a", REVISION),
        ("github", b"repo/1/file/a", REVISION),
    ],
)
def test_anything_else_is_no_code_file(
    connector_type: object, external_id: object, revision: object
) -> None:
    assert items.code_id(connector_type, external_id, revision) is None


@pytest.mark.parametrize(
    "path", [b"", b"/a", b"a//b", b"a/", b".", b"a/../b", b"./a", b"\xff", b"a\x00b"]
)
def test_paths_no_archive_holds(path: bytes) -> None:
    assert items.archive_name(path) is None


def test_archive_names() -> None:
    assert items.archive_name("å/..x/...".encode()) == "å/..x/..."


# --- the pattern in front of the check of the name (M08-28 criterion 2) --------------------------


def in_full(escaped: str) -> str | None:
    """The archive name of ``escaped`` without the pattern: its path, whether the path is written
    so, and the name of the path."""
    path = items._unescape(escaped)
    if path is None or items.escape(path) != escaped:
        return None
    return items.archive_name(path)


def outcome(name_of: Callable[[str], str | None], escaped: str) -> str | type[Exception] | None:
    """The name, or the error: a character beyond U+00FF is one, and no job writes it."""
    try:
        return name_of(escaped)
    except UnicodeEncodeError as error:
        return type(error)


def the_same(escaped: str) -> bool:
    """Checks one text; whether it is its own name."""
    name = outcome(in_full, escaped)
    assert outcome(items.name_of, escaped) == name, ascii(escaped)
    assert (items._PLAIN.fullmatch(escaped) is not None) == (name == escaped), ascii(escaped)
    return name == escaped


@pytest.mark.parametrize("seed", range(4))
def test_the_pattern_takes_what_is_its_own_name_and_nothing_else(seed: int) -> None:
    chance = random.Random(seed)
    plain = ["a", "Z", "0", "9", "_", "~", "-", ".", ".", ".", "..", "/", "/", "a/"]
    odd = ["%2E", "%2E%2E", "%20", "%25", "%2F", "%00", "%C3%A5", "%FF"]
    odd += ["%", "%2", "%2e", "%zz", "%41", "\n", "\r", "\x00", " ", "å", "日", "\u0660", "\\", ":"]
    counted = {True: 0, False: 0}
    for number in range(20_000):
        texts = plain if number % 2 else plain + odd
        counted[the_same("".join(chance.choices(texts, k=chance.randrange(0, 9))))] += 1
    assert min(counted.values()) > 2_000


@pytest.mark.parametrize(
    ("escaped", "name"),
    [
        ("a", "a"),
        ("src/a-b_c~d.py", "src/a-b_c~d.py"),
        (".git-like/..x/...y", ".git-like/..x/...y"),
        ("a.", "a."),
        ("", None),
        (".", None),
        ("..", None),
        ("...", None),
        ("a/..", None),
        ("a/...", None),
        ("..../a", None),
        ("a/./b", None),
        ("/a", None),
        ("a/", None),
        ("a//b", None),
        ("/", None),
        ("%2E", None),
        ("%2E%2E/a", None),
        ("%2E%2E%2E", "..."),
        ("a/%2E%2E%2E%2E", "a/...."),
        ("a%20b", "a b"),
        ("%C3%A5", "å"),
        ("%41", None),
        ("%c3%a5", None),
        ("%", None),
        ("%FF", None),
        ("%00", None),
        ("a\n", None),
        ("\n", None),
        ("a\nb", None),
        ("a b", None),
        ("å", None),
    ],
)
def test_names_of_escaped_paths(escaped: str, name: str | None) -> None:
    assert items.name_of(escaped) == name
    the_same(escaped)


def test_long_paths_that_nearly_fit() -> None:
    """Longer than any key of the manifest: nothing of the pattern is tried twice."""
    for part in ("a/", "...a/", "a" * 50 + "/", "." * 50 + "a/", "a", "."):
        text = part * (20_000 // len(part))
        for end in ("", "b", "/", ".", "/..", "%", "%2E%2E%2E", "\n", "å"):
            the_same(text + end)


def made(name: str, size: int | None = 1, sha: str = SHA) -> CodeFile:
    return CodeFile(name, name, sha, ONE, ONE, size)


def test_the_snapshot_id_follows_the_files() -> None:
    files = [made("a"), made("b")]
    first = items.snapshot_id(files)
    assert first == items.snapshot_id([made("a", 5), made("b", None)])
    others = [[made("a")], [made("a"), made("c")], [made("a"), made("b", sha="cd" * 20)], []]
    assert len({first, *(items.snapshot_id(other) for other in others)}) == 5


def test_files_are_ordered_by_the_bytes_of_the_escaped_path() -> None:
    names = ["b", "a/b", "a-b", "%C3%A5", "B"]
    assert [file.escaped for file in items.in_order(map(made, names))] == [
        "%C3%A5",
        "B",
        "a-b",
        "a/b",
        "b",
    ]
