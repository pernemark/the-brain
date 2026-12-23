"""M05-4 criterion 10: no canary leaves through a log, an error, a ``repr`` or a checkpoint.

Each place gets its own canary holding ``LEAK-CANARY-GH``. A file path, a commit message, the owner
login and the repository names are the items' own ids, paths, titles and links by design, so they
are checked everywhere but in the ``Discovery``, ``ChangeBatch`` and fetched items that carry them
as data (``ITEM``). File content, the author name and the ``.gitmodules`` URL are content only
(``CONTENT``): checked everywhere but in fetched content. The token, the installation token, the
App key's PEM lines and the default branch name (``SECRET``) are checked everywhere.
"""

from __future__ import annotations

import io
import subprocess
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.connectors.github import (
    GitHubConnector,
    MirrorMoved,
    MirrorNotReady,
    RevisionMismatch,
)
from brain.connectors.github import git_path_policy as paths
from brain.connectors.github.sync_config_policy import parse_settings
from brain.core.connector_api import (
    ItemGone,
    ItemRef,
    ItemTooLarge,
    MirrorFailed,
    MirrorStore,
    PermissionUnknown,
    SecretUnavailable,
)
from brain.testing.fake_git import Commit, add_commits
from tests.connectors.github.app_support import (
    KeyReads,
    captured_logs,
    default_pem,
    error_texts,
    iso,
    mint_answer,
    minted,
    sync_app_config,
)
from tests.connectors.github.git_support import (
    GitRig,
    SyncRecorder,
    git,  # noqa: F401
    git_run,
    git_url,
    items_of,
    repository,
)
from tests.connectors.github.rest_support import Reads
from tests.connectors.github.sync_support import (
    LISTED,
    answer,
    collaborator,
    collaborators_url,
    config,
    no_threads,
    ok,
    org_url,
    record,
    repo_url,
    repos_url,
    teams_url,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
TOKEN = "LEAK-CANARY-GH-TOKEN-0001"
INSTALLATION = "LEAK-CANARY-GH-INSTALLATION-0001"
BRANCH = "LEAK-CANARY-GH-BRANCH"
LOGIN = "LEAK-CANARY-GH-LOGIN"
CONFIGURED = "leak-canary-gh-orglogin"
NAME = "LEAK-CANARY-GH-REPONAME"
DASH_NAME = "-LEAK-CANARY-GH-DASHNAME"
PATH = b"docs/LEAK-CANARY-GH-PATH.md"
CONTENT = b"LEAK-CANARY-GH-CONTENT\n"
MESSAGE = b"LEAK-CANARY-GH-MESSAGE"
AUTHOR = b"LEAK-CANARY-GH-AUTHOR"
GITMODULES = b'[submodule "s"]\n\tpath = s\n\turl = https://other.test/LEAK-CANARY-GH-MODULES.git\n'
PEM_LINES = tuple(line for line in default_pem().splitlines() if not line.startswith("-----"))
SECRET = (TOKEN, INSTALLATION, BRANCH, *PEM_LINES)
CONTENT_CANARIES = ("LEAK-CANARY-GH-CONTENT", "LEAK-CANARY-GH-AUTHOR", "LEAK-CANARY-GH-MODULES")
ITEM = ("LEAK-CANARY-GH-PATH", "LEAK-CANARY-GH-MESSAGE", LOGIN, NAME, DASH_NAME.lstrip("-"))
EVERY = (*SECRET, *CONTENT_CANARIES, *ITEM)
REPOSITORY = 1001


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    with captured_logs() as stream:
        yield stream


def clean(text: str, canaries: tuple[str, ...] = EVERY) -> None:
    for canary in canaries:
        assert canary not in text, canary[:24]


def check_error(error: BaseException) -> None:
    for text in error_texts(error):
        clean(text)
    if isinstance(error, (MirrorMoved, MirrorNotReady, RevisionMismatch, PermissionUnknown)):
        assert error.__cause__ is None
        assert error.__context__ is None


def _bare(path: Path, *args: str) -> str:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(path), "GIT_CONFIG_NOSYSTEM": "1"}
    command = ["/usr/bin/git", f"--git-dir={path}", *args]
    return subprocess.run(command, env=env, capture_output=True, check=True).stdout.decode()


async def canary_repository(path: Path) -> list[str]:
    files = {PATH: CONTENT, b".gitmodules": GITMODULES, b"plain.md": b"plain\n"}
    (first,) = await repository(path, [Commit(files, MESSAGE + b"\n")], branch=BRANCH)
    tree = _bare(path, "rev-parse", f"{first}^{{tree}}").strip()
    person = AUTHOR + b" <author@example.invalid> 1700000600 +0000"
    raw = (
        f"tree {tree}\nparent {first}\n".encode()
        + b"author " + person + b"\ncommitter " + person + b"\n\nsecond\n"
    )  # fmt: skip
    (second,) = await add_commits(path, [Commit(raw=raw)], branch=BRANCH)
    return [first, second]


