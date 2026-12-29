"""M05-24 criteria 1 to 6: what GitHub's ``still_gives`` says of each kind of item, what it costs
and what it does to the kept evidence. Synthetic organisation (``org_fake``) over real Git
repositories and the real mirror store; the comparison is worked out from the real commits."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from brain.connectors.github import GitHubConnector
from brain.connectors.github import git_path_policy as paths
from brain.connectors.github.rest_client import GitHubClient
from brain.core.connector_api import ItemRef, PermissionEvidence, RateLimited, Source
from brain.testing.fake_git import Commit, Content, add_commits
from tests.connectors.github.app_support import captured_logs
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import LONG_ID, source, token_settings
from tests.connectors.github.org_fake import (
    ALPHA,
    BETA,
    ELSEWHERE,
    EPSILON,
    GitHubModel,
    OrgTransport,
    Thread,
)
from tests.connectors.github.org_git import FIRST, GONE, LIMIT, Remotes, build, point
from tests.connectors.github.rest_support import Reads

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

REPO, MARKER = f"repo/{ALPHA}", f"repo/{EPSILON}/tree"
README = paths.file_id(ALPHA, b"README.md")
ISSUE, PULL = f"repo/{ALPHA}/issue/1", f"repo/{ALPHA}/pull/2"
OTHER = paths.file_id(BETA, b"README.md")


async def _no_wait(_: float) -> None:
    return None


def _connector() -> GitHubConnector:
    return GitHubConnector(client_factory=lambda s: GitHubClient(s, sleep=_no_wait))


@dataclass
class Rig:
    model: GitHubModel
    remotes: Remotes
    transport: OrgTransport
    built: Source
    connector: GitHubConnector
    refs: dict[str, ItemRef]

    async def listing(self) -> None:
        """A sync and its listing: the mirrors are brought up to date."""
        found = await self.connector.discover(self.built)
        self.refs |= {item.ref.external_id: item.ref for item in found.items}

    async def given(self, *names: str | ItemRef) -> set[str]:
        refs = tuple(self.refs[n] if isinstance(n, str) else n for n in names)
        return set(await self.connector.still_gives(self.built, refs))

    def asked(self, since: int) -> list[str]:
        return [urlsplit(hop.url).path for hop in self.transport.sent[since:]]

    async def push(self, *commits: dict[bytes, Content] | Commit, repo: int = ALPHA) -> str:
        return (await add_commits(self.remotes.paths[repo], list(commits)))[-1]

    async def rewrite(self) -> str:
        """A history of its own, which holds the files of the first one unchanged."""
        return await self.push(Commit(changes=dict(FIRST), message=b"rewritten\n", orphan=True))

    def commit_ref(self, sha: str) -> str:
        name = paths.commit_id(ALPHA, sha)
        self.refs[name] = ItemRef(
            name, paths.commit_path("synthetic-org/alpha", sha), paths.revision(sha)
        )
        return name


async def _rig(tmp_path: Path, files: dict[str, dict[bytes, Content]] | None = None) -> Rig:
    model = GitHubModel()
    remotes = await build(model, tmp_path, files)
    transport = OrgTransport(model)
    transport.page = 100
    root = tmp_path / "mirrors"
    root.mkdir()
    built = source(transport, remotes, root, token_settings(), Reads().reader())
    rig = Rig(model, remotes, transport, built, _connector(), {})
    await rig.listing()
    return rig


@pytest.fixture
async def rig(tmp_path: Path) -> Rig:
    return await _rig(tmp_path)


def _every(rig: Rig) -> tuple[str, ...]:
    first = rig.commit_ref(rig.remotes.alpha["first"])
    return (README, LONG_ID, first, REPO, MARKER, ISSUE, PULL)


async def test_every_kind_is_given_as_listed(rig: Rig) -> None:
    names = _every(rig)
    assert await rig.given(*names) == set(names)


@pytest.mark.parametrize("other", ["alpha", "synthetic-org/beta", "synthetic-org/alpha/docs"])
async def test_a_ref_with_another_path_is_not_given(rig: Rig, other: str) -> None:
    """The kit does not check this: each kind's path is compared, not only its id and revision."""
    for name in _every(rig):
        ref = rig.refs[name]
        assert ref.path is not None
        moved = [ItemRef(name, ref.path + "x", ref.source_revision)]
        moved.append(ItemRef(name, "x/" + ref.path, ref.source_revision))
        if name in (REPO, MARKER, ISSUE, PULL):  # the login and name too
            parts = ref.path.split("/", 2)
            parts[:2] = ["synthetic-org", "other"]
            moved.append(ItemRef(name, "/".join(parts), ref.source_revision))
        elif other.count("/") == 2:  # another path inside the repository
            login, repository, rest = ref.path.split("/", 2)
            moved.append(ItemRef(name, f"{login}/{repository}/docs/{rest}", ref.source_revision))
        for wrong in moved:
            assert await rig.given(wrong) == set(), name


