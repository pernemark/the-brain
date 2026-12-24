"""M12-68 through the engine: a source that makes new addresses for ever stops growing.

The real ``sync`` and ``reconcile`` handlers on real PostgreSQL; the replay site and the fake clock
of ``known_support``. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.core import connector_api
from brain.core.catalog import checkpoints
from brain.core.catalog import known as known_reads

from .crawl_support import Page, html, redirect, status, text
from .full_support import area, bound, cost, left_out, new_area
from .known_support import Engine, Start, path_of

pytestmark = pytest.mark.anyio


PLAIN = {f"/n{n}": html(title=f"N{n}") for n in range(5)}


async def held(e: Engine) -> set[str]:
    """The live pages with a revision."""
    return {path for path, page in (await e.assets()).items() if page["revision"] is not None}


async def test_a_site_with_new_addresses_for_ever(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 1: every sync and every reconcile finds twelve addresses that were never there."""
    bound(monkeypatch, 40 * cost("/r000/00"))
    async with start(area(new_area(0, 12)), {"max_pages": 10}) as e:
        found: set[str] = set()
        for number in range(12):
            for run, step in ((2 * number, e.sync), (2 * number + 1, e.reconcile)):
                e.put(area(new_area(run, 12)))
                await step()
            now = await held(e)
            assert found <= now
            found = now
        assert len(found) == 40
        # an address that was only ever listed ``skipped`` goes, as before (M12-53 decision 7)
        gone = {path_of(name) for name, kind in await e.change_log() if kind == "deleted"}
        assert not gone & found


