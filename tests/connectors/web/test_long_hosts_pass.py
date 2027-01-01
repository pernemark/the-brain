"""Long host names through a real pass and through "Test connection" (criteria 2, 4 and 5 of
``docs/work/M12-90.md``). The pass runs over the replay site, the dry run over a static server on
``127.0.0.1`` with real PostgreSQL. The codec is watched, nothing is timed. Synthetic pages only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from brain.core import db
from brain.operations import dry_run

from .crawl_support import Page, html, web
from .host_support import Asked, watched
from .known_support import sitemap
from .site_support import urlset
from .sync_support import Rig, registered_web, rig
from .test_scheduled_partial import reconfigure

pytestmark = pytest.mark.anyio

LINKS = 200
LONG = ["".join(chr(0x4E00 + (7 * n + at) % 20_000) for at in range(2700)) for n in range(LINKS)]
SHRINKS = "s" + "\u00ad" * 511 + "ite.test"  # 519 characters that preparation makes `site.test`


def none_reached(asked: Asked) -> None:
    """Every text that was asked for is a name of the site itself."""
    assert asked.encoded  # the good addresses did reach the codec
    assert all(text.isascii() and len(text) < 100 for text in asked.everything)


def crafted(*good: str, base: str) -> Page:
    """The good links, spread between the long ones, after a ``<base>`` that is no address."""
    links = [f"https://{host}/x" for host in LONG] + [f"//{SHRINKS}/x"]
    for n, link in enumerate(good):
        links.insert(3 + 50 * n, link)
    return html(*links, title="Home", head=f'<base href="{base}">')


async def test_a_pass_refuses_them_unseen_and_follows_the_good_links() -> None:
    good = ("/a", "https://site.test/b", "/c")
    listed = urlset("https://site.test/d", f"https://{LONG[0]}/d", f"https://{SHRINKS}/d")
    pages: dict[str, Page] = {
        "https://site.test/": crafted(*good, base=f"https://{LONG[1]}/"),
        "https://site.test/map.xml": Page(200, sitemap().headers, listed.encode()),
    }
    pages |= {f"https://site.test/{name}": html(title=name) for name in "abcd"}
    w = web(pages, {"sitemaps": [{"url": "https://site.test/map.xml"}]})
    one = w.crawl()
    read = []
    with watched() as asked:
        await one.start()
        while (outcome := await one.step()) is not None:
            read.append(outcome.url.text)
    none_reached(asked)
    assert sorted(read) == [f"https://site.test/{name}" for name in ("", "a", "b", "c", "d")]
    counts = one.report().counts
    assert counts["link_invalid"] == LINKS + 1
    assert counts["sitemap_url_invalid"] == 2
    assert not one.partial


# --- "Test connection" (criterion 5) ---


async def report_of(r: Rig) -> dict[str, Any]:
    """The report of the test, as the console's process gets it."""
    database = db.Database(r.settings)
    await database.open()
    try:
        report = await dry_run.dry_run(database.connection, r.settings, r.source.name)
    finally:
        await database.close()
    return report.as_dict()


async def test_test_connection_answers_as_before(tmp_path: Path) -> None:
    plain = html("/a", "/b", title="Home")
    pages = {"/": plain, "/a": html(title="A"), "/b": html(title="B")}
    with registered_web():
        async with rig(tmp_path, pages=pages) as r:
            whole = await report_of(r)
            assert whole["passed"] is True
            assert whole["changes"] == {"added": 3}

            r.server.put("/", crafted("/a", "/b", base=f"https://{LONG[1]}/"))
            with watched() as asked:
                found = await report_of(r)
            none_reached(asked)
            fetched = found.pop("fetched_bytes") - whole.pop("fetched_bytes")
            assert found == whole
            assert fetched > LINKS * 8000

            # The second one was `site.test` before: with 513 characters or more it is refused now.
            for host in (LONG[0], SHRINKS):
                await reconfigure(r, include=[{"host": "127.0.0.1"}, {"host": host}])
                with watched() as asked:
                    found = await report_of(r)
                none_reached(asked)
                assert found["passed"] is False
                failed = (found["failed_call"], found["failed_code"])
                assert failed == ("discover", "settings-refused")
                assert host not in str(found)