def value(name: str = NAME, **extra: Any) -> dict[str, Any]:
    extra.setdefault("default_branch", BRANCH)
    return record(REPOSITORY, name, owner=LOGIN, **extra)


def api(*records: dict[str, Any], checks: int = 20) -> list[Any]:
    org = {"login": CONFIGURED, "id": 500, "type": "Organization"}
    found = [
        ok(org_url(CONFIGURED), org, times=20),
        ok(repos_url(CONFIGURED), list(records), times=20),
    ]
    if records and checks:
        found.append(ok(repo_url(REPOSITORY), records[0], times=checks))
    found += [
        ok(collaborators_url(REPOSITORY), [collaborator(7)], times=20),
        ok(teams_url(REPOSITORY), [], times=20),
    ]
    if records:
        found += no_threads(records[0], times=20)  # M05-8: no threads in this repository
    return found


def leak_run(tmp_path: Path, exchanges: list[Any], **kwargs: Any) -> GitRig:
    remotes = {git_url(NAME, owner=LOGIN): tmp_path / "canary.git"}
    kwargs.setdefault("reads", Reads(token=TOKEN))
    kwargs.setdefault("settings", config(orgs=((CONFIGURED, 500),)))
    return git_run(tmp_path, exchanges, remotes, **kwargs)


def check_shared(built: GitRig, captured: io.StringIO, *more: str) -> None:
    for text in (
        repr(built.connector),
        str(built.connector),
        repr(parse_settings(built.source.config)),
        captured.getvalue(),
        *more,
    ):
        clean(text)


async def test_success_leaks_nothing(tmp_path: Path, captured: io.StringIO) -> None:
    shas = await canary_repository(tmp_path / "canary.git")
    built = leak_run(tmp_path, api(value()))
    batch = await built.connector.changes(built.source, None)
    found = await built.connector.discover(built.source)
    items = items_of(found, REPOSITORY)
    file_ref = items[paths.file_id(REPOSITORY, PATH)].ref
    fetched = [
        await built.connector.fetch(built.source, file_ref),
        await built.connector.fetch(
            built.source, items[paths.file_id(REPOSITORY, b".gitmodules")].ref
        ),
        *[
            await built.connector.fetch(built.source, items[f"repo/{REPOSITORY}/commit/{sha}"].ref)
            for sha in shas
        ],
    ]
    evidence = await built.connector.permissions(built.source, file_ref)
    assert fetched[0].content == CONTENT  # the content holds it, as data
    assert AUTHOR in fetched[3].content
    for text in (repr(found), repr(batch)):
        clean(text, (*SECRET, *CONTENT_CANARIES))
    for item in fetched:
        for text in (
            item.title,
            item.path,
            item.canonical_url,
            item.source_revision,
            repr(item.ref),
        ):
            clean(text, (*SECRET, *CONTENT_CANARIES))
    check_shared(
        built,
        captured,
        repr(evidence),
        repr(evidence.principal_strings()),
        batch.next_checkpoint.value,
        repr(batch.next_checkpoint),
    )


async def _raise_git(_store: MirrorStore, _key: str) -> None:
    raise MirrorFailed("git")


FAILURES = [
    "moved",
    "check-404",
    "sync-fails",
    "token-missing",
    "mismatch",
    "gone",
    "no-mirror",
    "too-large",
    "unknown-form",
    "branch-refused",
    "dash-name",
]


@pytest.mark.parametrize("case", FAILURES)
async def test_failures_leak_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, captured: io.StringIO, case: str
) -> None:
    await canary_repository(tmp_path / "canary.git")
    source_id = uuid4()
    texts: list[str] = []
    if case in ("mismatch", "gone", "too-large", "unknown-form"):
        first = leak_run(tmp_path, api(value()), source_id=source_id)
        await first.connector.discover(first.source)
    records = {
        "moved": [*api(value(), checks=0), ok(repo_url(REPOSITORY), value(NAME + "-MOVED"))],
        "check-404": [*api(value(), checks=0)],
        "branch-refused": api(value(default_branch=BRANCH + "..")),
        "dash-name": api(value(DASH_NAME)),
    }.get(case, api(value()))
    if case == "check-404":
        records.append(answer(repo_url(REPOSITORY), 404))
    if case == "sync-fails":
        recorder = SyncRecorder(before=_raise_git)
        recorder.install(monkeypatch)
    reads = Reads(token=None) if case == "token-missing" else Reads(token=TOKEN)
    limit = 64 if case == "too-large" else None
    built = leak_run(tmp_path, records, source_id=source_id, reads=reads, max_item_bytes=limit)
    file_id = paths.file_id(REPOSITORY, PATH)
    file_ref = ItemRef(file_id, "x", "git:" + paths.blob_id(CONTENT, 40))
    calls: dict[str, Callable[[], Awaitable[object]]] = {
        "mismatch": lambda: built.connector.fetch(
            built.source, ItemRef(file_id, "x", "git:" + "c" * 40)
        ),
        "gone": lambda: built.connector.fetch(
            built.source, ItemRef(file_id + "-LEAK-CANARY-GH-PATH", "x", "git:" + "c" * 40)
        ),
        "no-mirror": lambda: built.connector.fetch(built.source, file_ref),
        "too-large": lambda: built.connector.fetch(built.source, file_ref),
        "unknown-form": lambda: built.connector.permissions(
            built.source, ItemRef("repo/1001/file/LEAK-CANARY-GH-PATH%2fx")
        ),
    }
    if case in ("branch-refused", "dash-name"):
        found = await built.connector.discover(built.source)
        batch = await built.connector.changes(built.source, None)
        markers = [item for item in found.items if item.ref.external_id.endswith("/tree")]
        assert len(markers) == 1
        texts += [batch.next_checkpoint.value, repr(markers[0].reason)]
        clean(repr(found), SECRET)
        clean(repr(batch), SECRET)
    elif case == "check-404":  # left out (M05-19 decision 3): its collection's label names it
        found = await built.connector.discover(built.source)
        assert [c.external_id for c in found.collections] == [f"repo/{REPOSITORY}"]
        assert not found.items
        assert await built.mirror(REPOSITORY) is None
        clean(repr(found), (*SECRET, *CONTENT_CANARIES))
    else:
        call = calls.get(case, lambda: built.connector.discover(built.source))
        with pytest.raises(Exception) as raised:  # noqa: PT011 - the class is checked below
            await call()
        expected: dict[str, type[Exception]] = {
            "moved": MirrorMoved,
            "sync-fails": MirrorFailed,
            "token-missing": SecretUnavailable,
            "mismatch": RevisionMismatch,
            "gone": ItemGone,
            "no-mirror": MirrorNotReady,
            "too-large": ItemTooLarge,
            "unknown-form": PermissionUnknown,
        }
        assert type(raised.value) is expected[case]
        check_error(raised.value)
    check_shared(built, captured, *texts)


