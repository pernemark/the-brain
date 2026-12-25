"""A source at its bound (``docs/work/M12-68.md``): a known page that redirects (decision 6), and a
new connector that goes on with a pass (amendment, 9). Synthetic pages under ``.test`` only.

Every address of a test has the same length, so that one page has the room of another, but for
``LONG``, which costs more.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from brain.core import connector_api

from .crawl_support import SITE, Page, Web, html, redirect, status, text
from .full_support import (
    BOTH_RUNS,
    Run,
    Seen,
    by_changes,
    by_discover,
    cost,
    full,
    left_out,
    write,
)
from .known_support import OTHER, path_of

pytestmark = pytest.mark.anyio

PLAIN = {f"/n{n}": html(title=f"N{n}") for n in range(6)}
LONG = "/to" + "x" * 40
MORE = cost(LONG) - cost("/to")  # what LONG costs over the page that moves


def moving(target: str = "/to", *links: str) -> dict[str, Page]:
    """``/`` links ``/ol`` first, which moved to ``target``, and then ``links``."""
    pages = {"/": html("/ol", *links, title="Home"), "/ol": redirect(target)}
    return PLAIN | pages | {target: html(title="To")}


# --- the target of a page that moved (criterion 6) ---


@BOTH_RUNS
@pytest.mark.parametrize("links", [("/n0", "/n1"), ("/n0", "/to", "/n1"), ("/to", "/n0", "/n1")])
async def test_a_page_that_moves_has_room_at_its_target(
    run: Run,
    links: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Also when a page links the target and it is queued before the old address is read."""
    w = full(monkeypatch, moving("/to", *links), ["/", "/ol"])
    seen = await run(w)
    assert seen.items == {"/", "/to"}
    assert seen.deleted == ({"/ol"} if run is by_changes else set())
    assert left_out(caplog) == [2]


