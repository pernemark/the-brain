"""Two onboarding writes at once (M12-8 criterion 4, races (a) to (d)), on real PostgreSQL.

The first write is stopped inside its transaction, at its last write. The second starts, and must
be seen waiting for a lock before the first goes on: a write that takes no lock fails the test
instead of winning by luck. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import psycopg
import pytest

from brain.core.catalog import secret_bindings, sources
from brain.operations import onboard, onboard_stop
from brain.operations.onboard_definition import Definition
from brain.operations.onboard_source import Refused
from tests.operations.onboard_support import Desk

pytestmark = pytest.mark.anyio
WAIT = 20.0
ONE = {"credential_ref": "wiki_token"}
OTHER = {**ONE, "url": "https://elsewhere.test"}
Conn = psycopg.AsyncConnection[Any]
Write = Callable[[Conn], Awaitable[object]]


class Race:
    def __init__(self, desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
        self.desk = desk
        self.patch = monkeypatch
        self.settings = desk.settings

    def add(self, config: dict[str, Any]) -> Write:
        definition = Definition("wiki", self.desk.type, config)
        return lambda conn: onboard.add(
            conn, definition, self.settings, [self.desk.type], person=True
        )

    def update(self, config: dict[str, Any]) -> Write:
        definition = Definition("wiki", self.desk.type, config)
        return lambda conn: onboard.update(
            conn, "wiki", definition, self.settings, [self.desk.type], person=True
        )

    def enable(self) -> Write:
        return lambda conn: onboard.enable(conn, "wiki", self.settings, person=True)

    def unbind(self) -> Write:
        async def write(conn: Conn) -> bool:
            source_id = await sources.id_by_name(conn, "wiki")
            assert source_id is not None
            return (await onboard_stop.unbind(conn, source_id)).changed

        return write

    async def _waiting(self, pid: int) -> bool:
        found = await self.desk.rows(
            "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", pid
        )
        return found == [("Lock",)]

    async def run(
        self, first: Write, second: Write, *, module: Any = sources, stop_at: str = "upsert"
    ) -> tuple[object, object]:
        """The results (a :class:`Refused` as a value) of ``first``, stopped at its call of
        ``module.stop_at``, and of ``second``, which waits for it."""
        reached, go = asyncio.Event(), asyncio.Event()
        real = getattr(module, stop_at)
        async with (
            await psycopg.AsyncConnection.connect(self.desk.url, autocommit=True) as one,
            await psycopg.AsyncConnection.connect(self.desk.url, autocommit=True) as two,
        ):

            async def stopping(conn: Conn, *args: Any, **kwargs: Any) -> Any:
                if conn is one:
                    reached.set()
                    await go.wait()
                return await real(conn, *args, **kwargs)

            self.patch.setattr(module, stop_at, stopping)
            async with asyncio.timeout(WAIT):
                running = asyncio.ensure_future(first(one))
                await asyncio.wait(
                    {running, asyncio.ensure_future(reached.wait())},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                assert reached.is_set(), "the first write never reached its write"
                following = asyncio.ensure_future(second(two))
                while not await self._waiting(two.info.backend_pid):
                    assert not following.done(), "the second write did not wait for the first"
                    await asyncio.sleep(0.02)
                go.set()
                results = await asyncio.gather(running, following, return_exceptions=True)
        for each in results:
            if isinstance(each, BaseException) and not isinstance(each, Refused):
                raise each
        return results[0], results[1]


@pytest.fixture
def race(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Race:
    return Race(desk, monkeypatch)


async def test_a_two_adds_of_one_name(desk: Desk, race: Race) -> None:
    first, second = await race.run(race.add({"a": 1}), race.add({"a": 2}))
    assert isinstance(first, onboard.Shown)
    assert isinstance(second, Refused)
    assert second.code == "name_taken"
    row = await desk.source()
    assert (row.config, row.enabled) == ({"a": 1}, False)


async def test_b_enable_waits_for_update(desk: Desk, race: Race) -> None:
    await desk.ready("wiki", ONE, enable=False)
    first, second = await race.run(race.update(OTHER), race.enable())
    assert isinstance(first, onboard.Shown)
    assert isinstance(second, Refused)
    assert "`outdated`" in str(second)
    assert not (await desk.source()).enabled


async def test_b_and_c_update_waits_for_enable(desk: Desk, race: Race) -> None:
    """``enable`` stands between its gate and its write: ``update`` waits, then keeps the flag it
    reads under its own lock."""
    digest = await desk.ready("wiki", ONE, enable=False)
    first, second = await race.run(race.enable(), race.update(OTHER))
    assert isinstance(first, onboard.Shown)
    assert first.row.config == ONE  # what was enabled is what the gate judged
    assert first.plan.digest == digest
    assert isinstance(second, onboard.Shown)
    row = await desk.source()
    assert (row.enabled, row.config) == (True, OTHER)
    assert (await desk.ok("show", "wiki"))["binding"] == "outdated"


async def test_d_unbind_waits_for_enable(desk: Desk, race: Race) -> None:
    await desk.ready("wiki", ONE, enable=False)
    first, second = await race.run(race.enable(), race.unbind())
    assert isinstance(first, onboard.Shown)
    assert second is True
    assert (await desk.source()).enabled
    assert await desk.rows("SELECT count(*) FROM source_secret_bindings") == [(0,)]


async def test_d_enable_waits_for_unbind(desk: Desk, race: Race) -> None:
    await desk.ready("wiki", ONE, enable=False)
    first, second = await race.run(
        race.unbind(), race.enable(), module=secret_bindings, stop_at="unbind"
    )
    assert first is True
    assert isinstance(second, Refused)
    assert "`none`" in str(second)
    assert not (await desk.source()).enabled
    assert await desk.rows("SELECT count(*) FROM source_secret_bindings") == [(0,)]


async def test_two_names_do_not_wait_for_each_other(desk: Desk) -> None:
    async with (
        await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as one,
        await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as two,
        one.transaction(),
    ):
        await onboard.add(
            one, Definition("a", desk.type, {}), desk.settings, [desk.type], person=True
        )
        async with asyncio.timeout(WAIT):
            await onboard.add(
                two, Definition("b", desk.type, {}), desk.settings, [desk.type], person=True
            )
