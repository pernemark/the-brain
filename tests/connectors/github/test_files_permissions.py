"""Permissions of file, commit and marker items: M05-4 criterion 7 (decision 11; D5) as the M05-13
amendment changes it, and M05-13 criterion 2 (decision 2).

The repository, commit, tree and thread forms read no mirror. The ``file`` and ``file-sha256``
forms read ``r<id>`` read-only after the record and its owner check, and before the listings:
present is the repository's evidence, absent is ``ItemGone``, cannot tell is ``PermissionUnknown``.
Fixtures: ``fixtures/sync/private_repository.json`` (M05-3) and
``fixtures/files/two_private_repositories.json``, both synthetic; repositories built in the test.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github import unknown_policy as fail
from brain.core.connector_api import (
    ItemDenied,
    ItemGone,
    ItemRef,
    Mirror,
    MirrorFailed,
    PermissionUnknown,
    Source,
)
from brain.testing.fake_fetch import Exchange, ReplayTransport, load_exchanges
from tests.connectors.github.git_support import git, git_run  # noqa: F401
from tests.connectors.github.presence_support import file_ref, mirrored, spy_store
from tests.connectors.github.sync_support import (
    API,
    LISTED,
    Served,
    answer,
    collaborator,
    fixture,
    ok,
    permission_exchanges,
    record,
    repo_url,
    run,
)
from tests.connectors.github.sync_support import ref as repo_ref
from tests.connectors.github.test_git_path_policy import DOT_SEGMENTS, NON_CANONICAL
from tests.connectors.github.test_thread_permissions import bound_exchanges
from tests.connectors.github.thread_support import ALPHA
from tests.connectors.github.thread_support import ref as thread_ref

pytestmark = pytest.mark.anyio
FILES = Path(__file__).parent / "fixtures" / "files"
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_FORMS = ["repo/1001", f"repo/1001/commit/{SHA}", "repo/1001/tree"]
M05_3_SEQUENCE = [
    f"{API}/repositories/1001",
    f"{API}/repositories/1001/collaborators?affiliation=all&per_page=100",
    f"{API}/repositories/1001/collaborators?affiliation=all&per_page=100&page=2",
    f"{API}/repositories/1001/teams?per_page=100",
    f"{API}/orgs/synthetic-org",
    f"{API}/orgs/synthetic-org/teams?per_page=100",
    # team 10 has teams below it: the tree and the teams once more (M05-24 decision 7)
    f"{API}/orgs/synthetic-org/teams?per_page=100",
    f"{API}/repositories/1001/teams?per_page=100",
]
LONG = b"long-" + b"x" * 2100 + b".txt"  # over the id bound: a ``file-sha256`` item
NESTED = b"dir/%weird name"  # escaped as ``dir/%25weird%20name``
PRESENT: dict[bytes, bytes] = {
    b"a.md": b"two or more bytes\n",
    b"empty.md": b"",
    NESTED: b"nested\n",
    LONG: b"over the id bound\n",
}
DIGEST = paths.digest_id(1001, LONG)
FILE_FORMS = [
    "repo/1001/file/a.md",
    "repo/1001/file/empty.md",
    "repo/1001/file/dir/%25weird%20name",
    DIGEST,
]
READS = frozenset({"open", "head", "read_path", "tree"})


def no_credentials(_source: Source, _settings: Any) -> Any:
    raise AssertionError("permissions asked for a Git credential")


def listed(external_id: str) -> ItemRef:
    return ItemRef(external_id, source_revision=LISTED)


def form_ref(value: str, built: Served) -> ItemRef:
    """The ref of ``value``; the repository item's has the revision its listing gives (M05-18)."""
    return repo_ref(1001, built) if value == "repo/1001" else listed(value)


async def test_same_evidence_as_repository() -> None:
    exchanges = [exchange for _ in OTHER_FORMS for exchange in fixture("private_repository.json")]
    built = run(ReplayTransport(exchanges))
    principals = []
    for count, value in enumerate(OTHER_FORMS, start=1):
        built.later()  # each reads for itself (M05-22)
        evidence = await built.connector.permissions(built.source, form_ref(value, built))
        principals.append(evidence.principal_strings())
        assert built.urls() == M05_3_SEQUENCE * count
    assert all(found == principals[0] for found in principals)
    assert principals[0]
    built.transport.assert_all_used()


@pytest.mark.usefixtures("git")
async def test_present_file_same_evidence(tmp_path: Path) -> None:
    """Criterion 2: a ``file`` id (an empty file and a percent-encoded nested path included) and
    a ``file-sha256`` id the head holds give exactly the repository item's evidence, after
    M05-3's request sequence."""
    forms = ["repo/1001", *FILE_FORMS]
    exchanges = [exchange for _ in forms for exchange in fixture("private_repository.json")]
    built = await mirrored(tmp_path, ReplayTransport(exchanges), {1001: PRESENT})
    assert paths.file_id(1001, NESTED) == FILE_FORMS[2]
    principals = []
    for count, value in enumerate(forms, start=1):
        built.later()  # each reads for itself (M05-22)
        evidence = await built.connector.permissions(built.source, form_ref(value, built))
        principals.append((evidence.principal_strings(), evidence.read_at))
        assert built.urls() == M05_3_SEQUENCE * count
    assert principals[0][0]
    assert all(found[0] == principals[0][0] for found in principals)
    built.transport.assert_all_used()


