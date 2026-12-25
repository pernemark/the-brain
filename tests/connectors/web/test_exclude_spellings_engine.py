"""M12-55 criteria 1, 8 and 9: spellings of an excluded path, through the engine; and M12-59
criterion 1.

The real worker, PostgreSQL and object store against ``StaticServer``. The standard-library server
answers ``//shut/a`` with the page of ``/shut/a``, and counts it as such, as many servers do; the
test gives ``/shut%2Fa`` a page of its own. Synthetic pages only.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from brain.core import item_reads

from .crawl_support import Page, html, redirect
from .sync_support import Rig, body_of, home, registered_web, rig, rows, worker
from .test_scheduled_partial import reconfigure
from .test_scheduled_sync import read_as_the_engine, shown_paths

pytestmark = pytest.mark.anyio

RULE = [{"path_prefix": "/shut/"}]
SPELLINGS = {"//shut/a", "/shut%2Fb", "/x/..%2Fshut/c", "/SHUT/d"}
AT_THE_SERVER = {"/shut/a", "/shut%2Fb", "/x/..%2Fshut/c", "/SHUT/d"}


def spelled_site() -> dict[str, Page]:
    shut = {path: body_of(path) for path in AT_THE_SERVER}
    based = html("a", head='<base href="/.//shut/">', title="Based")
    # "/.//shut/a": a plain "//shut/a" names the host "shut".
    links = ("/open", "/.//shut/a", "/shut%2Fb", "/x/..%2Fshut/c", "/SHUT/d", "/based")
    start = html(*links, title="Home")
    return {"/": start, "/open": body_of("open"), "/based": based} | shut


def asked(r: Rig, since: int = 0) -> list[str]:
    return [request.path for request in r.server.log()[since:]]


async def test_an_excluded_spelling_is_neither_asked_for_nor_stored(tmp_path: Path) -> None:
    """Criterion 1."""
    with registered_web():
        async with rig(tmp_path, pages=spelled_site()) as r, worker(r.settings):
            await reconfigure(r, exclude=RULE)
            full = [f"{r.server.base}{path}" for path in ("//shut/a", "/shut%2Fb")]
            r.server.put("/open", html(*full, title="Open"))
            await r.sync_once()
            await r.reconcile_once()
            assert await shown_paths(r) == {"/", "/open", "/based"}
            stored = {path.removeprefix(r.server.base) for path in await r.assets()}
            assert stored == {"/", "/open", "/based"}
            assert not set(asked(r)) & AT_THE_SERVER
            assert "/open" in asked(r)


async def test_a_decomposed_name_is_shut_out_behind_one_slash_and_two(tmp_path: Path) -> None:
    """M12-59 criterion 1: ``/prive`` is the start of the name of this directory, whose accent is a
    letter of its own. The server gives both addresses the same page."""
    pages = {f"/prive%CC%81/{name}": body_of(f"shut {name}") for name in "ab"}
    pages |= {"/": html("/open", title="Home"), "/open": body_of("open")}
    with registered_web():
        async with rig(tmp_path, pages=pages) as r, worker(r.settings):
            await reconfigure(r, exclude=[{"path_prefix": "/prive"}])
            links = [f"{r.server.base}{path}" for path in ("/prive%CC%81/a", "//prive%CC%81/b")]
            r.server.put("/", html("/open", *links, title="Home"))
            await r.sync_once()
            await r.reconcile_once()
            stored = {path.removeprefix(r.server.base) for path in await r.assets()}
            assert stored == {"/", "/open"} == await shown_paths(r)
            assert "/open" in asked(r)
            assert not [path for path in asked(r) if "prive" in path]


async def test_pages_indexed_under_a_spelling_go_with_the_reconcile(tmp_path: Path) -> None:
    """Criterion 8."""
    with registered_web():
        async with rig(tmp_path, pages=spelled_site()) as r, worker(r.settings):
            await r.sync_once()
            everything = {"/", "/open", "/based"} | SPELLINGS
            assert await shown_paths(r) == everything
            await reconfigure(r, exclude=RULE)
            seen = len(r.server.log())
            await r.sync_once()
            assert await shown_paths(r) == everything  # a sync removes nothing
            first = f"{r.server.base}//shut/a"
            assert await read_as_the_engine(r, first, "127.0.0.1/a") == item_reads.UNKNOWN
            assert await shown_paths(r) == everything - {"//shut/a"}
            await r.reconcile_once()
            assert await shown_paths(r) == {"/", "/open", "/based"}
            found = await r.assets()
            assert all(found[f"{r.server.base}{path}"]["deleted"] for path in SPELLINGS)
            assert not set(asked(r, seen)) & AT_THE_SERVER


async def test_a_stored_seed_that_the_reading_covers_fails_and_deletes_nothing(
    tmp_path: Path,
) -> None:
    """Criterion 8 and decision 9: ``/docs/`` is a seed and ``/Docs/`` is excluded."""
    pages = {"/": home("docs/"), "/docs/": body_of("docs")}
    with registered_web():
        async with rig(tmp_path, pages=pages) as r, worker(r.settings):
            await reconfigure(r, seeds=[{"url": f"{r.server.base}/docs/"}])
            await r.sync_once()
            before = await r.assets()
            assert await shown_paths(r) == {"/docs/"}
            await reconfigure(r, exclude=[{"path_prefix": "/Docs/"}])
            seen = len(r.server.log())
            for run in (
                await r.sync_once(expect="failed"),
                await r.reconcile_once(expect="failed"),
            ):
                assert run[4]["error_class"] == "WebConfigError"
            assert await r.assets() == before
            assert asked(r, seen) == []


async def test_a_redirect_to_an_excluded_spelling_leaves_no_trace(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """Criterion 9 and decision 7: one request goes to the target, and nothing comes of it."""
    caplog.set_level(logging.DEBUG)
    address, words = "leak-canary-address", "LEAK-CANARY-WORDS"
    pages = {
        "/": home("open", "moved"),
        "/open": body_of("open"),
        "/moved": redirect(f"/.//shut/{address}"),
        f"/shut/{address}": html(title=words, body=words),
    }
    with registered_web():
        async with rig(tmp_path, pages=pages) as r, worker(r.settings):
            await reconfigure(r, exclude=RULE)
            run = await r.sync_once()
            assert asked(r).count(f"/shut/{address}") == 1
            assert await shown_paths(r) == {"/", "/open"}
            tables = await rows(
                r.url, "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
            )
            assert ("assets",) in tables
            held = [str(await rows(r.url, f'SELECT * FROM "{name}"')) for (name,) in tables]
            assert any("/open" in table for table in held)
    captured = capsys.readouterr()
    logged = "".join(f"{x.getMessage()} {x.exc_text} {x.__dict__}" for x in caplog.records)
    assert logged
    for text in (str(run), *held, logged, captured.out, captured.err):
        assert address not in text
        assert words not in text
