"""M05-20 criteria 2 to 4, call by call: the inventory kept for a pass is confirmed before it is
used, read again when it must be, and never partial. The synthetic organisations (``org_fake``)
over the real mirror store's local transport."""

from __future__ import annotations

import asyncio
import gc
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.connectors.github import (
    ApiUnavailable,
    GitHubConnector,
    ListingUnavailable,
    RateLimited,
)
from brain.connectors.github import repository_policy as repos
from brain.connectors.github.inventory import Repository
from brain.connectors.github.kept_inventory import (
    INVENTORY_MAX_AGE,
    BatchInventory,
    EntryStale,
    KeptInventory,
    confirms,
)
from brain.connectors.github.thread_listings import Thread
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Fetcher,
    FetchFailed,
    KnownItems,
    MirrorStore,
    Source,
)
from brain.testing.fake_fetch import FAKE_PUBLIC_ADDRESS, replay_fetcher
from tests.connectors.github.git_support import (
    GitRig,
    SyncRecorder,
    git,  # noqa: F401
    git_run,
)
from tests.connectors.github.kit_scenario import token_settings
from tests.connectors.github.org_fake import (
    ALPHA,
    BETA,
    ELSEWHERE,
    ETA,
    GAMMA,
    ORG,
    ORG2,
    ZETA,
    GitHubModel,
    OrgTransport,
)
from tests.connectors.github.org_fake import Thread as Listed
from tests.connectors.github.org_git import Remotes, build
from tests.connectors.github.sync_support import record
from tests.connectors.github.test_change_keys import Counting

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

RECORD = re.compile(r"/repositories/(\d+)$")
ORG_URL = "https://api.github.com/orgs/synthetic-org"
Mutate = Callable[["World"], None]


@dataclass
class World:
    """One organisation and one connector, driven batch by batch."""

    model: GitHubModel
    remotes: Remotes
    rig: GitRig
    now: list[float]
    batches: list[ChangeBatch] = field(default_factory=list)

    @property
    def transport(self) -> OrgTransport:
        assert isinstance(self.rig.transport, OrgTransport)
        return self.rig.transport

    def asked(self, since: int = 0) -> list[str]:
        return [hop.url for hop in self.transport.sent[since:]]

    def readings(self, since: int = 0) -> int:
        """How often the inventory was read: once per organisation object of the first one."""
        return self.asked(since).count(ORG_URL)

    async def batch(self, *, fresh: bool = False, source: Source | None = None) -> ChangeBatch:
        """The next batch of the pass; ``fresh``: as a new connector instance gives it."""
        at = self.batches[-1].next_checkpoint if self.batches else None
        if fresh:
            self.rig.connector._inventory = KeptInventory()
        found = await self.rig.connector.changes(source or self.rig.source, at)
        self.batches.append(found)
        return found

    async def rest(self, *, fresh: bool = False) -> list[ChangeBatch]:
        while not self.batches[-1].complete:
            assert len(self.batches) < 60
            await self.batch(fresh=fresh)
        return self.batches


def api(transport: Any, source_id: UUID) -> Fetcher:
    answers = {"api.github.com": (FAKE_PUBLIC_ADDRESS,)}
    return replay_fetcher(transport, source_id=source_id, answers=answers)


@dataclass
class Shared:
    """One set of bare repositories for the module, built once and never written to again."""

    root: Path
    built: Remotes | None = None

    async def remotes(self) -> Remotes:
        """A copy of them for one test; ``BETA`` has the branch ``other`` too."""
        if self.built is None:
            self.built = await build(GitHubModel(), self.root)
            refs = self.built.paths[BETA] / "refs" / "heads"
            refs.mkdir(parents=True, exist_ok=True)
            head = self.built.heads[BETA]
            (refs / "other").write_text(f"{head}\n", encoding="ascii")
        return replace(self.built, urls=dict(self.built.urls))


_shared: list[Shared] = []