async def test_a_ref_with_another_revision_is_not_given(rig: Rig) -> None:
    for name in _every(rig):
        ref = rig.refs[name]
        assert ref.source_revision is not None
        other = ref.source_revision[:-1] + ("0" if ref.source_revision[-1] != "0" else "1")
        assert await rig.given(ItemRef(name, ref.path, other)) == set(), name


async def test_an_ordinary_commit_keeps_the_old_text_given(rig: Rig) -> None:
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])  # GitHub only: no sync
    since = len(rig.transport.sent)
    assert await rig.given(README) == {README}
    assert [p.split("/", 3)[3].split("/")[0] for p in rig.asked(since)] == ["commits", "compare"]


async def test_after_a_rewritten_history_no_file_and_no_commit_is_given(rig: Rig) -> None:
    first = rig.commit_ref(rig.remotes.alpha["first"])
    await rig.rewrite()
    assert await rig.given(README, LONG_ID, first, OTHER) == {OTHER}
    await rig.listing()  # the mirror holds the new history now
    assert await rig.given(README, LONG_ID, first) == {README, LONG_ID}


async def test_the_tip_behind_the_mirror_is_a_no(rig: Rig) -> None:
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])
    await rig.listing()
    head = rig.commit_ref(rig.remotes.alpha["edit"])
    behind = rig.commit_ref(rig.remotes.alpha["first"])
    assert await rig.given(head, behind) == {head, behind}
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["first"])  # the branch was set back
    assert await rig.given(head, behind) == set()


async def test_a_path_the_head_lost_or_changed_is_not_given(rig: Rig) -> None:
    gone, readme = paths.file_id(ALPHA, GONE), rig.refs[README]
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])
    before = rig.refs[gone]
    await rig.listing()
    assert await rig.given(before, readme) == set()


@pytest.mark.parametrize(
    ("answer", "given"),
    [
        ((200, {"status": "identical"}), True),
        ((200, {"status": "ahead"}), True),
        ((200, {"status": "behind"}), False),
        ((200, {"status": "diverged"}), False),
        ((200, {"status": "unrelated"}), False),
        ((200, {"status": 1}), False),
        ((200, {}), False),
        ((200, []), False),
        ((404, {}), False),
        ((403, {}), False),
        ((410, {}), False),
        ((500, {}), False),
        ((200, {"status": "ahead", "files": "x" * LIMIT}), False),
    ],
    ids=lambda value: str(value)[:40],
)
async def test_each_answer_of_the_comparison(
    rig: Rig, answer: tuple[int, Any], given: bool
) -> None:
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])
    rig.model.compared = answer
    first = rig.commit_ref(rig.remotes.alpha["first"])
    names = (README, LONG_ID, first)
    # the listing answers with its first item, so a bare list is one of no entry
    assert await rig.given(*names, OTHER) == ({*names, OTHER} if given else {OTHER})


async def test_the_comparison_asks_for_no_files(rig: Rig) -> None:
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])
    since = len(rig.transport.sent)
    await rig.given(README)
    first, second = [urlsplit(h.url) for h in rig.transport.sent[since:]]
    assert first.query == "per_page=1"
    head, edit = rig.remotes.alpha["first"], rig.remotes.alpha["edit"]
    assert second.path.endswith(f"/compare/{head}...{edit}")
    assert second.query == "per_page=1&page=2"


