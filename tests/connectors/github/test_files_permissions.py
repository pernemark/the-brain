"""M05-4 criterion 7: permissions of file, commit and marker items (decision 11; D5).

Permissions read no mirror: these tests run without one (``no_mirrors()``), except where a spy on
the store shows it is untouched. Fixtures: ``fixtures/sync/private_repository.json`` (M05-3) and
``fixtures/files/two_private_repositories.json``, both synthetic.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import unknown_policy as fail
from brain.core.connector_api import ItemRef, Mirror, MirrorStore, PermissionUnknown
from brain.testing.fake_fetch import ReplayTransport, load_exchanges
from tests.connectors.github.sync_support import (
    API,
    collaborator,
    fixture,
    ok,
    permission_exchanges,
    record,
    repo_url,
    run,
)
from tests.connectors.github.test_git_path_policy import DOT_SEGMENTS, NON_CANONICAL

pytestmark = pytest.mark.anyio
FILES = Path(__file__).parent / "fixtures" / "files"
SHA = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "ab" * 32
FORMS = [
    "repo/1001",
    "repo/1001/file/a.md",
    "repo/1001/file/dir/%25weird%20name",
    f"repo/1001/commit/{SHA}",
    f"repo/1001/file-sha256/{DIGEST}",
    "repo/1001/tree",
]
M05_3_SEQUENCE = [
    f"{API}/repositories/1001",
    f"{API}/repositories/1001/collaborators?affiliation=all&per_page=100",
    f"{API}/repositories/1001/collaborators?affiliation=all&per_page=100&page=2",
    f"{API}/repositories/1001/teams?per_page=100",
    f"{API}/orgs/synthetic-org",
    f"{API}/orgs/synthetic-org/teams?per_page=100",
]


async def test_same_evidence_as_repository() -> None:
    exchanges = [exchange for _ in FORMS for exchange in fixture("private_repository.json")]
    built = run(ReplayTransport(exchanges))
    principals = []
    for count, value in enumerate(FORMS, start=1):
        evidence = await built.connector.permissions(built.source, ItemRef(value))
        principals.append(evidence.principal_strings())
        assert built.urls() == M05_3_SEQUENCE * count
    assert all(found == principals[0] for found in principals)
    assert principals[0]
    built.transport.assert_all_used()


async def test_id_selects_repository() -> None:
    exchanges = [
        exchange
        for _ in range(3)
        for exchange in load_exchanges(FILES / "two_private_repositories.json")
    ]
    built = run(exchanges)
    for value, users in (
        ("repo/1001/file/same.md", [7, 8]),
        ("repo/1002/file/same.md", [70, 80]),
        (f"repo/1001/commit/{SHA}", [7, 8]),
        (f"repo/1002/commit/{SHA}", [70, 80]),
        ("repo/1001/file/repo/1002", [7, 8]),  # a later segment never chooses the repository
        ("repo/1002/file/1001", [70, 80]),
    ):
        evidence = await built.connector.permissions(built.source, ItemRef(value))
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
        await built.connector.permissions(built.source, ItemRef(value))
    assert str(raised.value) == fail.ITEM_ID
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert built.urls() == []


async def test_reads_no_mirror(monkeypatch: pytest.MonkeyPatch) -> None:
    touched: list[str] = []
    for cls in (MirrorStore, Mirror):
        for name in [n for n in vars(cls) if not n.startswith("_")]:
            if callable(getattr(cls, name)):

                def spy(*_args: Any, _name: str = name, **_kwargs: Any) -> Any:
                    touched.append(_name)
                    raise AssertionError("permissions read a mirror")

                monkeypatch.setattr(cls, name, spy)
    exchanges = [exchange for _ in FORMS for exchange in fixture("private_repository.json")]
    built = run(exchanges)  # the source has no_mirrors()
    for value in FORMS:
        await built.connector.permissions(built.source, ItemRef(value))
    assert touched == []


async def test_no_cache_between_calls() -> None:
    value = record(1001)
    first = permission_exchanges(1001, value, [collaborator(7), collaborator(8)], [])
    second = permission_exchanges(1001, value, [collaborator(7)], [])
    built = run(ReplayTransport([*first, *second]))
    before = await built.connector.permissions(built.source, ItemRef("repo/1001/file/a.md"))
    after = await built.connector.permissions(built.source, ItemRef("repo/1001/file/b.md"))
    assert before.principal_strings() == ["github:user/github.com/7", "github:user/github.com/8"]
    assert after.principal_strings() == ["github:user/github.com/7"]
    assert len(built.urls()) == 6
    built.transport.assert_all_used()


@pytest.mark.parametrize("kind", ["issue", "pull"])
async def test_thread_forms_bound(kind: str) -> None:
    """M05-8: the thread forms go to the thread binding, never straight to the repository's
    evidence. A record bound to another repository (an issue moved away with its number kept, or
    a pull request of another base) is unknown, and no evidence request is made."""
    moved: dict[str, Any] = {"id": 900_005, "number": 5, "state": "open"}
    if kind == "issue":
        moved["repository_url"] = f"{API}/repos/synthetic-org/synthetic-repo-1002"
    else:
        moved["base"] = {"repo": {"id": 1002}}
        moved["issue_url"] = f"{API}/repos/synthetic-org/synthetic-repo-1002/issues/5"
    resource = "issues" if kind == "issue" else "pulls"
    exchanges = [
        ok(repo_url(1001), record(1001)),
        ok(f"{API}/repositories/1001/{resource}/5", moved),
        *fixture("private_repository.json"),
    ]
    built = run(exchanges)
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ItemRef(f"repo/1001/{kind}/5"))
    assert str(raised.value) == fail.THREAD
    assert built.urls() == [repo_url(1001), f"{API}/repositories/1001/{resource}/5"]
    assert not any("collaborators" in url for url in built.urls())