async def test_app_mode_leaks_nothing(tmp_path: Path, captured: io.StringIO) -> None:
    await canary_repository(tmp_path / "canary.git")
    settings = sync_app_config(config(orgs=((CONFIGURED, 500),)))
    exchanges = [minted(INSTALLATION, expires_at=iso(time.time() + 3600)), *api(value())]

    def default(_client: Any, ticks: Any) -> Any:
        return GitHubConnector(now=ticks)

    built = leak_run(tmp_path, exchanges, settings=settings, reads=KeyReads(), connector=default)
    found = await built.connector.discover(built.source)
    batch = await built.connector.changes(built.source, None)
    clean(repr(found), SECRET)
    clean(repr(batch), SECRET)
    check_shared(built, captured, batch.next_checkpoint.value)
    failing = leak_run(
        tmp_path,
        [mint_answer(401, data=b'{"message":"LEAK-CANARY-GH-MINTBODY"}'), *api(value())],
        settings=settings,
        reads=KeyReads(),
        connector=default,
    )
    with pytest.raises(Exception) as raised:  # noqa: PT011 - any mint error; checked below
        await failing.connector.discover(failing.source)
    check_error(raised.value)
    for text in error_texts(raised.value):
        assert "LEAK-CANARY-GH-MINTBODY" not in text
    check_shared(failing, captured)


DELETED_CASES = ["fetch-none", "fetch-last", "permissions", "no-mirror", "branch-missing"]


@pytest.mark.parametrize("case", DELETED_CASES)
async def test_deleted_path_leaks_nothing(tmp_path: Path, captured: io.StringIO, case: str) -> None:
    """M05-13 criterion 5: the canary in a deleted path. No error, ``args``, ``repr``, log
    record or chain from ``fetch`` and ``permissions`` of it holds it."""
    path = tmp_path / "canary.git"
    await canary_repository(path)
    source_id = uuid4()
    first = leak_run(tmp_path, api(value()), source_id=source_id)
    last = items_of(await first.connector.discover(first.source), REPOSITORY)
    last_ref = last[paths.file_id(REPOSITORY, PATH)].ref
    await add_commits(path, [{PATH: None}], branch=BRANCH)
    await first.connector.discover(first.source)  # the checked sync brings the deletion
    records = api(value(default_branch="main")) if case == "branch-missing" else api(value())
    chosen = uuid4() if case == "no-mirror" else source_id
    built = leak_run(tmp_path, records, source_id=chosen)
    bare = ItemRef(last_ref.external_id, source_revision=LISTED)
    calls: dict[str, Callable[[], Awaitable[object]]] = {
        "fetch-none": lambda: built.connector.fetch(built.source, bare),
        "fetch-last": lambda: built.connector.fetch(built.source, last_ref),
        "permissions": lambda: built.connector.permissions(built.source, bare),
        "no-mirror": lambda: built.connector.permissions(built.source, bare),
        "branch-missing": lambda: built.connector.permissions(built.source, last_ref),
    }
    with pytest.raises(Exception) as raised:  # noqa: PT011 - the class is checked below
        await calls[case]()
    unknown = case in ("no-mirror", "branch-missing")
    assert type(raised.value) is (PermissionUnknown if unknown else ItemGone)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    check_error(raised.value)
    check_shared(built, captured, repr(raised.value.args))