@pytest.mark.parametrize("branch", ["renamed", "feature/#+/" + "a#+/" * 46 + "end"])
async def test_the_default_branch_is_never_named(rig: Rig, branch: str) -> None:
    path = rig.remotes.paths[ALPHA]
    (path / "refs" / "heads" / branch).parent.mkdir(parents=True, exist_ok=True)
    (path / "refs" / "heads" / branch).write_text(rig.remotes.alpha["first"] + "\n")
    (path / "refs" / "heads" / "main").unlink(missing_ok=True)
    rig.model.repos[ALPHA].default_branch = branch
    since = len(rig.transport.sent)
    assert await rig.given(README) == {README}
    assert not any("renamed" in p or "feature" in p for p in rig.asked(since))


async def test_a_repository_without_a_commit_gives_no_file(rig: Rig) -> None:
    rig.model.repos[ALPHA].default_branch = "empty"
    assert await rig.given(README, OTHER) == {OTHER}


async def test_no_mirror_gives_no_file(rig: Rig) -> None:
    await rig.built.mirrors.remove(f"r{ALPHA}")
    since = len(rig.transport.sent)
    assert await rig.given(README) == set()
    assert rig.asked(since) == []


async def test_a_commit_older_than_the_window_is_not_given(rig: Rig) -> None:
    first = rig.commit_ref(rig.remotes.alpha["first"])
    later: list[dict[bytes, Content]] = [{b"n.md": f"{n}\n".encode()} for n in range(100)]
    await rig.push(*later)
    await rig.listing()
    assert await rig.given(first, README) == {README}


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.repos[ALPHA].threads.__setitem__(1, Thread("issue", "Synthetic, edited")),
        lambda m: setattr(m.repos[ALPHA], "name", "renamed"),
        lambda m: setattr(m.repos[ALPHA], "owner", ELSEWHERE),
        lambda m: m.thread_404.add((ALPHA, 1)),
        lambda m: m.denied.add(ALPHA),
        lambda m: m.record_404.add(ALPHA),
    ],
    ids=["edited", "renamed", "transferred", "gone", "denied", "no repository"],
)
async def test_an_issue_that_is_not_as_listed(rig: Rig, change: Callable[[Any], None]) -> None:
    change(rig.model)
    assert await rig.given(ISSUE, OTHER) == {OTHER}


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.repos[ALPHA].threads.__setitem__(2, Thread("pull", "Synthetic, edited")),
        lambda m: setattr(m.repos[ALPHA], "name", "renamed"),
        lambda m: setattr(m.repos[ALPHA], "owner", ELSEWHERE),
        lambda m: setattr(m.repos[ALPHA], "disabled", True),
        lambda m: m.denied.add(ALPHA),
    ],
    ids=["edited", "renamed", "transferred", "disabled", "denied"],
)
async def test_a_pull_request_that_is_not_as_listed(
    rig: Rig, change: Callable[[Any], None]
) -> None:
    change(rig.model)
    assert await rig.given(PULL, OTHER) == {OTHER}


@pytest.mark.parametrize("kept", ["before the change", "between the two"])
async def test_the_repository_item_states_its_whole_record(rig: Rig, kept: str) -> None:
    before = rig.refs[REPO]
    if kept == "before the change":  # its record still says what the ref says
        await rig.connector.permissions(rig.built, rig.refs[README])
    rig.model.changed[ALPHA] = {"description": "Synthetic, cleaned"}
    await rig.connector.permissions(rig.built, rig.refs[README])
    rig.model.repos[ALPHA].teams = [10, 20]
    assert await rig.given(before) == set()
    await rig.listing()
    assert await rig.given(REPO) == {REPO}
    rig.model.touch()  # a push alone
    assert await rig.given(REPO) == set()


