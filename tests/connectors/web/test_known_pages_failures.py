"""M12-53 criteria 6 and 8, through the engine: failures while known pages are asked, and the bound.

The real ``sync`` and ``reconcile`` handlers on real PostgreSQL; the replay site and the fake clock
of ``known_support``. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

import random
from collections.abc import Callable

import pytest

from .crawl_support import SITE, Page, html, status
from .known_support import BOTH, OTHER, Engine, Start, changing

pytestmark = pytest.mark.anyio

TRAP = "/x/x/x/x"  # a link that the trap rules refuse: the pass is incomplete, nothing is named
WARNING = "web known pages left unasked"


def named(*paths: str) -> dict[str, Page]:
    return {path: html(title=path) for path in paths}


async def cut(e: Engine) -> None:
    """Sync the whole site; then ``/`` links nothing but ``TRAP``, so every other page is known
    and out of reach."""
    await e.sync()
    e.put({"/": html(TRAP, title="Home")})
    await e.reconcile()  # "/" at its new content
    e.asked_by()


def linked(*paths: str) -> dict[str, Page]:
    """``/`` links ``paths``; ``/0`` is asked first and answers 401 by the time of the test."""
    return {"/": html("/0", *paths, title="Start")} | named("/0", *paths)


async def test_one_page_that_fails_is_hidden_until_it_answers(start: Start) -> None:
    async with start(linked("/a", "/b", "/c")) as e:
        await cut(e)
        whole = {"/", "/a", "/b", "/c"}
        e.put({"/0": status(401), "/b": status(503)})
        await e.reconcile()
        assert await e.live() == whole
        assert await e.shown() == whole - {"/b"}
        assert (await e.assets())["/b"]["evidence"] == "unknown"
        await e.reconcile()  # hidden, so asked last; it still fails
        assert await e.shown() == whole - {"/b"}
        e.put(named("/b"))
        await e.reconcile()
        assert await e.shown() == whole


@pytest.mark.parametrize("how", ["503", "timeout"])
async def test_neighbours_that_fail_do_not_give_the_host_up(start: Start, how: str) -> None:
    """The page asked between them is ``/`` first; it answers 401 by then and is deleted."""
    broken = ("/b", "/c", "/d")
    async with start(linked("/a", *broken, "/e", "/f")) as e:
        await cut(e)
        e.put({"/0": status(401)})
        for path in broken:
            if how == "503":
                e.put({path: status(503)})
            else:
                changing(e.w).failing[SITE + path] = "timeout"
        changing(e.w).before[f"{SITE}/b"] = lambda: e.put({"/": status(401)})
        await e.reconcile()
        thrice = [path for path in broken for _ in range(3)]
        assert e.asked_by() == [
            *["/", "/0", "/a"],
            *[*thrice[:3], "/", *thrice[3:6], "/a", *thrice[6:], "/a"],
            *["/e", "/f"],
        ]
        assert await e.live() == {"/a", *broken, "/e", "/f"}
        assert await e.shown() == {"/a", "/e", "/f"}


async def test_after_twenty_failures_the_rest_of_the_host_is_left(start: Start) -> None:
    broken = [f"/b{n:02}" for n in range(21)]
    away = ["https://third.test/x", "https://third.test/y"]  # after the first host in the view
    config = {"include": [{"host": "site.test"}, {"host": "third.test"}]}
    async with start(linked(*broken, "/c", *away), config) as e:
        await cut(e)
        e.put({"/0": status(401)} | dict.fromkeys(broken, status(503)))
        await e.reconcile()
        asked = e.asked_by()
        assert [asked.count(path) for path in broken] == [3] * 20 + [0]
        assert "/c" not in asked
        assert await e.live() == {"/", *broken, "/c", *away}
        assert await e.shown() == {"/", *away}


def goes_down(e: Engine) -> None:
    changing(e.w).before[f"{SITE}/b"] = lambda: changing(e.w).failing.update(
        {"site.test": "connect"}
    )


def asks_for_a_long_wait(e: Engine) -> None:
    e.put({"/b": status(503, (("Retry-After", "301"),))})


@pytest.mark.parametrize(
    ("happens", "seen"), [(goes_down, {"/a"}), (asks_for_a_long_wait, {"/", "/a"})]
)
async def test_a_host_that_ends_in_the_middle(
    start: Start, happens: Callable[[Engine], None], seen: set[str]
) -> None:
    """The pages before it count: ``/0`` is deleted. ``/`` is asked again when the host may be
    down, and what it gives then, nothing, is the newest that is known of it."""
    async with start(linked("/a", "/b", "/c", "/d")) as e:
        await cut(e)
        e.put({"/0": status(401)})
        happens(e)
        await e.reconcile()
        assert not {"/c", "/d"} & set(e.asked_by())
        assert await e.live() == {"/", "/a", "/b", "/c", "/d"}
        assert await e.shown() == seen


SECOND: dict[str, tuple[Callable[[Engine], None], bool]] = {
    "it answers": (lambda e: None, True),
    "robots.txt 500": (lambda e: e.put({f"{OTHER}/robots.txt": status(500)}), False),
    "robots.txt 503": (lambda e: e.put({f"{OTHER}/robots.txt": status(503)}), False),
    "no such host": (lambda e: changing(e.w).failing.update({"other.test": "dns"}), False),
}


@pytest.mark.parametrize("case", SECOND)
async def test_a_second_host_with_known_pages_alone(start: Start, case: str) -> None:
    happens, answers = SECOND[case]
    away = {f"{OTHER}/x", f"{OTHER}/y"}
    async with start(linked("/a", *away), {"include": BOTH}) as e:
        await cut(e)
        e.put({"/0": status(401)})
        happens(e)
        await e.reconcile()
        asked = e.asked_by()
        assert away <= set(asked) if answers else not away & set(asked)
        assert await e.live() == {"/", "/a", *away}
        assert await e.shown() == ({"/", "/a", *away} if answers else {"/", "/a"})


# --- the bound (criterion 8) ---


def unasked(caplog: pytest.LogCaptureFixture) -> list[int]:
    """The number in each warning since the last call; none holds an address."""
    found = [record for record in caplog.records if record.getMessage() == WARNING]
    counts = []
    for record in found:
        fields = record.__dict__["fields"]
        assert set(fields) == {"source_id", "count"}
        assert "site.test" not in str(record.__dict__)
        counts.append(fields["count"])
    caplog.clear()
    return counts


async def test_the_bound(start: Start, caplog: pytest.LogCaptureFixture) -> None:
    """``max_pages`` 4 and seven visible pages out of reach."""
    pages = [f"/k{n}" for n in range(7)]
    async with start({"/": html(*pages, title="Start")} | named(*pages)) as e:
        await e.sync()
        e.put({"/": html(TRAP, title="Home")})
        await e.configure(max_pages=4)
        caplog.clear()
        e.asked_by()
        await e.reconcile()
        assert e.asked_by() == ["/", *pages[:4], "/"]
        assert await e.live() == {"/", *pages}
        assert await e.shown() == {"/", *pages[:4]}
        assert unasked(caplog) == [3]
        await e.reconcile()  # the four again, and one of the three on top
        assert e.asked_by() == ["/", *pages[:5]]
        assert await e.live() == {"/", *pages}
        assert await e.shown() == {"/", *pages[:5]}
        assert unasked(caplog) == [2]
        await e.reconcile()  # its place is that of the fifth now
        assert e.asked_by() == ["/", *pages[:4], "/k5"]
        assert await e.shown() == {"/", *pages[:4], "/k5"}


async def test_the_hidden_ones_take_the_places_that_are_left(start: Start) -> None:
    """Of ``max_pages`` 11 the two that readers see take two: nine and two more are left."""
    pages = [f"/k{n:02}" for n in range(16)]
    async with start({"/": html(*pages, title="Start")} | named(*pages)) as e:
        await e.sync()
        e.put({"/": html(TRAP, title="Home")} | dict.fromkeys(pages[2:], status(500)))
        await e.reconcile()
        assert await e.shown() == {"/", *pages[:2]}
        e.put(named(*pages))
        await e.configure(max_pages=11)
        e.asked_by()
        await e.reconcile()
        assert e.asked_by() == ["/", *pages[:13]]
        assert await e.live() == {"/", *pages}


async def test_a_hidden_page_that_is_gone_goes_some_day(start: Start) -> None:
    pages = [f"/k{n:02}" for n in range(12)]
    shuffle = random.Random(1253).shuffle
    async with start({"/": html(*pages, title="Start")} | named(*pages), shuffle=shuffle) as e:
        await e.sync()
        e.put({"/": html(TRAP, title="Home")})
        await e.configure(max_pages=4)
        await e.reconcile()
        assert await e.shown() == {"/", *pages[:4]}
        e.put({"/k11": status(404)})
        runs = 0
        while "/k11" in await e.live():
            runs += 1
            assert runs <= 40
            await e.reconcile()
        assert runs == 4
        assert await e.live() == {"/", *pages[:11]}


@pytest.mark.parametrize("asked", [0, 1], ids=["no robots.txt", "given up at its first page"])
async def test_the_pages_of_a_dead_host_take_no_place(
    start: Start, caplog: pytest.LogCaptureFixture, asked: int
) -> None:
    away = [f"{OTHER}/x{n}" for n in range(4)]  # before those of the first host in the view
    pages = ["/a", "/b", "/c"]
    async with start(linked(*pages, *away), {"include": BOTH}) as e:
        await cut(e)
        late = status(503, (("Retry-After", "301"),))
        e.put({f"{OTHER}/robots.txt": status(500)} if asked == 0 else {away[0]: late})
        e.put({"/0": status(401)})
        await e.configure(max_pages=4 + asked)
        caplog.clear()
        await e.reconcile()
        assert e.asked_by() == ["/", *away[:asked], "/0", *pages]
        assert unasked(caplog) == []
        assert await e.live() == {"/", *pages, *away}
