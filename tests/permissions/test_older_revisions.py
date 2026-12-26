"""An older revision only for those who could read it (M10-17 criteria 2, 6 and 10): the asset is
visible now and the caller is named by the last ``known`` evidence recorded for that revision.

Real PostgreSQL; the evidence is written by ``evidence.record`` in the engine's order, the revision
before the evidence that was read for it. Synthetic data only.
"""

from __future__ import annotations

import itertools
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.api.snapshot import snapshot
from brain.core.principals import PUBLIC, Subject
from brain.permissions import revision_facts
from brain.permissions.revision_facts import UNAVAILABLE, RevisionFacts, Unavailable, pinned
from tests.permissions.revision_support import CAPTURED, add_revision
from tests.permissions.support import FRESHNESS, AConn, grant, new_asset, new_source, scope, user
from tests.permissions.test_revision_facts import AfterRows

pytestmark = pytest.mark.anyio

A, B, C = "fake:team/a", "fake:team/b", "fake:team/c"
IN_A, IN_B, IN_BOTH, IN_C = user("ann", A), user("ben", B), user("bob", A, B), user("cas", C)
CALLERS = (IN_A, IN_B, IN_BOTH, IN_C)
STEP = timedelta(minutes=1)


class Item:
    """One item whose text and rights change step by step, each read a minute after the last."""

    def __init__(self, conn: AConn, source: UUID, asset: UUID) -> None:
        self.conn, self.source, self.asset = conn, source, asset
        self.at = datetime.now(UTC) - timedelta(hours=3)

    async def text(self, name: str) -> UUID:
        return await add_revision(self.conn, self.asset, name, at=CAPTURED)

    async def read(self, *principals: str, status: str = "known", wait: bool = True) -> UUID:
        """The next read of the item's permissions; at the time of the last one without ``wait``."""
        self.at += STEP * wait
        return await grant(self.conn, self.asset, principals, status=status, read_at=self.at)

    async def asked(
        self, who: Subject, name: str, conn: Any = None
    ) -> RevisionFacts | Unavailable | None:
        within = scope(self.source, principals=who)
        return await pinned(conn or self.conn, who, within, self.asset, name, freshness=FRESHNESS)

    async def readers(self, name: str) -> list[str]:
        """Who of ``CALLERS`` gets the revision ``name``. The others get one of two answers, by
        what they may see now alone."""
        got = []
        for who in CALLERS:
            answer = await self.asked(who, name)
            if isinstance(answer, RevisionFacts):
                assert answer.source_revision == name
                got.append(who.identity)
            else:
                assert answer is await self.asked(who, "never-recorded")
        return got


@pytest.fixture
async def item(aconn: AConn) -> Item:
    source = await new_source(aconn)
    return Item(aconn, source, await new_asset(aconn, source))


@pytest.fixture
async def second(migrated_database_url: str) -> AsyncIterator[AConn]:
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        yield conn


ALL = ["ann", "ben", "bob", "cas"]
# The principals of the first text and who has one of them.
RIGHTS: dict[tuple[str, ...], list[str]] = {
    (A,): ["ann", "bob"],
    (B,): ["ben", "bob"],
    (A, B): ["ann", "ben", "bob"],
    (PUBLIC,): ALL,
    (A, PUBLIC): ALL,
    (): [],
}


async def test_each_caller_gets_the_revisions_whose_time_he_shares(item: Item) -> None:
    """2: rights that become wider, narrower, other ones and wide again."""
    times: list[tuple[str, ...]] = [(A,), (A, B), (B,), (C,), (PUBLIC,), (), (A, B)]
    for number, now in enumerate(times):
        await item.text(f"r{number}")
        await item.read(*now)
        seen = set(RIGHTS.get(now, ["cas"]))
        for older, then in enumerate(times[: number + 1]):
            named = set(RIGHTS.get(then, ["cas"]))
            assert set(await item.readers(f"r{older}")) == named & seen, (number, older)


@pytest.mark.parametrize("then", list(RIGHTS))
async def test_the_evidence_of_the_time_gives_nothing_to_who_does_not_see_the_item(
    item: Item, then: tuple[str, ...]
) -> None:
    """2: whoever could read the old text and may not see the item now gets the answer of an item
    that never existed, and who may see it needs the evidence of the time too."""
    await item.text("old")
    await item.read(*then)
    await item.text("new")
    await item.read(C)
    for who in CALLERS:
        answer = await item.asked(who, "old")
        if who is not IN_C:
            assert answer is None
        else:
            assert (answer is not UNAVAILABLE) is ("cas" in RIGHTS[then])