@pytest.mark.parametrize("change", ["gone", "denied", "scope", "record id"])
async def test_the_repository_and_marker_of_a_repository_that_is_not_there(
    rig: Rig, change: str
) -> None:
    if change == "gone":
        rig.model.record_404 |= {ALPHA, EPSILON}
    elif change == "denied":
        rig.model.denied |= {ALPHA, EPSILON}
    else:
        value: dict[str, Any] = (
            {"owner": {"login": ELSEWHERE, "id": 900}} if change == "scope" else {"id": 7}
        )
        rig.model.record_changed |= {ALPHA: value, EPSILON: value}
    assert await rig.given(REPO, MARKER, OTHER) == {OTHER}


async def test_an_id_the_connector_does_not_know_is_not_given(rig: Rig) -> None:
    ref = rig.refs[README]
    since = len(rig.transport.sent)
    assert await rig.given(ItemRef("repo/07/x", ref.path, ref.source_revision)) == set()
    assert rig.asked(since) == []


async def test_the_cost(tmp_path: Path) -> None:
    files: dict[bytes, Content] = {f"f{n:02d}.md".encode(): b"Synthetic\n" for n in range(50)}
    rig = await _rig(tmp_path, {"alpha": files | {b"README.md": b"x\n"}})
    names = [paths.file_id(ALPHA, name) for name in sorted(files)]
    mirror = await rig.built.mirrors.open(f"r{ALPHA}")
    assert mirror is not None
    head = await mirror.synced()

    async def cost(*asked: str) -> int:
        since = len(rig.transport.sent)
        assert await rig.given(*asked) == set(asked)
        return len(rig.transport.sent) - since

    assert await cost(*names) == 1
    await rig.push({b"new.md": b"Synthetic\n"})
    assert await cost(*names) == 2
    assert await mirror.synced() == head  # nothing was fetched
    assert await cost(ISSUE) == 1
    assert await cost(PULL) == 1
    await rig.listing()  # the push changed the record, so list it again
    assert await cost(REPO) == 1


async def test_the_evidence_stays_kept(tmp_path: Path) -> None:
    files: dict[bytes, Content] = {f"f{n:03d}.md".encode(): b"Synthetic\n" for n in range(200)}
    rig = await _rig(tmp_path, {"alpha": files})
    names = [paths.file_id(ALPHA, name) for name in sorted(files)]
    since = len(rig.transport.sent)
    for start in range(0, 200, 50):
        for name in names[start : start + 50]:
            await rig.connector.permissions(rig.built, rig.refs[name])
        assert await rig.given(*names[start : start + 50]) == set(names[start : start + 50])
    assert len([p for p in rig.asked(since) if p.endswith("/collaborators")]) == 1


async def _scope(rig: Rig) -> None:
    rig.model.record_changed[ALPHA] = {"owner": {"login": ELSEWHERE, "id": 900}}
    await rig.given(REPO)


async def _comparison(rig: Rig, status: int) -> None:
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])
    rig.model.compared = (status, {})
    await rig.given(README)


async def _thread_gone(rig: Rig) -> None:
    rig.model.thread_404.add((ALPHA, 1))
    await rig.given(ISSUE)


async def _thread_unbound(rig: Rig) -> None:
    rig.model.repos[ALPHA].owner = ELSEWHERE
    await rig.given(ISSUE)


@pytest.mark.parametrize(
    "act",
    [
        lambda rig: _comparison(rig, 403),
        lambda rig: _comparison(rig, 404),
        lambda rig: _comparison(rig, 410),
        _scope,
        _thread_gone,
        _thread_unbound,
    ],
    ids=["403", "404", "410", "out of scope", "thread gone", "thread not bound"],
)
async def test_an_answer_that_says_less_drops_the_kept_evidence(
    rig: Rig, act: Callable[[Rig], Awaitable[None]]
) -> None:
    async def read() -> tuple[PermissionEvidence, int]:
        since = len(rig.transport.sent)
        evidence = await rig.connector.permissions(rig.built, rig.refs[README])
        return evidence, len(rig.transport.sent) - since

    assert (await read())[1] > 0
    assert (await read())[1] == 0
    await act(rig)
    rig.model.record_changed.clear()
    rig.model.repos[ALPHA].owner = "synthetic-org"
    assert (await read())[1] > 0