@pytest.fixture(scope="module", autouse=True)
def shared(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    _shared.append(Shared(tmp_path_factory.mktemp("remotes")))
    yield
    _shared.clear()


async def world(tmp_path: Path, name: str = "world", **urls: int) -> World:
    root = tmp_path / name
    root.mkdir()
    model = GitHubModel()
    remotes = await _shared[0].remotes()
    for renamed, number in urls.items():
        full = renamed.replace("__", "/").replace("_", "-")
        remotes.urls[f"https://github.com/{full}.git"] = remotes.paths[number]
    now = [0.0]

    def connector(client: Any, ticks: Any) -> GitHubConnector:
        return GitHubConnector(now=ticks, client_factory=client, monotonic=lambda: now[0])

    rig = git_run(
        root,
        OrgTransport(model),
        remotes.urls,
        settings=token_settings(),
        connector=connector,
        source_id=uuid4(),
    )
    rig.source = replace(rig.source, fetcher=api(rig.transport, rig.source.id))
    return World(model, remotes, rig, now)


async def test_a_pass_reads_it_once(tmp_path: Path) -> None:
    made = await world(tmp_path)
    await made.batch()
    await made.rest()
    assert len(made.batches) > 5
    assert made.readings() == 1


# --- criterion 2: confirmed before use --------------------------------------------------------


def unnamed(batches: list[ChangeBatch]) -> list[ChangeBatch]:
    """``batches`` with one name for every history: each mirror makes a name of its own."""
    return [replace(b, histories=tuple((c, "0" * 32) for c, _ in b.histories)) for b in batches]


def changed(**fields: Any) -> Mutate:
    def apply(made: World) -> None:
        made.model.changed[BETA] = fields

    return apply


def renamed(made: World) -> None:
    made.model.repos[BETA].name = "renamed"


def branched(made: World) -> None:
    made.model.repos[BETA].default_branch = "other"


def transferred(made: World) -> None:
    made.model.repos[BETA].owner = ELSEWHERE


def deleted(made: World) -> None:
    del made.model.repos[BETA]


NEW_LOGIN = {"login": "synthetic-renamed", "id": 500, "type": "Organization"}
CHANGES: dict[str, Mutate] = {
    "owner.login": changed(owner=NEW_LOGIN),
    "name": renamed,
    "description": changed(description="Synthetic, edited"),
    "default_branch": branched,
    "visibility": changed(visibility="internal"),
    "private": changed(private=True),
    "archived": changed(archived=True),
    "disabled": changed(disabled=True),
    "updated_at": changed(updated_at="2026-05-02T10:00:00Z"),
    "pushed_at": changed(pushed_at="2026-05-02T10:00:00Z"),
    "owner.id": transferred,
    "has_issues": changed(has_issues=False),
    "deleted": deleted,
}


async def through(tmp_path: Path, name: str, mutate: Mutate, *, fresh: bool) -> World:
    """A pass in which ``mutate`` runs after its first batch, which read the inventory and ended
    after the sync of ``ALPHA``, so before ``BETA`` is reached."""
    names = {"synthetic_org__renamed": BETA, "synthetic_renamed__beta": BETA}
    made = await world(tmp_path, name, **names)
    made.model.repos[BETA].threads = {
        1: Listed("issue", "Synthetic beta issue"),
        2: Listed("pull", "Synthetic beta pull"),
    }
    made.model.repos = {n: made.model.repos[n] for n in (ALPHA, BETA, ETA)}  # each is a sync
    first = await made.batch(fresh=fresh)
    assert first.next_checkpoint.value.startswith(f"v3:git:{ALPHA}:")
    mutate(made)
    await made.rest(fresh=fresh)
    return made


@pytest.mark.parametrize("field_name", list(CHANGES))
async def test_a_changed_repository_is_read_again(tmp_path: Path, field_name: str) -> None:
    kept = await through(tmp_path, "kept", CHANGES[field_name], fresh=False)
    fresh = await through(tmp_path, "fresh", CHANGES[field_name], fresh=True)
    assert unnamed(kept.batches) == unnamed(fresh.batches)
    assert kept.readings() == 2
    assert fresh.readings() == len(fresh.batches)
    reported = [change.external_id for batch in kept.batches for change in batch.changes]
    assert (f"repo/{BETA}" in reported) == (field_name not in ("owner.id", "deleted"))
    assert (f"repo/{BETA}/issue/1" in reported) == (
        field_name not in ("owner.id", "deleted", "disabled", "has_issues")
    )
    assert f"repo/{ETA}" in reported


@pytest.mark.parametrize("status", [404, 410, 403, "another-id"])
async def test_an_answer_that_confirms_nothing(tmp_path: Path, status: int | str) -> None:
    """While the listing still holds the repository: the same pass as a new connector's."""

    def answers(made: World) -> None:
        if isinstance(status, int):
            made.model.once[BETA] = status
            return
        made.model.record_changed[BETA] = {"id": GAMMA}

        async def confirmed(url: str) -> None:  # from the next reading on it is right again
            if url == ORG_URL:
                made.model.record_changed.clear()

        made.transport.hook = confirmed

    kept = await through(tmp_path, "kept", answers, fresh=False)
    fresh = await through(tmp_path, "fresh", lambda _: None, fresh=True)
    assert unnamed(kept.batches) == unnamed(fresh.batches)
    assert kept.readings() == 2


@pytest.mark.parametrize("case", ["500", "rate-limit"])
async def test_an_error_of_the_confirmation_raises(tmp_path: Path, case: str) -> None:
    made = await world(tmp_path)
    await made.batch()

    def limited(url: str) -> bool:
        return case == "rate-limit" and url.endswith(f"/repositories/{BETA}")

    made.transport.limited = limited
    if case == "500":

        async def failing(url: str) -> None:
            if url.endswith(f"/repositories/{BETA}"):
                made.model.once[BETA] = 500

        made.transport.hook = failing
    with pytest.raises(ApiUnavailable if case == "500" else RateLimited) as raised:
        await made.batch()
    assert raised.value.__context__ is None
    made.transport.limited = made.transport.hook = None
    before = len(made.transport.sent)
    await made.batch()
    assert made.readings(before) == 1


async def test_a_record_that_always_differs(tmp_path: Path) -> None:
    """What is reported and synced comes from the listing, and the pass ends."""

    def differs(made: World) -> None:
        for number in made.model.repos:
            made.model.record_changed[number] = {"description": "Synthetic, as the record says"}

    kept = await through(tmp_path, "kept", differs, fresh=False)
    fresh = await through(tmp_path, "fresh", differs, fresh=True)
    assert unnamed(kept.batches) == unnamed(fresh.batches)
    assert kept.readings() <= len(kept.batches)
    changes = [change for batch in kept.batches for change in batch.changes]
    reported = {c.external_id: c.source_revision for c in changes if c.external_id.count("/") == 1}
    assert reported == {
        f"repo/{number}": repos.revision(kept.model.record(repo))  # the listing's, not the record's
        for number, repo in kept.model.repos.items()
    }


async def test_a_batch_confirms_nothing_after_it_read(tmp_path: Path) -> None:
    """At most one inventory reading per batch: here ``ALPHA`` and ``BETA`` are in one batch."""
    made = await world(tmp_path)
    for number in made.model.repos:
        made.model.repos[number].disabled = True  # no sync: one batch for all
        made.model.record_changed[number] = {"description": "Synthetic, as the record says"}
    made.batches.append(ChangeBatch([], Checkpoint(f"v3:thread:{ALPHA}:0"), False))
    keep(made)
    batch = await made.batch()
    assert batch.complete
    assert made.readings() == 1
    assert [url for url in made.asked() if RECORD.search(url)] == [
        f"https://api.github.com/repositories/{BETA}"
    ]


def keep(made: World) -> None:
    """Keep what the listing gives now, as an earlier batch would have."""
    model = made.model
    usable = tuple(Repository(n, model.record(repo)) for n, repo in sorted(model.repos.items()))
    made.rig.connector._inventory.keep(made.rig.source, usable, made.now[0])


@pytest.mark.parametrize("form", ["repo", "lost"])
async def test_a_resume_that_syncs_is_confirmed(tmp_path: Path, form: str) -> None:
    """``v3:repo:<id>``, and a ``v3:git:`` whose commits the mirror lost."""
    made = await world(tmp_path, synthetic_org__alpha_2=ALPHA)
    await made.batch()  # ``ALPHA`` has a mirror
    made.model.repos[ALPHA].name = "alpha-2"
    sha = "a" * 40
    at = f"v3:repo:{ALPHA}" if form == "repo" else f"v3:git:{ALPHA}:{sha}:{sha}:1"
    made.batches.append(ChangeBatch([], Checkpoint(at), False))
    before = len(made.transport.sent)
    batch = await made.batch()  # with the kept name the check would raise ``MirrorMoved``
    assert batch.next_checkpoint.value.startswith(f"v3:git:{ALPHA}:")
    assert made.readings(before) == 1


async def test_a_resume_without_a_sync_is_not_confirmed(tmp_path: Path) -> None:
    made = await world(tmp_path)
    await made.batch()
    before = len(made.transport.sent)
    await made.batch()  # the Git list and the threads of ``ALPHA``, then ``BETA``
    records = [url for url in made.asked(before) if RECORD.search(url)]
    # ``BETA``: its confirmation, then the check after its sync
    assert records == [f"https://api.github.com/repositories/{BETA}"] * 2


@pytest.mark.parametrize(
    ("listed", "read", "same"),
    [
        ({}, {}, True),
        ({"has_issues": True}, {"has_issues": True}, True),
        ({"has_issues": True}, {"has_issues": False}, False),
        ({"has_issues": False}, {}, False),
        ({"has_issues": False}, {"has_issues": 0}, False),
        ({"stargazers_count": 1}, {"stargazers_count": 2}, True),
    ],
)
def test_confirms(listed: dict[str, Any], read: dict[str, Any], same: bool) -> None:
    assert confirms(record(1) | listed, record(1) | read) is same


def test_no_record_confirms_nothing() -> None:
    assert not confirms(record(1), None)
    assert not confirms(record(1), [record(1)])


# --- a repository found gone ------------------------------------------------------------------


async def test_a_gone_repository_drops_what_is_kept(tmp_path: Path) -> None:
    """The first repository is deleted between two pages of the listing: the entries after it
    move up, and one (``GAMMA``, the first of the second page) is in neither page. The batch that
    finds the deleted one gone at its threads reads the inventory again, so the pass has it."""
    made = await world(tmp_path)

    async def shifts(url: str) -> None:
        if "/orgs/synthetic-org/repos" in url and "&page=2" in url:
            made.model.repos.pop(ALPHA, None)

    made.transport.hook = shifts
    await made.batch()
    made.transport.hook = None
    assert made.batches[0].next_checkpoint == Checkpoint(f"v3:thread:{ALPHA}:0")
    held = made.rig.connector._inventory.get(made.rig.source)
    assert held is not None
    assert GAMMA not in [repository.id for repository in held]
    await made.rest()
    reported = [change.external_id for batch in made.batches for change in batch.changes]
    assert f"repo/{GAMMA}" in reported
    assert made.readings() == 2


async def test_gone_in_the_batch_that_read_it(tmp_path: Path) -> None:
    """That batch goes on with its own reading, and the next one reads again."""
    made = await world(tmp_path)
    made.batches.append(ChangeBatch([], Checkpoint(f"v3:thread:{ALPHA}:0"), False))
    made.model.record_404.add(ALPHA)
    await made.batch()
    assert made.readings() == 1
    assert made.rig.connector._inventory.get(made.rig.source) is None
    await made.batch()
    assert made.readings() == 2


# --- criterion 3: read again ------------------------------------------------------------------


async def test_read_at_the_start_of_each_pass(tmp_path: Path) -> None:
    made = await world(tmp_path)
    await made.batch()
    await made.rest()
    assert made.rig.connector._inventory.get(made.rig.source) is None  # dropped by the last batch
    await made.batch()
    assert made.readings() == 2
    # and when a pass starts again while an earlier one was not finished
    for value in (None, Checkpoint("v3:start"), Checkpoint("no checkpoint")):
        before = made.readings()
        await made.rig.connector.changes(made.rig.source, value)
        assert made.readings() == before + 1


async def test_read_when_too_old(tmp_path: Path) -> None:
    made = await world(tmp_path)
    await made.batch()
    made.now[0] = INVENTORY_MAX_AGE
    await made.batch()
    assert made.readings() == 1
    made.now[0] = INVENTORY_MAX_AGE + 1
    await made.batch()
    assert made.readings() == 2


async def test_its_age_counts_from_before_its_first_request(tmp_path: Path) -> None:
    made = await world(tmp_path)

    async def slow(url: str) -> None:
        if url == ORG_URL:
            made.now[0] = 1.0

    made.transport.hook = slow
    await made.batch()
    made.transport.hook = None
    made.now[0] = INVENTORY_MAX_AGE + 0.5
    await made.batch()
    assert made.readings() == 2


async def test_a_new_instance_reads_its_own(tmp_path: Path) -> None:
    made = await world(tmp_path)
    await made.batch()
    await made.batch(fresh=True)
    assert made.readings() == 2


@pytest.mark.parametrize("other", ["id", "settings"])
async def test_kept_for_one_source(tmp_path: Path, other: str) -> None:
    made = await world(tmp_path)
    await made.batch()
    source = made.rig.source
    if other == "id":
        chosen = uuid4()
        changed_source = Source(
            chosen,
            "github",
            source.config,
            made.rig.reads.reader(),
            source.limits,
            api(made.transport, chosen),
        )
        changed_source = replace(changed_source, known=KnownItems(chosen, Counting()))
        made.batches.append(ChangeBatch([], Checkpoint(f"v3:thread:{ZETA}:0"), False))
    else:
        settings = token_settings() | {"anonymous_public": False}
        changed_source = replace(source, config=settings)
    before = made.readings()
    await made.batch(source=changed_source)
    assert made.readings() == before + 1


FAILURES = (RuntimeError, FetchFailed)  # an error of the transport reads as the second
Stage = Callable[[World, pytest.MonkeyPatch, BaseException], None]


def at_url(end: str) -> Stage:
    def arm(made: World, _: pytest.MonkeyPatch, error: BaseException) -> None:
        async def hook(url: str) -> None:
            if url.split("?")[0].endswith(end):
                raise error

        made.transport.hook = hook

    return arm


def at_sync(_: World, patch: pytest.MonkeyPatch, error: BaseException) -> None:
    async def before(_store: MirrorStore, _key: str) -> None:
        raise error

    SyncRecorder(before=before).install(patch)


def at_lookup(made: World, patch: pytest.MonkeyPatch, error: BaseException) -> None:
    async def lookup(_ids: object) -> object:
        raise error

    patch.setattr(made.rig.known, "lookup", lookup)


STAGES: dict[str, Stage] = {
    "inventory": at_url("/repos"),
    "confirmation": at_url(f"/repositories/{BETA}"),
    "sync": at_sync,
    "threads": at_url(f"/repositories/{ALPHA}/pulls"),
    "lookup": at_lookup,
}


@pytest.fixture
def errors() -> dict[str, BaseException]:
    return {"raised": RuntimeError("synthetic"), "cancelled": asyncio.CancelledError()}


@pytest.mark.parametrize("how", ["raised", "cancelled"])
@pytest.mark.parametrize("stage", list(STAGES))
async def test_an_exception_drops_it(
    tmp_path: Path, errors: dict[str, BaseException], stage: str, how: str
) -> None:
    made = await world(tmp_path)
    await made.batch()
    if stage == "inventory":  # a batch that reads it in the middle of a pass
        made.model.changed[BETA] = {"description": "Synthetic, edited"}
    with pytest.MonkeyPatch.context() as patch:
        STAGES[stage](made, patch, errors[how])
        with pytest.raises(asyncio.CancelledError if how == "cancelled" else FAILURES):
            await made.batch()
    made.transport.hook = None
    assert made.rig.connector._inventory.get(made.rig.source) is None
    before = len(made.transport.sent)
    await made.batch()
    assert made.readings(before) == 1


# --- criterion 4: never partial ---------------------------------------------------------------


@pytest.mark.parametrize("login", [ORG, ORG2])
async def test_an_incomplete_inventory_is_not_kept(tmp_path: Path, login: str) -> None:
    """It raises on a later page of the first organisation, or at the later organisation."""
    made = await world(tmp_path)
    if login == ORG:
        made.model.broken_listing = ORG
    else:

        async def hook(url: str) -> None:
            if f"/orgs/{ORG2}/repos" in url:
                made.model.broken_listing = ORG2
                raise RuntimeError("synthetic")

        made.transport.hook = hook
    with pytest.raises(ListingUnavailable if login == ORG else FAILURES):
        await made.batch()
    made.transport.hook, made.model.broken_listing = None, None
    assert made.rig.connector._inventory.get(made.rig.source) is None
    made.batches.append(ChangeBatch([], Checkpoint(f"v3:thread:{ZETA}:0"), False))
    before = made.readings()
    await made.batch()
    assert made.readings() == before + 1


# --- what is kept -----------------------------------------------------------------------------


async def test_no_thread_listing_is_kept(tmp_path: Path) -> None:
    """The thread listings of a batch are gone when it returns: only repositories are kept."""
    made = await world(tmp_path)
    await made.batch()
    await made.batch()  # it read the threads of ``ALPHA``
    held = made.rig.connector._inventory.get(made.rig.source)
    assert held is not None
    assert {type(entry) for entry in held} == {Repository}
    gc.collect()
    assert not [found for found in gc.get_objects() if type(found) is Thread]


async def test_the_other_methods_neither_read_nor_write_it(tmp_path: Path) -> None:
    made = await world(tmp_path)
    connector, source = made.rig.connector, made.rig.source
    found = await connector.discover(source)
    assert connector._inventory.get(source) is None
    await made.batch()
    held = connector._inventory.get(source)
    assert held is not None
    before = made.readings()
    await connector.discover(source)
    assert made.readings() == before + 1
    ref = next(item.ref for item in found.items if item.ref.external_id == f"repo/{BETA}")
    asked = len(made.transport.sent)
    await connector.fetch(source, ref)
    await connector.permissions(source, ref)
    assert len([url for url in made.asked(asked) if RECORD.search(url)]) == 2
    assert connector._inventory.get(source) is held


async def test_repr_shows_nothing(tmp_path: Path) -> None:
    made = await world(tmp_path)
    await made.batch()
    kept = made.rig.connector._inventory
    settings: Any = None
    client: Any = None
    texts = [
        repr(kept),
        repr(kept._kept),
        repr(BatchInventory(made.rig.source, client, settings, kept, start=False)),
        repr(EntryStale()),
    ]
    assert texts == ["<KeptInventory>", "<Kept>", "<BatchInventory>", "EntryStale()"]