@pytest.mark.usefixtures("git")
async def test_present_file_logs_no_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """M12-61 criterion 1: the presence check reads with a bound of one byte; a larger file is
    present, which is no failure of the mirror."""
    built = await mirrored(tmp_path, fixture("private_repository.json"), {1001: PRESENT})
    caplog.set_level(logging.WARNING)
    evidence = await built.connector.permissions(built.source, file_ref("a.md"))
    assert evidence.principal_strings()
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


@pytest.mark.usefixtures("git")
async def test_present_on_another_branch(tmp_path: Path) -> None:
    """The branch is the record's ``default_branch`` (here not ``main``), read once."""
    value = record(1001, default_branch="trunk")
    exchanges = permission_exchanges(1001, value, [collaborator(7)], [])
    built = await mirrored(tmp_path, exchanges, {1001: PRESENT}, branch="trunk")
    evidence = await built.connector.permissions(built.source, file_ref("a.md"))
    assert evidence.principal_strings() == ["github:user/github.com/7"]
    built.transport.assert_all_used()


@pytest.mark.usefixtures("git")
@pytest.mark.parametrize("value", ["repo/1001/file/gone.md", "repo/1001/file/dir", DIGEST])
async def test_deleted_file_is_gone(tmp_path: Path, value: str) -> None:
    """Criterion 2: a ``file`` id and a ``file-sha256`` id the head does not hold (and a path
    that is a directory there) are ``ItemGone``, with no listing request after the record."""
    held = {b"a.md": b"a\n", b"dir/inner.md": b"i\n"}
    built = await mirrored(tmp_path, [ok(repo_url(1001), record(1001))], {1001: held})
    with pytest.raises(ItemGone) as raised:
        await built.connector.permissions(built.source, listed(value))
    assert type(raised.value) is ItemGone
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert built.urls() == [repo_url(1001)]


CANNOT_TELL = [
    "no-mirror",
    "no-store",
    "branch-missing",
    "branch-refused",
    "read-path-fails",
    "tree-too-many",
    "disabled",
    "branch-not-string",
    "name-unusable",
]