@BOTH_RUNS
@pytest.mark.parametrize(("room", "fits"), [(0, False), (MORE - 1, False), (MORE, True)])
async def test_a_target_that_costs_more_than_the_page_that_moved(
    run: Run,
    room: int,
    fits: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """What is left counts beside the room of the page. ``/n0`` is read before it and takes none."""
    w = full(monkeypatch, moving(LONG, "/n0"), ["/", "/ol"], room=room)
    seen = await run(w)
    assert seen.items == ({"/", LONG} if fits else {"/"})
    assert left_out(caplog) == [1 if fits else 2]


NO_ROOM: dict[str, tuple[str, dict[str, Any], dict[str, Page]]] = {
    "excluded": ("/shut", {"exclude": [{"path_prefix": "/shut"}]}, {}),
    "out of scope": (f"{OTHER}/to", {}, {}),
    "disallowed": ("/shut", {}, {"/robots.txt": text("User-agent: *\nDisallow: /shut")}),
    "over max_pages": ("/to", {"max_pages": 4}, {}),
    "held already": ("/kept", {}, {}),
    "read already": ("/gone", {}, {"/gone": status(404)}),
    "read already and held": ("/", {}, {}),
}


@BOTH_RUNS
@pytest.mark.parametrize("case", NO_ROOM)
async def test_a_target_that_keeps_no_room(
    run: Run, case: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One new page that is read after the redirect is taken in, and the next is not."""
    target, config, more = NO_ROOM[case]
    pages = moving(target) | {f"{OTHER}/robots.txt": text("")} | more
    first = ["/gone"] if case == "read already" else []
    pages["/"] = html(*first, "/ol", "/n0", "/n1", title="Home")
    pages["/kept"] = html(title="Kept")
    w = full(monkeypatch, pages, ["/", "/ol", "/kept"], **config)
    seen = await run(w)
    assert seen.items & {"/n0", "/n1"} == {"/n0"}
    assert "/to" not in seen.items
    assert left_out(caplog) == [1]


@BOTH_RUNS
@pytest.mark.parametrize("answer", [status(404), html(title="Copy")])
async def test_the_room_is_free_again_when_the_target_is_no_new_page(
    run: Run, answer: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/n5`` is found after the target and read after it; ``/n0`` is read before it."""
    pages = moving("/to", "/n0", "/on", "/copy") | {"/on": html("/n5")}
    pages |= {"/copy": html(title="Copy")}
    w = full(monkeypatch, pages, ["/", "/ol", "/on", "/copy"])
    w.transport.pages[f"{SITE}/to"] = answer
    seen = await run(w)
    assert seen.items == {"/", "/on", "/copy", "/n5"}


@BOTH_RUNS
async def test_two_pages_that_move_to_one_target(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both charges are kept for it, and what it does not take is free after it was read."""
    pages = moving("/to", "/o2", "/n0", "/on") | {"/o2": redirect("/to"), "/on": html("/n4", "/n5")}
    w = full(monkeypatch, pages, ["/", "/ol", "/o2", "/on"])
    assert (await run(w)).items == {"/", "/on", "/to", "/n4"}


@BOTH_RUNS
async def test_a_new_page_that_redirects_makes_no_room(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    for state in ("absent", "deleted", "without a revision"):
        w = full(monkeypatch, moving("/to", "/n0"), ["/"])
        if state == "deleted":
            w.view.delete(f"{SITE}/ol")
        elif state != "absent":
            w.view.add(f"{SITE}/ol", revision=None)
        assert (await run(w)).items == {"/"}


@BOTH_RUNS
@pytest.mark.parametrize(
    "answer", [status(404), status(403), html(head='<meta name="robots" content="noindex">')]
)
async def test_a_page_that_goes_otherwise_makes_room_in_the_next_pass(
    run: Run, answer: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 2."""
    w = full(monkeypatch, moving("/to", "/n0") | {"/ol": answer}, ["/", "/ol"])
    assert (await run(w)).items == {"/"}
    w.view.delete(f"{SITE}/ol")
    assert (await run(w)).items == {"/", "/n0"}


async def test_a_target_that_was_left_out_before_has_room_in_the_next_pass(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """It stays out for this pass, and no page that is read afterwards gets the charge."""
    pages = moving() | {"/": html("/to", "/ol", "/n0", "/n1", title="Home")}
    w = full(monkeypatch, pages, ["/", "/ol"])
    seen = await by_changes(w)
    assert (seen.items, seen.deleted) == ({"/"}, {"/ol"})
    assert left_out(caplog) == [3]
    write(w, seen)
    assert (await by_changes(w)).items == {"/", "/to"}


async def test_a_page_that_is_asked_by_itself_makes_no_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its target is taken up by a later pass (M12-53 decision 1), as any new page."""
    pages = {"/": html("/on"), "/on": html("/cut"), "/ol": redirect("/to")}
    w = full(monkeypatch, pages | {"/to": html(title="To")}, ["/", "/on", "/ol"], max_depth=1)
    seen = await by_discover(w)
    assert (seen.items, seen.skipped) == ({"/", "/on"}, {"/cut"})


# --- a source over the bound (amendment, 6 and 8) ---


@BOTH_RUNS
async def test_over_the_bound_a_moved_page_keeps_its_place(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    known = ["/", "/ol", "/n0", "/n1"]
    links = ("/n0", "/n1", "/n2", "/n3")
    w = full(monkeypatch, moving("/to", *links), known, room=-cost("/n0", "/n1"))
    assert (await run(w)).items == {"/", "/to", "/n0", "/n1"}
    w = full(monkeypatch, moving(LONG, *links), known, room=-cost("/n0", "/n1"))
    assert (await run(w)).items == {"/", "/n0", "/n1"}


async def test_over_the_bound_an_excluded_target_admits_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The room that is free only makes the excess smaller, until the source is under the bound."""
    names = [f"/o{n}" for n in range(3)]
    pages = {"/": html(*names, "/n0", "/n1", title="Home")} | PLAIN
    pages |= {name: redirect(f"{OTHER}/x") for name in names} | {f"{OTHER}/x": html(title="X")}
    w = full(monkeypatch, pages, ["/", *names], room=-2 * cost("/n0"))
    assert (await by_changes(w)).items == {"/", "/n0"}  # three went, two were over
    w = full(monkeypatch, pages, ["/", *names], room=-3 * cost("/n0"))
    assert (await by_changes(w)).items == {"/"}


# --- a new connector goes on with the pass (amendment, 9) ---


async def in_two(w: Web, steps: int) -> tuple[Seen, Seen]:
    """A pass whose connector is replaced after ``steps`` pages, as after a sync that failed. What
    the first one reported is in the catalog by then."""
    first = Seen(set(), set(), set(), False)
    connector, checkpoint = w.connector(), None
    for _ in range(steps):
        batch = await connector.changes(w.source, checkpoint)
        checkpoint = batch.next_checkpoint
        for change in batch.changes:
            kinds = first.deleted if change.kind == "deleted" else first.items
            kinds.add(path_of(change.external_id))
        first.partial |= batch.partial
    assert checkpoint is not None
    write(w, first)
    return first, await by_changes(w, start=checkpoint.value)


async def test_a_copy_that_was_left_out_before_the_checkpoint(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The known page with its content, after the checkpoint, stays."""
    same = html(title="Doc")
    pages = {"/": html("/copy", "/doc", "/n0"), "/copy": same, "/doc": same} | PLAIN
    w = full(monkeypatch, pages, ["/", "/doc"], batch_pages=1)
    first, then = await in_two(w, 2)
    assert (first.items, first.deleted, first.partial) == ({"/"}, set(), True)
    assert (then.items, then.deleted) == ({"/doc"}, set())
    assert (then.partial, left_out(caplog)) == (True, [2])


async def test_a_page_that_was_reported_and_is_not_held(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Its ingest did not succeed: it takes no room and is not the first of its content. It fits,
    so nothing says that the source is full."""
    same = html(title="Doc")
    pages = {"/": html("/copy", "/doc"), "/copy": same, "/doc": same}
    w = full(monkeypatch, pages, ["/", "/doc"], room=cost("/copy"), batch_pages=1)
    first, _ = await in_two(w, 2)
    assert first.items == {"/", "/copy"}
    w.view.items.pop(f"{SITE}/copy")
    then = await by_changes(w, start="web1:1:2")
    assert (then.items, then.deleted, then.partial) == ({"/doc"}, set(), False)
    caplog.clear()
    w.view.delete(f"{SITE}/copy")
    then = await by_changes(w, start="web1:1:2")
    assert (then.items, then.deleted, left_out(caplog)) == ({"/doc"}, set(), [])


@pytest.mark.parametrize("steps", [2, 3])
async def test_a_redirect_before_the_checkpoint(
    steps: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The room of ``/ol`` is still kept for its target, which is read after the checkpoint."""
    w = full(monkeypatch, moving("/to", "/n0", "/n1"), ["/", "/ol"], batch_pages=1)
    first, then = await in_two(w, steps)
    assert (first.items, first.deleted) == ({"/"}, {"/ol"})
    assert then.items == {"/to"}
    assert left_out(caplog) == [2]


async def test_a_page_held_again_by_the_replay_makes_no_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``/ol`` was a page when it was reported and redirects when it is replayed: nothing reports
    that it is gone, so its room is not free, and its target is as any new page."""
    for room, items in ((0, set()), (cost("/n0"), {"/n0"})):
        w = full(monkeypatch, moving("/to", "/n0"), ["/", "/ol"], room=room)
        then = await by_changes(w, start="web1:1:2")
        assert (then.items, then.deleted) == (items, set())


@pytest.mark.parametrize(("room", "items"), [(0, set()), (cost("/to"), {"/to"})])
async def test_an_address_gone_for_long_that_still_redirects(
    room: int, items: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replay cannot tell it from a page that went in the steps before the checkpoint: what it
    keeps for the target comes out of what is left, so the source does not grow by it."""
    w = full(monkeypatch, moving(), ["/"], room=room)
    w.view.delete(f"{SITE}/ol")
    then = await by_changes(w, start="web1:1:2")
    assert (then.items, then.deleted) == (items, set())


async def test_a_replay_of_an_ordinary_source_looks_nothing_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = {"/": html("/n0", "/n1"), **PLAIN}
    w = full(monkeypatch, pages, ["/"], batch_pages=1)
    monkeypatch.undo()
    first, then = await in_two(w, 2)
    assert (first.items, then.items) == ({"/", "/n0"}, {"/n1"})
    assert w.view.lookups == []


async def test_each_call_reads_the_view_that_it_was_given(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine closes a view when its call ends (``known_binding``)."""
    names = [f"/p{n}" for n in range(3)]
    pages = {"/": html("/p0"), "/p0": html("/p1"), "/p1": html("/p2"), "/p2": html(title="P2")}
    w = full(monkeypatch, pages, ["/", *names], batch_pages=1)
    connector, checkpoint = w.connector(), None
    for _ in range(4):
        open_view = connector_api.KnownItems(w.source.id, w.view)
        batch = await connector.changes(dataclasses.replace(w.source, known=open_view), checkpoint)
        open_view._reader = None
        checkpoint = batch.next_checkpoint
        assert len(batch.changes) == 1
    assert len(w.view.lookups) == 4