# What was read while the old text was the current one, in its order, and who could read it last.
READS: list[tuple[list[Sequence[str]], list[str]]] = [
    ([(A,), (B,), (A,)], ["ann", "bob"]),  # let in, taken out and let in again
    ([(A,), (A, B)], ["ann", "ben", "bob"]),  # let in while it was the text
    ([(A, B), (A,)], ["ann", "bob"]),  # taken out at its last read
    ([(PUBLIC,), (B,)], ["ben", "bob"]),
    ([(A, B), ()], []),
    ([(B,), (PUBLIC,)], ALL),
]


@pytest.mark.parametrize(("reads", "named"), READS)
async def test_the_last_read_of_a_revision_says_who_could_read_it(
    item: Item, reads: list[Sequence[str]], named: list[str]
) -> None:
    """2. Mutation: any ``known`` row of the revision is enough."""
    await item.text("old")
    for principals in reads:
        await item.read(*principals)
    await item.text("new")
    await item.read(PUBLIC)
    assert await item.readers("old") == named
    assert await item.readers("new") == ALL


@pytest.mark.parametrize(
    ("rows", "named"),
    [
        ([(A, B), (A,)], ["ann", "bob"]),
        ([(A,), (B,)], ["bob"]),  # each row names him, by another principal
        ([(A,), (A, B), (A, PUBLIC)], ["ann", "bob"]),
        ([(A, B), (B,), (A, B)], ["ben", "bob"]),
        ([(PUBLIC,), (C,)], ["cas"]),
        ([(A, B), (A,), ()], []),
        ([(A, B), (A, B)], ["ann", "ben", "bob"]),
    ],
)
async def test_of_reads_of_the_same_time_each_names_the_caller(
    item: Item, rows: list[Sequence[str]], named: list[str]
) -> None:
    """2: in every order of the rows, and each of them is asked. A read before them counts for
    nothing. Mutation: one of them is enough."""
    for number, order in enumerate(itertools.permutations(rows)):
        await item.text(f"old{number}")
        await item.read(PUBLIC)
        for index, principals in enumerate(order):
            await item.read(*principals, wait=index == 0)
        stored = await (
            await item.conn.execute(
                "SELECT count(*), count(DISTINCT read_at) FROM permission_evidence e "
                "JOIN asset_revisions r ON r.id = e.revision_id "
                "WHERE r.asset_id = %s AND r.source_revision = %s AND e.read_at = %s",
                (item.asset, f"old{number}", item.at),
            )
        ).fetchone()
        assert stored == (len(rows), 1)
        await item.text(f"new{number}")
        await item.read(PUBLIC)
        assert await item.readers(f"old{number}") == named, order


@pytest.mark.parametrize("backwards", [False, True])
async def test_the_time_of_the_read_counts_and_not_that_of_the_record(
    item: Item, backwards: bool
) -> None:
    """2: ``recorded_at`` is the machine's clock, which can step between two writes. The rows are
    written by hand for it. Mutation: the last one is told by ``recorded_at``."""
    old = await item.text("old")
    for order, principals in enumerate(([A, B], [A], [A, B], [B])):
        await item.conn.execute(
            "INSERT INTO permission_evidence (asset_id, status, principals, read_at, "
            "recorded_at, revision_id) VALUES (%s, 'known', %s, %s, %s, %s)",
            (item.asset, principals, item.at + order * STEP, _recorded(order, backwards), old),
        )
    await item.text("new")
    item.at += 10 * STEP
    await item.read(PUBLIC)
    assert await item.readers("old") == ["ben", "bob"]


def _recorded(order: int, backwards: bool) -> datetime:
    return CAPTURED + (-order if backwards else order) * STEP


@pytest.mark.parametrize("wait", [True, False], ids=["later", "of the same time"])
@pytest.mark.parametrize("status", ["unknown", "error"])
async def test_a_failed_read_neither_gives_nor_takes(item: Item, status: str, wait: bool) -> None:
    """3: it is not the last ``known`` one, and names nobody. It can have the time of that one
    (``record_unreadable``). Mutations: it is counted, for the last time or for the rows of it."""
    await item.text("read")
    await item.read(A)
    await item.read(status=status, wait=wait)
    await item.text("never read")
    await item.read(status=status)
    await item.text("new")
    await item.read(PUBLIC)
    assert await item.readers("read") == ["ann", "bob"]
    assert await item.readers("never read") == []