@pytest.mark.usefixtures("git")
@pytest.mark.parametrize("case", CANNOT_TELL)
async def test_cannot_tell_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Criterion 2: whatever cannot tell is ``PermissionUnknown``, never ``ItemGone`` and never
    evidence, with no chain and no listing request."""
    cases: dict[str, dict[str, Any]] = {
        "branch-missing": {"default_branch": "trunk"},  # the mirror holds ``main`` only
        "branch-refused": {"default_branch": "a..b"},
        "disabled": {"disabled": True},
        "branch-not-string": {"default_branch": 7},
        "name-unusable": {"name": "-synthetic-repo-1001"},
    }
    extra = cases.get(case, {})
    value = record(1001, **extra)
    exchanges = permission_exchanges(1001, value, [collaborator(7)], [])
    if case == "no-store":
        built: Any = run(exchanges)  # ``no_mirrors()``: every store call fails
    elif case == "no-mirror":
        built = git_run(tmp_path, exchanges)
    else:
        built = await mirrored(tmp_path, exchanges, {1001: PRESENT})
    ref = listed(DIGEST) if case == "tree-too-many" else file_ref("a.md")

    async def fails(*_args: Any, **_kwargs: Any) -> Any:
        raise MirrorFailed("too_many" if case == "tree-too-many" else "git")

    if case == "read-path-fails":
        monkeypatch.setattr(Mirror, "read_path", fails)
    if case == "tree-too-many":
        monkeypatch.setattr(Mirror, "tree", fails)
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ref)
    assert not isinstance(raised.value, ItemGone)
    marker = case in ("disabled", "branch-not-string", "name-unusable")
    assert str(raised.value) == (fail.FILES if marker else fail.MIRROR)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert built.urls() == [repo_url(1001)]


@pytest.mark.usefixtures("git")
@pytest.mark.parametrize("status", [404, 403])
@pytest.mark.parametrize("value", ["repo/1001/file/a.md", DIGEST])
async def test_gone_and_denied_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, value: str
) -> None:
    """Criterion 2: a 404 and a 403 on the record propagate as before, and no mirror is
    opened."""
    built = await mirrored(tmp_path, [answer(repo_url(1001), status)], {1001: PRESENT})
    touched = spy_store(monkeypatch)
    expected = ItemGone if status == 404 else ItemDenied
    with pytest.raises(expected) as raised:
        await built.connector.permissions(built.source, listed(value))
    if status == 403:
        assert not isinstance(raised.value, ItemGone)
    assert touched == []


@pytest.mark.usefixtures("git")
@pytest.mark.parametrize("value", [*FILE_FORMS, "repo/1001/file/gone.md"])
async def test_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """Criterion 2: only ``open``, ``head``, ``read_path`` and ``tree`` are called, never
    ``sync``, ``remove`` or a credential."""
    exchanges = fixture("private_repository.json")
    built = await mirrored(tmp_path, exchanges, {1001: PRESENT}, git_credentials=no_credentials)
    touched = spy_store(monkeypatch, READS)
    try:
        await built.connector.permissions(built.source, listed(value))
    except ItemGone:
        assert value.endswith("gone.md")
    assert touched[:2] == ["open", "head"]
    assert set(touched) <= READS
    assert len(touched) == 3


async def test_other_forms_read_no_mirror(monkeypatch: pytest.MonkeyPatch) -> None:
    """Criterion 2: the repository, commit and tree forms, and the thread forms, read no
    mirror."""
    touched = spy_store(monkeypatch)
    exchanges: list[Exchange] = [
        exchange for _ in OTHER_FORMS for exchange in fixture("private_repository.json")
    ]
    threads = [bound_exchanges(kind)[0] for kind in ("issue", "pull")]
    built = run([*exchanges, *threads[0], *threads[1]])  # the source has no_mirrors()
    for value in OTHER_FORMS:
        built.later()
        await built.connector.permissions(built.source, form_ref(value, built))
    for kind in ("issue", "pull"):
        built.later()
        evidence = await built.connector.permissions(built.source, thread_ref(kind, 5, ALPHA))
        assert evidence.principal_strings()
    assert touched == []
    built.transport.assert_all_used()


@pytest.mark.usefixtures("git")
async def test_id_selects_repository(tmp_path: Path) -> None:
    exchanges = [
        exchange
        for _ in range(3)
        for exchange in load_exchanges(FILES / "two_private_repositories.json")
    ]
    files = {
        1001: {b"same.md": b"1001\n", b"repo/1002": b"x\n"},
        1002: {b"same.md": b"1002\n", b"1001": b"y\n"},
    }
    built = await mirrored(tmp_path, exchanges, files)
    for value, users in (
        ("repo/1001/file/same.md", [7, 8]),
        ("repo/1002/file/same.md", [70, 80]),
        (f"repo/1001/commit/{SHA}", [7, 8]),
        (f"repo/1002/commit/{SHA}", [70, 80]),
        ("repo/1001/file/repo/1002", [7, 8]),  # a later segment never chooses the repository
        ("repo/1002/file/1001", [70, 80]),
    ):
        built.later()  # each reads for itself (M05-22)
        evidence = await built.connector.permissions(built.source, listed(value))
        assert evidence.principal_strings() == [f"github:user/github.com/{n}" for n in users]
    built.transport.assert_all_used()


UNKNOWN = [
    *NON_CANONICAL,
    *DOT_SEGMENTS,
    "repo/7/file",
    "repo/7/commit/",
    "file/7",
    "repo/7/tree/x",
    "repo/7/issue/05",  # M05-8's thread forms with a non-canonical number
    "repo/7/pull/0",
]


@pytest.mark.parametrize("value", UNKNOWN)
async def test_unknown_forms(value: str) -> None:
    built = run([])
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, listed(value))
    assert str(raised.value) == fail.ITEM_ID
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert built.urls() == []


@pytest.mark.usefixtures("git")
async def test_no_cache_after_the_minute(tmp_path: Path) -> None:
    value = record(1001)
    first = permission_exchanges(1001, value, [collaborator(7), collaborator(8)], [])
    second = permission_exchanges(1001, value, [collaborator(7)], [])
    files = {1001: {b"a.md": b"a\n", b"b.md": b"b\n"}}
    built = await mirrored(tmp_path, ReplayTransport([*first, *second]), files)
    before = await built.connector.permissions(built.source, listed("repo/1001/file/a.md"))
    built.later()
    after = await built.connector.permissions(built.source, listed("repo/1001/file/b.md"))
    assert before.principal_strings() == ["github:user/github.com/7", "github:user/github.com/8"]
    assert after.principal_strings() == ["github:user/github.com/7"]
    assert len(built.urls()) == 6
    built.transport.assert_all_used()


@pytest.mark.parametrize("kind", ["issue", "pull"])
async def test_thread_forms_bound(kind: str) -> None:
    """M05-8: the thread forms go to the thread binding, never straight to the repository's
    evidence. A record bound to another repository (an issue moved away with its number kept, or
    a pull request of another base) is unknown. Its repository is read first, once (M05-22)."""
    moved: dict[str, Any] = {"id": 900_005, "number": 5, "state": "open"}
    if kind == "issue":
        moved["repository_url"] = f"{API}/repos/synthetic-org/synthetic-repo-1002"
    else:
        moved["base"] = {"repo": {"id": 1002}}
        moved["issue_url"] = f"{API}/repos/synthetic-org/synthetic-repo-1002/issues/5"
    resource = "issues" if kind == "issue" else "pulls"
    exchanges = [
        *fixture("private_repository.json"),
        ok(f"{API}/repositories/1001/{resource}/5", moved),
    ]
    built = run(exchanges)
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, listed(f"repo/1001/{kind}/5"))
    assert str(raised.value) == fail.THREAD
    assert built.urls() == [*M05_3_SEQUENCE, f"{API}/repositories/1001/{resource}/5"]