async def test_what_is_held_goes_on_at_the_bound(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 2."""
    pages = {"/": html("/n0", "/n1", title="Home")} | PLAIN
    async with start(pages) as e:
        await e.sync()
        bound(monkeypatch, cost("/", "/n0", "/n1"))
        links = html("/n0", "/n1", "/n2", "/n3", title="Home")
        e.put({"/": links, "/n0": html(title="N0", body="newer")})
        before = await e.assets()
        await e.sync()
        after = await e.assets()
        assert set(after) == {"/", "/n0", "/n1"}
        assert after["/n0"]["revision"] != before["/n0"]["revision"]
        assert after["/n1"]["revision"] == before["/n1"]["revision"]
        e.put({"/n0": status(404)})
        await e.sync()
        assert await held(e) == {"/", "/n1"}  # its room is free in the next pass
        await e.sync()
        assert await held(e) == {"/", "/n1", "/n2"}
        e.put({"/n0": PLAIN["/n0"]})
        await e.sync()
        await e.reconcile()
        assert await e.live() == {"/", "/n1", "/n2"}
        e.put({"/n2": status(404)})
        await e.sync()
        await e.sync()
        assert await held(e) == {"/", "/n0", "/n1"}


async def test_the_remedy_is_an_exclude_rule(start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    """Criterion 3: the calendar fills the source, and ``/n0`` and ``/n1`` were left out."""
    days = new_area(0, 4)
    pages = area(days, "/") | PLAIN
    pages["/"] = html(*days, "/n0", "/n1", title="Home")
    bound(monkeypatch, cost("/", *days))
    async with start(pages) as e:
        await e.sync()
        await e.reconcile()
        assert await e.live() == {"/", *days}
        await e.configure(exclude=[{"path_prefix": "/r000/"}])
        await e.reconcile()
        assert await e.live() == {"/"}
        await e.sync()
        assert await e.live() == await e.shown() == {"/", "/n0", "/n1"}


async def test_a_complete_pass_deletes_what_lost_its_last_link(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 4: the new page is left out and its link is followed; no known page is asked."""
    pages = {"/": html("/n0", "/n1", title="Home")} | PLAIN
    async with start(pages) as e:
        await e.sync()
        bound(monkeypatch, cost("/", "/n0", "/n1"))
        e.put({"/": html("/new", title="Home"), "/new": html("/n0", title="New")})
        e.asked_by()
        await e.reconcile()
        assert await e.live() == {"/", "/n0"}
        assert "/n1" not in e.asked_by()


async def test_a_site_with_the_session_in_the_path(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 5: every pass finds the eight pages under a new address, and is cut."""
    bound(monkeypatch, cost(*(f"/s00/p{n}" for n in range(9))))

    def session(number: int) -> dict[str, Page]:
        names = [f"/s{number:02d}/p{n}" for n in range(8)]
        pages = {name: html("/deep", title=name[-2:]) for name in names}
        return pages | {"/": html(*names, title="Home")}

    async with start(session(0), {"max_depth": 1}) as e:
        for number in range(8):
            e.put(session(2 * number))
            await e.sync()
            e.put(session(2 * number + 1))
            await e.reconcile()
            assert await held(e) == {"/", *(f"/s00/p{n}" for n in range(8))}
            assert await e.shown() == await held(e)


@pytest.mark.parametrize("links", [("/copy", "/doc"), ("/doc", "/copy"), ("/copy", "/on")])
async def test_a_new_copy_never_takes_the_place_of_a_known_page(
    start: Start, links: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 5: read before the page, after it, and with the page out of the reach of the pass,
    so that the reconcile asks for it by itself."""
    same = html(title="Doc")
    pages = {"/": html("/doc", "/on", title="Home"), "/doc": same, "/on": html("/cut")}
    async with start(pages, {"max_depth": 1}) as e:
        await e.sync()
        now = await held(e)
        assert now == {"/", "/doc", "/on"}
        bound(monkeypatch, cost(*now))
        e.put({"/": html(*links, "/on", title="Home"), "/copy": same})
        for step in (e.sync, e.reconcile, e.sync, e.reconcile):
            await step()
            assert await held(e) == await e.shown() == now


async def test_the_links_of_fifty_equal_new_pages_are_followed_once(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 5."""
    names = [f"/s{n:02d}/" for n in range(50)]
    async with start({"/": html(title="Home")}) as e:
        await e.sync()
        bound(monkeypatch, cost("/"))
        pages = {name: html("deep", title="Same") for name in names}
        deep = {f"{name}deep": html(title=name) for name in names}
        e.put({"/": html(*names, title="Home")} | pages | deep)
        for step in (e.sync, e.reconcile):
            e.asked_by()
            await step()
            assert [path for path in e.asked_by() if path.endswith("deep")] == ["/s00/deep"]
            assert await held(e) == {"/"}


@pytest.mark.parametrize("linked", [False, True])
async def test_a_page_that_moves_is_live_after_the_same_sync(
    start: Start, linked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 6."""
    async with start({"/": html("/ol", title="Home"), "/ol": html(title="Doc")}) as e:
        await e.sync()
        bound(monkeypatch, cost("/", "/ol"))
        links = ("/n0", "/ol", "/n1", "/to") if linked else ("/n0", "/ol", "/n1")
        moved = {"/": html(*links, title="Home"), "/ol": redirect("/to"), "/to": html(title="Doc")}
        e.put(moved | PLAIN)
        await e.sync()
        assert await e.shown() == {"/", "/to"}
        await e.reconcile()
        assert await e.shown() == await e.live() == {"/", "/to"}


@pytest.mark.parametrize(
    ("target", "live"), [("/to-a-longer-address", set()), ("/shut", {"/n0"}), ("/robots", {"/n0"})]
)
async def test_a_page_that_moves_to_where_it_has_no_room(
    start: Start,
    target: str,
    live: set[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Criterion 6: a longer address is left out and counted. One that a rule or robots.txt shuts
    out keeps no room, and a new page that is read after it is taken in."""
    config = {"exclude": [{"path_prefix": "/shut"}]}
    pages = {"/": html("/ol", title="Home"), "/ol": html(title="Doc")}
    async with start(pages, config) as e:
        await e.sync()
        bound(monkeypatch, cost("/", "/ol"))
        e.put({"/robots.txt": text("User-agent: *\nDisallow: /robots")})
        e.put({"/": html("/ol", "/n0", title="Home"), "/ol": redirect(target)})
        e.put({target: html(title="Doc"), "/n0": html(title="N0")})
        caplog.clear()
        await e.sync()
        assert await held(e) == {"/"} | live
        assert left_out(caplog) == ([] if live else [2])


async def test_a_source_over_the_bound_does_not_grow(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 8 and the amendment, 8: in every round one page moves, another leads out of the
    scope, and there are new pages."""
    olds = [f"/o{n}" for n in range(6)]
    pages = {"/": html(*olds, title="Home")} | {path: html(title=path) for path in olds} | PLAIN
    async with start(pages) as e:
        await e.sync()
        bound(monkeypatch, cost("/", "/o0"))
        now = {"/", *olds}
        for number in range(3):
            gone, moved, target = olds[2 * number], olds[2 * number + 1], f"/t{number}"
            targets = [f"/t{n}" for n in range(number + 1)]
            links = [*olds, *PLAIN]
            e.put({"/": html(*links, *targets[:-1], title="Home"), target: html(title=target)})
            e.put({gone: redirect("https://third.test/x"), moved: redirect(target)})
            e.put({"https://third.test/x": html(title="X")})
            now = now - {gone, moved} | {target}
            await e.sync()
            assert await held(e) == now
            await e.reconcile()
            assert await held(e) == now


async def test_an_address_that_was_never_there_leaves_no_row(
    start: Start, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Criterion 7, and that the note of the source says ``partial`` with one warning a pass."""
    async with start({"/": html("/n0", title="Home")} | PLAIN) as e:
        await e.sync()
        bound(monkeypatch, cost("/", "/n0"))
        e.put({"/": html("/n0", "/n1", "/gone", title="Home"), "/gone": status(404)})
        caplog.clear()
        for step in (e.sync, e.reconcile):
            await step()
            assert left_out(caplog) == [1]
            found = await e.rows(
                "SELECT count(*), bool_and(c.partial) FROM assets a "
                "JOIN coverage_sources c USING (source_id) WHERE a.source_id = %s",
                e.source_id,
            )
            assert found == [(2, True)]


@pytest.mark.parametrize("read", ["live_after", "lookup"])
async def test_a_view_that_fails_writes_nothing(
    start: Start, read: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 8."""

    async def failing(*args: object) -> object:
        raise OSError

    async with start({"/": html("/n0", "/n1", title="Home")} | PLAIN) as e:
        await e.sync()
        bound(monkeypatch, cost("/", "/n0", "/n1"))
        e.put({"/": html("/n2", title="Home")})
        before, log = await e.assets(), await e.change_log()
        with monkeypatch.context() as patch:
            patch.setattr(known_reads, read, failing)
            for step in (e.sync, e.reconcile):
                with pytest.raises(connector_api.KnownItemsUnavailable):
                    await step()
        assert (await e.assets(), await e.change_log()) == (before, log)


async def test_a_sync_that_goes_on_after_a_failure(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The amendment, 9: the next sync has a new connector and begins at the checkpoint. Before it
    are a copy of ``/doc`` that was left out and the page that moved."""
    same = html(title="Doc")
    old = {"/": html("/ol", "/doc", title="Home"), "/ol": html(title="Old"), "/doc": same}
    async with start(old, {"batch_pages": 1}) as e:
        await e.sync()
        bound(monkeypatch, cost("/", "/ol", "/doc"))
        links = html("/copy", "/ol", "/n0", "/doc", title="Home")
        e.put({"/": links, "/copy": same, "/ol": redirect("/to"), "/to": html(title="To")} | PLAIN)

        whole, saved = checkpoints.save, 0

        async def save(*args: Any, **kwargs: Any) -> None:
            nonlocal saved
            saved += 1
            if saved == 5:  # the batch of ``/doc``
                raise RuntimeError("no more")
            await whole(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(checkpoints, "save", save)
            with pytest.raises(RuntimeError, match="no more"):
                await e.sync()
        assert await e.live() == {"/", "/doc"}
        e.asked_by()
        await e.sync()
        assert e.asked_by()[0] == "/"  # replayed
        assert await e.live() == await e.shown() == {"/", "/doc", "/to"}