async def test_a_caller_is_judged_by_the_groups_he_holds_now(item: Item) -> None:
    """2: not by those he held at the time, which nothing records."""
    await item.text("old")
    await item.read(A)
    await item.text("new")
    await item.read(A, B)
    moved_out, moved_in = user("cas", B), user("ben", A)
    assert await item.asked(moved_out, "old") is UNAVAILABLE
    assert isinstance(await item.asked(moved_in, "old"), RevisionFacts)


async def test_the_item_and_another_one_do_not_lend_their_evidence(item: Item) -> None:
    """2: neither a row of the item for another revision nor one of another item is enough.
    Mutation: any row of the item is enough."""
    other = Item(item.conn, item.source, await new_asset(item.conn, item.source))
    for one, first in ((item, B), (other, A)):
        await one.text("same name")
        await one.read(first)
        await one.text("next")
        await one.read(A)
        await one.text("last")
        await one.read(A, B)
    assert await item.readers("same name") == ["ben", "bob"]
    assert await other.readers("same name") == ["ann", "bob"]


# --- criterion 6: the counted part; the times are in the pull request ----------------------------


class Noted:
    """The given connection, with every statement and every row that it gave."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner
        self.statements: list[str] = []
        self.rows: list[Any] = []

    async def execute(self, query: Any, params: Any = None) -> Any:
        self.statements.append(bytes(query).decode())
        cursor = await self.inner.execute(query, params)
        rows = await cursor.fetchall()
        self.rows += rows

        class Given:
            async def fetchall(self) -> Any:
                return rows

            async def fetchone(self) -> Any:
                return rows[0] if rows else None

        return Given()


async def test_no_principal_that_the_caller_lacks_leaves_the_database(item: Item) -> None:
    """6: also when he has none of them; and one statement asks both, also for no such revision."""
    crowd = [f"fake:user/{number}" for number in range(2_000)]
    await item.text("old")
    for _ in range(5):
        await item.read(*crowd, A, B, C)
    await item.text("new")
    await item.read(A, C)
    for who, name, shared in (
        (IN_BOTH, "old", [A, B]),
        (IN_C, "old", [C]),
        (IN_A, "new", None),
        (IN_A, "never-recorded", None),
    ):
        noted = Noted(item.conn)
        await item.asked(who, name, noted)
        assert len(noted.statements) == 2
        (row,) = (row for row in noted.rows if row[0] == item.asset and len(row) > 11)
        assert (sorted(row[-1]) if row[-1] is not None else None) == shared
        assert not any(name in repr(noted.rows) for name in crowd)


async def test_a_read_of_the_current_text_asks_no_more_than_before(item: Item) -> None:
    """6: the two statements it had, and its own never names the evidence."""
    await item.text("new")
    await item.read(A)
    noted: Any = Noted(item.conn)
    found = await revision_facts.current(
        noted, IN_A, scope(item.source, principals=IN_A), [item.asset], freshness=FRESHNESS
    )
    assert list(found) == [item.asset]
    own, decision = noted.statements
    assert "permission_evidence" not in own
    assert "asset_revisions" not in decision


# --- criterion 10: one snapshot ------------------------------------------------------------------


async def test_without_one_snapshot_a_new_reader_would_get_the_text_of_before(
    item: Item, second: AConn
) -> None:
    """10: new text and new rights are committed between the two statements. The first says that
    "old" is the current text, whose evidence is that of now; the second sees the new evidence. So
    a connection without a snapshot gives the old text to who could never read it, which is what
    the module text warns of, and within one he is answered as before the change."""
    later = Item(second, item.source, item.asset)

    async def change() -> None:
        later.at = item.at
        await later.text("new")
        await later.read(B)

    for isolated in (True, False):
        await item.text("old")
        await item.read(A)
        hooked = AfterRows(item.conn, change)
        if isolated:
            async with snapshot(item.conn, statement_timeout_ms=60_000):
                during = await item.asked(IN_B, "old", hooked)
        else:
            during = await item.asked(IN_B, "old", hooked)
        assert hooked.then is None
        if isolated:
            assert during is None
        else:
            assert isinstance(during, RevisionFacts)
        assert await item.asked(IN_B, "old") is UNAVAILABLE
        item.at = later.at