async def test_an_answer_that_is_only_a_no_keeps_the_evidence(rig: Rig) -> None:
    await rig.connector.permissions(rig.built, rig.refs[README])
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])
    for answer in ((200, {"status": "diverged"}), (500, {})):
        rig.model.compared = answer
        assert await rig.given(README) == set()
    since = len(rig.transport.sent)
    await rig.connector.permissions(rig.built, rig.refs[README])
    assert len(rig.transport.sent) == since


@pytest.mark.parametrize("where", ["/commits", "/compare/", "/issues/1", f"/repositories/{ALPHA}"])
async def test_a_rate_limit_leaves_with_its_wait(rig: Rig, where: str) -> None:
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])
    rig.transport.limited = lambda url: (
        urlsplit(url).path.endswith(where) if where[-1] != "/" else where in url
    )
    name = {"/issues/1": ISSUE, f"/repositories/{ALPHA}": REPO}.get(where, README)
    with pytest.raises(RateLimited) as limited:
        await rig.given(OTHER, name)
    assert limited.value.retry_after is not None
    assert limited.value.retry_after > 0


async def test_no_name_path_or_sha_is_logged(rig: Rig) -> None:
    point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])
    rig.model.compared = (404, {})
    rig.model.thread_404.add((ALPHA, 1))
    with captured_logs() as logs:
        assert await rig.given(README, ISSUE) == set()
    text = logs.getvalue()
    assert text  # the client's records of the two failed calls
    for word in ("synthetic-org", "alpha", "README", "api.github.com", rig.remotes.alpha["first"]):
        assert word not in text


def _moved(how: str) -> Callable[[Rig], None]:
    def apply(rig: Rig) -> None:
        if how == "renamed":
            rig.model.repos[ALPHA].name = "renamed"
        else:
            rig.model.repos[ALPHA].owner = ELSEWHERE

    return apply


def _files(rig: Rig) -> tuple[str, str, str]:
    return README, LONG_ID, rig.commit_ref(rig.remotes.alpha["first"])


@pytest.mark.parametrize("how", ["renamed", "transferred"])
@pytest.mark.parametrize("ahead", [False, True], ids=["tip is head", "tip ahead"])
async def test_a_file_of_a_moved_repository_is_not_given_at_its_old_path(
    rig: Rig, how: str, ahead: bool
) -> None:
    names = _files(rig)
    if ahead:
        point(rig.remotes.paths[ALPHA], rig.remotes.alpha["edit"])
    assert await rig.given(*names) == set(names)
    _moved(how)(rig)
    assert await rig.given(*names, OTHER) == {OTHER}
    full = f"{rig.model.repos[ALPHA].owner}/{rig.model.repos[ALPHA].name}"
    for name in names:
        ref = rig.refs[name]
        assert ref.path is not None
        rest = ref.path.split("/", 2)[2]
        new = ItemRef(name, f"{full}/{rest}", ref.source_revision)
        assert await rig.given(new) == {name}


@pytest.mark.parametrize(
    "url",
    [
        None,
        7,
        "https://api.github.com/repos/synthetic-org/alpha/commits/" + "0" * 40,
        "https://other.test/repos/synthetic-org/alpha/commits/{sha}",
    ],
    ids=["missing", "number", "other sha", "other host"],
)
async def test_a_first_commit_that_does_not_name_the_repository(rig: Rig, url: object) -> None:
    names = _files(rig)
    if isinstance(url, str):
        url = url.replace("{sha}", rig.remotes.alpha["first"])
    rig.model.tip_changed = {"url": url}
    assert await rig.given(*names, ISSUE) == {ISSUE}


async def test_the_kept_pair_is_dropped_for_a_moved_repository(rig: Rig) -> None:
    await rig.connector.permissions(rig.built, rig.refs[README])
    since = len(rig.transport.sent)
    await rig.connector.permissions(rig.built, rig.refs[README])
    assert len(rig.transport.sent) == since
    _moved("renamed")(rig)
    assert await rig.given(README) == set()
    rig.model.repos[ALPHA].name = "alpha"
    since = len(rig.transport.sent)
    await rig.connector.permissions(rig.built, rig.refs[README])
    assert len(rig.transport.sent) > since
