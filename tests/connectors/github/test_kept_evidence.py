"""M05-22 criteria 6, 7, 8 and 11 at the connector: one read of a repository's record and evidence
is shared by its items for a minute, and never after anything newer was observed.

The synthetic organisation (``org_fake``) over the real mirror store's local transport, with the
requests counted. The mutation a test turns red on is in its docstring.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.github import (
    ApiUnavailable,
    GitHubClient,
    GitHubConnector,
    ListingUnavailable,
    RevisionMismatch,
)
from brain.connectors.github import git_path_policy as paths
from brain.connectors.github import repository_policy as repos
from brain.connectors.github.kept_evidence import EVIDENCE_MAX_AGE, MAX_KEPT, KeptEvidence
from brain.core.connector_api import (
    PUBLIC,
    ItemDenied,
    ItemGone,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    RateLimited,
    Source,
)
from brain.core.fetch_adapters import Hop
from tests.connectors.github.app_support import captured_logs
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import LONG_ID, source, team, token_settings, user
from tests.connectors.github.org_fake import (
    ALPHA,
    BETA,
    ELSEWHERE,
    ORG,
    GitHubModel,
    OrgTransport,
    Repo,
)
from tests.connectors.github.org_git import Remotes, build
from tests.connectors.github.rest_support import JSON, TOKEN, Clock, Reads
from tests.connectors.github.sync_support import LISTED, with_known

pytestmark = pytest.mark.anyio

ITEM = f"repo/{ALPHA}"
RECORD = f"/repositories/{ALPHA}"
TEAM, SINGLE = team(10), user(8)
FULL = 7  # requests of a new read of ``ALPHA``: private, a team with a team below it
FILE, COMMIT, DIGEST, ISSUE, PULL = "file", "commit", "digest", "issue", "pull"
OTHER = "another repository"
COST = {FILE: 0, COMMIT: 0, DIGEST: 0, ISSUE: 1, PULL: 1}  # beside the shared read
NEXT = [FILE, COMMIT, ISSUE]


class Answers(OrgTransport):
    """The synthetic API, with one resource that answers a status of its own."""

    failing: tuple[str, int, bytes] | None = None

    def _answer(self, hop: Hop) -> tuple[int, tuple[tuple[str, str], ...], bytes]:
        if self.failing is not None and hop.url.text.split("?")[0].endswith(self.failing[0]):
            return self.failing[1], JSON, self.failing[2]
        return super()._answer(hop)


class PlatformClock:
    """A second a call, a day behind the real one (evidence may not be of the future)."""

    def __init__(self) -> None:
        self.now = datetime.now(UTC) - timedelta(days=1)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


@dataclass
class World:
    model: GitHubModel
    transport: Answers
    remotes: Remotes
    root: Path
    clock: Clock = field(default_factory=Clock)
    refs: dict[str, ItemRef] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.source = self.another_source(token_settings())
        self.connector = self.instance()

    def another_source(self, settings: dict[str, object]) -> Source:
        built = source(self.transport, self.remotes, self.root, settings, Reads().reader())
        return with_known(built)

    def instance(self) -> GitHubConnector:
        def client(given: Source) -> GitHubClient:
            return GitHubClient(given, clock=self.clock, sleep=self.clock.sleep)

        return GitHubConnector(
            now=PlatformClock(), client_factory=client, monotonic=lambda: self.clock.now
        )

    async def set_refs(self) -> None:
        listed = {i.ref.external_id: i.ref for i in await self.items()}
        self.refs = {
            "repo": listed[ITEM],
            FILE: listed[paths.file_id(ALPHA, b"README.md")],
            COMMIT: listed[paths.commit_id(ALPHA, self.remotes.heads[ALPHA])],
            DIGEST: listed[LONG_ID],
            ISSUE: listed[f"{ITEM}/issue/1"],
            PULL: listed[f"{ITEM}/pull/2"],
            OTHER: listed[paths.commit_id(BETA, self.remotes.heads[BETA])],
        }

    async def items(self) -> list[Any]:
        return list((await self.connector.discover(self.source)).items)

    async def read(self, form: str, given: Source | None = None) -> PermissionEvidence:
        return await self.connector.permissions(given or self.source, self.refs[form])

    async def cost(self, form: str, given: Source | None = None) -> tuple[int, PermissionEvidence]:
        before = len(self.transport.sent)
        evidence = await self.read(form, given)
        return len(self.transport.sent) - before, evidence

    async def fetch(self, form: str) -> None:
        await self.connector.fetch(self.source, self.refs[form])

    async def changes(self) -> None:
        await self.connector.changes(self.source, None)

    def revoke(self) -> None:
        """The team and a single collaborator lose access, and the content changes."""
        repo = self.model.repos[ALPHA]
        repo.teams, repo.collaborators = [], [7]
        self.model.touch()
        self.remotes.push(ALPHA, self.remotes.alpha["edit"])


_built: list[Remotes] = []


@pytest.fixture
async def world(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest
) -> World:
    request.getfixturevalue("git")
    model = GitHubModel()
    model.repos = {number: model.repos[number] for number in (ALPHA, BETA)}
    transport = Answers(model)
    transport.page = 100
    if not _built:  # once for the module; each test works on a copy
        _built.append(await build(model, tmp_path_factory.mktemp("remotes")))
    shared, remotes = _built[0], replace(_built[0], urls={}, paths={})
    for number, path in shared.paths.items():
        remotes.paths[number] = tmp_path / path.name
        shutil.copytree(path, remotes.paths[number])
    remotes.urls.update({url: tmp_path / path.name for url, path in shared.urls.items()})
    root = tmp_path / "mirrors"
    root.mkdir()
    made = World(model, transport, remotes, root)
    await made.set_refs()
    return made


def lost(evidence: PermissionEvidence) -> bool:
    names = evidence.principal_strings()
    assert user(7) in names
    return not {TEAM, SINGLE, PUBLIC} & set(names)


# --- criterion 6 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("second", list(COST))
@pytest.mark.parametrize("first", [FILE, COMMIT, ISSUE])
async def test_shared_for_a_minute(world: World, first: str, second: str) -> None:
    """Mutations: ``read_at`` set to the time of use; the age ignored."""
    spent, one = await world.cost(first)
    assert spent == FULL + COST[first]
    assert {TEAM, SINGLE} < set(one.principal_strings())
    world.revoke()  # not seen within the minute: what is shared is what was read
    for after in (0.0, EVIDENCE_MAX_AGE):
        world.clock.now += after
        spent, two = await world.cost(second)
        assert spent == COST[second]
        assert (two.principals, two.read_at) == (one.principals, one.read_at)
    world.clock.now += 0.001
    _, three = await world.cost(second)
    assert three.read_at > one.read_at
    assert lost(three)


async def test_the_minute_starts_before_the_first_request(world: World) -> None:
    """Mutation: the age counted from the end of the read."""

    async def slow(_url: str) -> None:
        world.clock.now += 10

    world.transport.hook = slow
    await world.read(COMMIT)
    world.transport.hook = None
    world.clock.now += EVIDENCE_MAX_AGE - 10 * FULL
    assert (await world.cost(COMMIT))[0] == 0
    world.clock.now += 1
    assert (await world.cost(COMMIT))[0] == FULL


@pytest.mark.parametrize("what", ["source", "configuration", "instance", "repository"])
async def test_not_shared_with_another(world: World, what: str) -> None:
    """Mutations: the key without the repository, the source or the configuration."""
    await world.read(COMMIT)
    world.revoke()
    if what == "repository":
        spent, evidence = await world.cost(OTHER)
        assert spent == 1
        assert evidence.principal_strings() == [PUBLIC]
        assert (await world.cost(COMMIT))[0] == 0
        return
    given = None
    if what == "source":
        given = world.another_source(token_settings())
        assert given.config == world.source.config
    elif what == "configuration":
        other = world.another_source(token_settings() | {"anonymous_public": False})
        given = Source(
            world.source.id,
            "github",
            other.config,
            other.secrets,
            other.limits,
            world.source.fetcher,
            world.source.mirrors,
        )
    else:
        world.connector = world.instance()
    spent, evidence = await world.cost(COMMIT, given)
    assert spent == 3  # no team any more
    assert lost(evidence)


async def test_a_repository_item_shares_nothing(world: World) -> None:
    """Mutation: the kept evidence used for a ``repo`` item, or its own kept."""
    await world.read(COMMIT)
    assert (await world.cost("repo"))[0] == FULL
    assert (await world.cost("repo"))[0] == FULL
    assert (await world.cost(COMMIT))[0] == FULL
    assert (await world.cost(FILE))[0] == 0


async def test_sixteen_repositories_are_kept(tmp_path: Path) -> None:
    """Commit items need no mirror, so none is there. Mutation: no bound, or the newest dropped."""
    model = GitHubModel()
    numbers = [3000 + n for n in range(MAX_KEPT + 1)]
    model.repos = {n: Repo(n, f"r{n}", collaborators=[n]) for n in numbers}
    world = World(model, Answers(model), Remotes({}, {}, {}, {}), tmp_path)
    world.refs = {
        str(n): ItemRef(f"repo/{n}/commit/{'a' * 40}", source_revision=LISTED) for n in numbers
    }
    for n in numbers[:-1]:
        assert (await world.cost(str(n)))[0] == 3
    for n in numbers[:-1]:
        assert (await world.cost(str(n)))[0] == 0
    assert (await world.cost(str(numbers[-1])))[0] == 3
    for n in numbers[2:]:
        spent, evidence = await world.cost(str(n))
        assert (spent, evidence.principal_strings()) == (0, [user(n)])
    first = numbers[0]
    model.repos[first].collaborators = [7]
    spent, evidence = await world.cost(str(first))
    assert (spent, evidence.principal_strings()) == (3, [user(7)])


# --- criterion 7: never older than the content ----------------------------------------------------

Call = Callable[[World], Awaitable[object]]


def fetching(form: str) -> Call:
    return lambda world: world.fetch(form)


async def _limited(world: World, call: Awaitable[object]) -> None:
    world.transport.limited = lambda _url: True
    try:
        with pytest.raises(RateLimited):
            await call
    finally:
        world.transport.limited = None


async def _absent_file(world: World) -> None:
    ref = ItemRef(f"{ITEM}/file/absent.md", source_revision=LISTED)
    with pytest.raises(ItemGone):
        await world.connector.fetch(world.source, ref)


async def _digest(world: World) -> None:
    with pytest.raises(ItemGone):  # the form has no content
        await world.fetch(DIGEST)


async def _moved_file(world: World) -> None:
    ref = ItemRef(world.refs[FILE].external_id, source_revision=f"git:{'0' * 40}")
    with pytest.raises(RevisionMismatch):
        await world.connector.fetch(world.source, ref)


async def _failing_changes(world: World) -> None:
    world.transport.failing = (f"/orgs/{ORG}", 404, b"{}")
    with pytest.raises(ListingUnavailable):
        await world.changes()
    world.transport.failing = None


OBSERVED: dict[str, Call] = {
    "fetch repo": fetching("repo"),
    "fetch file": fetching(FILE),
    "fetch commit": fetching(COMMIT),
    "fetch issue": fetching(ISSUE),
    "fetch pull": fetching(PULL),
    "fetch digest": _digest,
    "fetch of a file that is gone": _absent_file,
    "fetch of another revision": _moved_file,
    "fetch at a limit": lambda w: _limited(w, w.fetch(FILE)),
    "fetch of a thread at a limit": lambda w: _limited(w, w.fetch(ISSUE)),
    "changes": lambda w: w.changes(),
    "changes at a limit": lambda w: _limited(w, w.changes()),
    "changes that fail": _failing_changes,
    "discover": lambda w: w.items(),
    "discover at a limit": lambda w: _limited(w, w.items()),
}


@pytest.mark.parametrize("call", OBSERVED.values(), ids=OBSERVED.keys())
async def test_never_older_than_the_content(
    world: World, call: Call, request: pytest.FixtureRequest
) -> None:
    """Mutations: the drop at ``fetch``, ``changes`` or ``discover`` left out."""
    await world.read(OTHER)
    await world.read(COMMIT)
    world.revoke()
    await call(world)
    spent, evidence = await world.cost(COMMIT)
    assert spent == 3
    assert lost(evidence)
    alone = "fetch" in request.node.callspec.id
    assert (await world.cost(OTHER))[0] == (0 if alone else 1)


async def _while(world: World, url: str, outer: Awaitable[object], inner: Call) -> object:
    """``outer``, stopped at its first request to ``url`` until ``inner``, another task on the same
    instance, has ended."""
    reached, go = asyncio.Event(), asyncio.Event()

    async def hook(asked: str) -> None:
        if asked.split("?")[0].endswith(url) and not reached.is_set():
            reached.set()
            await go.wait()

    world.transport.hook = hook
    task = asyncio.ensure_future(outer)
    await asyncio.wait_for(reached.wait(), 20)
    try:
        await asyncio.wait_for(asyncio.ensure_future(inner(world)), 20)
    finally:
        go.set()
        world.transport.hook = None
    return await asyncio.wait_for(task, 20)


NEWER: dict[str, Call] = {
    "repo item": lambda w: w.read("repo"),
    "another item": lambda w: w.read(COMMIT),
}


@pytest.mark.parametrize("call", [*OBSERVED.values(), *NEWER.values()], ids=[*OBSERVED, *NEWER])
async def test_a_read_that_something_newer_overlapped_is_not_kept(world: World, call: Call) -> None:
    """The read has the old listing; then the access is lost and ``call`` runs to its end. Mutation:
    a read that began before and ended after is kept."""

    async def revoked(world: World) -> None:
        world.revoke()
        await call(world)

    evidence = await _while(world, f"{RECORD}/teams", world.read(COMMIT), revoked)
    assert isinstance(evidence, PermissionEvidence)
    assert SINGLE in evidence.principal_strings()  # it answers its own item, as it was read
    spent, following = await world.cost(COMMIT)
    assert spent == 3
    assert lost(following)


OUTER: dict[str, tuple[str, Call]] = {
    "fetch repo": (RECORD, fetching("repo")),
    "fetch issue": (f"{RECORD}/issues/1", fetching(ISSUE)),
    "changes": (f"/orgs/{ORG}/repos", OBSERVED["changes"]),
    "discover": (f"/orgs/{ORG}/repos", OBSERVED["discover"]),
    "repo item": (f"{RECORD}/collaborators", NEWER["repo item"]),
    "another item": (f"{RECORD}/collaborators", NEWER["another item"]),
}


@pytest.mark.parametrize(("url", "call"), OUTER.values(), ids=OUTER.keys())
async def test_a_read_inside_something_newer_is_not_kept(
    world: World, url: str, call: Call
) -> None:
    """The read begins while ``call`` runs and ends before it; ``call`` then sees the loss.
    Mutation: the read is kept because nothing began after it."""

    async def inside(world: World) -> None:
        assert SINGLE in (await world.read(COMMIT)).principal_strings()
        world.revoke()

    await _while(world, url, call(world), inside)
    spent, following = await world.cost(FILE)
    assert spent == 3
    assert lost(following)


# --- criterion 7: never older than a newer observation --------------------------------------------


def _to_private(world: World) -> None:
    world.model.repos[ALPHA].visibility = "private"


CHANGES: dict[str, tuple[str, Callable[[World], None]]] = {
    "public to private": ("public", _to_private),
    "team and collaborator": ("private", World.revoke),
}


@pytest.mark.parametrize("following", NEXT)
@pytest.mark.parametrize("answer", ["known", "unknown", "fails"])
@pytest.mark.parametrize(("visibility", "change"), CHANGES.values(), ids=CHANGES.keys())
async def test_never_older_than_the_repository_item(
    world: World, visibility: str, change: Callable[[World], None], answer: str, following: str
) -> None:
    """Mutations: the drop at a ``repo`` item left out, done after its answer (with a failing one),
    or only when it succeeds."""
    repo = world.model.repos[ALPHA]
    if visibility == "public":
        repo.visibility, repo.teams, repo.collaborators = "public", [], [7]
    before = (await world.read(FILE)).principal_strings()
    assert (PUBLIC in before) is (visibility == "public")
    change(world)
    if answer == "known":
        stated = repos.revision(world.model.record(repo))
        world.refs["repo"] = ItemRef(ITEM, source_revision=stated)
        assert lost(await world.read("repo"))
    elif answer == "unknown":
        world.refs["repo"] = ItemRef(ITEM, source_revision="state:of nothing")
        with pytest.raises(PermissionUnknown):
            await world.read("repo")
    else:
        world.model.once[ALPHA] = 404
        with pytest.raises(ItemGone):
            await world.read("repo")
    spent, evidence = await world.cost(following)
    assert spent == 3 + COST[following]
    assert lost(evidence)
    for form in NEXT:
        spent, evidence = await world.cost(form)
        assert spent == COST[form]
        assert lost(evidence)


@pytest.mark.parametrize("name", ["repo item", "fetch repo", "fetch issue", "changes", "discover"])
async def test_the_drop_is_before_the_first_request(world: World, name: str) -> None:
    """While the call runs, another task does not get the old pair. Mutation: the drop done after
    the call."""
    url, call = OUTER[name]
    await world.read(COMMIT)
    world.revoke()

    async def inside(world: World) -> None:
        spent, evidence = await world.cost(COMMIT)
        assert spent == 3
        assert lost(evidence)

    await _while(world, RECORD if name == "repo item" else url, call(world), inside)


@pytest.mark.parametrize("kind", [ISSUE, PULL])
async def test_a_thread_after_a_rename(world: World, kind: str) -> None:
    """Its second try has the new record and new listings, once. Mutations: the second try left
    out; the drop before it left out; its new record combined with the kept evidence."""
    one = await world.read(FILE)
    world.revoke()
    world.model.repos[ALPHA].name = "renamed"
    before = len(world.transport.sent)
    evidence = await world.read(kind)
    if kind == PULL:  # bound by the repository's id: a rename does not unbind it
        assert len(world.transport.sent) - before == 1
        assert evidence.read_at == one.read_at
        return
    asked = [hop.url.split("/repositories/")[-1] for hop in world.transport.sent[before:]]
    assert asked[0] == asked[-1] == f"{ALPHA}/issues/1"
    assert len(asked) == 1 + 3 + 1
    assert evidence.read_at > one.read_at
    assert lost(evidence)
    spent, after = await world.cost(FILE)
    assert (spent, after.principals, after.read_at) == (0, evidence.principals, evidence.read_at)


# --- criterion 8 ----------------------------------------------------------------------------------

BAD_JSON = b"[1,"
FAILURES: dict[str, tuple[int, bytes, type[Exception]]] = {
    "unknown": (200, BAD_JSON, PermissionUnknown),
    "404": (404, b"{}", ItemGone),
    "403": (403, b"{}", ItemDenied),
    "5xx": (503, b"{}", ApiUnavailable),
    "limit": (429, b"{}", RateLimited),
}


@pytest.mark.parametrize("where", ["the record", "a listing", "the thread"])
@pytest.mark.parametrize("failure", [*FAILURES, "cancelled"])
async def test_only_complete_evidence_is_kept(world: World, failure: str, where: str) -> None:
    """With a kept pair for the thread, which is dropped. Mutation: an unknown or a failure kept,
    or a failure that leaves what was."""
    url = {"the record": RECORD, "a listing": f"{RECORD}/teams"}.get(where, f"{RECORD}/issues/1")
    form = ISSUE if where == "the thread" else COMMIT
    if where == "the thread":
        await world.read(COMMIT)
    if failure == "cancelled":
        reached = asyncio.Event()

        async def hook(asked: str) -> None:
            if asked.split("?")[0].endswith(url):
                reached.set()
                await asyncio.Event().wait()

        world.transport.hook = hook
        task = asyncio.ensure_future(world.read(form))
        await asyncio.wait_for(reached.wait(), 20)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        world.transport.hook = None
    else:
        status, body, expected = FAILURES[failure]
        if where == "a listing" and failure in ("404", "403"):
            expected = PermissionUnknown
        world.transport.failing = (url, status, body)
        with pytest.raises(expected):
            await world.read(form)
        world.transport.failing = None
    world.revoke()
    spent, evidence = await world.cost(COMMIT)
    assert spent == 3
    assert lost(evidence)


async def test_an_absent_file_with_a_kept_record(world: World) -> None:
    """The mirror says so, without a request, and the next file is answered from the pair."""
    one = await world.read(FILE)
    before = len(world.transport.sent)
    absent = ItemRef(f"{ITEM}/file/absent.md", source_revision=LISTED)
    with pytest.raises(ItemGone):
        await world.connector.permissions(world.source, absent)
    spent, two = await world.cost(DIGEST)
    assert len(world.transport.sent) == before
    assert (spent, two.read_at) == (0, one.read_at)


async def test_a_thread_that_was_transferred_away(world: World) -> None:
    """Unknown after two tries with a kept pair and after one without, and nothing is kept."""
    await world.read(COMMIT)
    names = world.model._thread

    def moved(repo: Repo, number: int) -> dict[str, Any]:
        return names(Repo(repo.id, "gamma", ELSEWHERE, threads=repo.threads), number)

    world.model._thread = moved  # type: ignore[method-assign]
    for expected in (1 + FULL + 1, FULL + 1):
        before = len(world.transport.sent)
        with pytest.raises(PermissionUnknown):
            await world.read(ISSUE)
        assert len(world.transport.sent) - before == expected
    assert (await world.cost(COMMIT))[0] == FULL


# --- criterion 11 ---------------------------------------------------------------------------------


async def test_what_is_kept_shows_nothing(world: World) -> None:
    with captured_logs() as logs:
        await world.read(COMMIT)
        await world.read(ISSUE)
    kept = world.connector._evidence
    pair = kept.get(world.source, ALPHA)
    assert pair is not None
    shown = [repr(kept), str(kept), repr(kept._kept), repr(pair), str(pair), repr(world.connector)]
    text = " ".join([*shown, logs.getvalue()])
    for secret in (TOKEN, ORG, "alpha", "github:", "synthetic-user", "synthetic-team"):
        assert secret not in text


def test_nothing_is_left_of_what_ended() -> None:
    """Counters of calls that ended are removed, so an instance does not grow."""
    kept = KeptEvidence()
    for n in range(3):
        with kept.observing(n), kept.observing(None):
            pass
    assert not kept._running
    assert not kept._alone
