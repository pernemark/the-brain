"""The link of an older revision, and a revision that has none, through ``GET /read`` and the MCP
tool ``read`` (M10-18 criteria 1, 3 and 5; the real connectors are in
``tests/connectors/*/test_older_revisions.py``).

Real PostgreSQL and S3, the parts made by the real ``extract`` job. Synthetic data only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.s3_content_store import S3ContentStore
from tests.api.item_support import Item, ItemWorld, checked, item_world
from tests.api.parts_support import Sent, record
from tests.api.read_support import NOT_FOUND_BODY
from tests.api.run_support import REQUEST_ID, raw
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider
from tests.mcp.support import MODES, Mcp, mcp_over

pytestmark = pytest.mark.anyio

LINK = "https://example.test/a"
FAILS = "ftp://example.test/a"
NEVER = "v0"
PLACES: list[dict[str, str]] = [{}, {"range": "lines=1"}, {"start": "1", "limit": "2"}]


@pytest.fixture
async def w(db_url: str, s3_env: S3Env) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as made:
        yield made


async def two(w: ItemWorld, *, asset: str | None, older: str | None, current: str | None) -> Item:
    """``v1`` and then ``v2`` of one item, which alice may read, with these stored links."""
    item = await w.item("a", b"old\n", revision="v1")
    await w.item("a", b"new\n", revision="v2")
    await w.extract()
    await w.execute("UPDATE assets SET canonical_url = %s WHERE id = %s", asset, item.asset)
    for name, link in (("v1", older), ("v2", current)):
        await w.execute(
            "UPDATE asset_revisions SET canonical_url = %s "
            "WHERE asset_id = %s AND source_revision = %s",
            link,
            item.asset,
            name,
        )
    return item


class Watched:
    """What a request leaves: its answer, what it asked of PostgreSQL and the content store, and
    what the log says, without the time it took."""

    def __init__(self, w: ItemWorld, mcp: Mcp, item: Item, caplog: pytest.LogCaptureFixture):
        self.w, self.mcp, self.item, self.caplog = w, mcp, item, caplog
        self.sent: Sent = record(w)
        self.headers = [*mcp.bearer(), ("X-Request-ID", REQUEST_ID)]

    def _seen(self, answer: tuple[Any, ...], revision: str) -> tuple[Any, ...]:
        statements = [text for text, _ in self.sent.statements]
        logged = []
        for one in self.caplog.records:
            fields = dict(getattr(one, "fields", {}))
            fields.pop("duration_ms", None)
            logged.append((one.name, one.levelname, one.getMessage(), fields))
        gets = list(self.w.store.gets)
        assert all(f"'{revision}'" not in repr(line) for line in logged if revision)
        self.sent.statements.clear()
        self.caplog.clear()
        self.w.store.gets.clear()
        return answer, statements, gets, logged

    async def over_http(self, revision: str, **place: str) -> tuple[Any, ...]:
        self._seen((), revision)
        named = {"revision": revision} if revision else {}
        response = await self.mcp.direct(f"/read/{self.item.asset}", self.headers, **named, **place)
        return self._seen(raw(response), revision)

    async def over_mcp(self, revision: str, mode: str, **place: str) -> tuple[Any, ...]:
        self._seen((), revision)
        sent: dict[str, Any] = {"asset": str(self.item.asset), "revision": revision, **place}
        sent |= {key: int(place[key]) for key in ("start", "limit") if key in place}
        response = await self.mcp.raw_call("read", sent, self.headers, mode=mode)
        return self._seen(raw(response), revision)

    async def as_one_that_never_was(self, revision: str) -> None:
        for place in PLACES:
            assert await self.over_http(revision, **place) == await self.over_http(NEVER, **place)
            for mode in MODES:
                refused = await self.over_mcp(revision, mode, **place)
                assert refused == await self.over_mcp(NEVER, mode, **place), mode


@pytest.mark.parametrize("older", ["https://example.test/vault/a", None])
async def test_an_older_revision_without_a_link_is_one_that_never_was(
    w: ItemWorld, caplog: pytest.LogCaptureFixture, older: str | None
) -> None:
    """5: the item has no link and the current revision has its stored one. The older one is
    refused in the bytes, the headers, the statements and the log lines of a revision that never
    was. Mutations: ``_facts`` as before; the stored link when the item has none."""
    caplog.set_level(logging.DEBUG)
    item = await two(w, asset=None, older=older, current=LINK)
    async with mcp_over(w.reads.app, w.reads.fake, w.reads.authenticator) as mcp:
        seen = Watched(w, mcp, item, caplog)
        await seen.as_one_that_never_was("v1")
        (status, _, body), statements, gets, _ = await seen.over_http("v1")
        assert (status, json.loads(body)["status"]) == (200, "revision_unavailable")
        assert b"vault" not in body
        assert statements
        assert gets == []
        for revision in ("v2", ""):
            (_, _, body), _, _, _ = await seen.over_http(revision)
            (result,) = json.loads(body)["results"]
            assert (result["content"], result["citation"]["link"]) == ("new\n", LINK)


@pytest.mark.parametrize(
    ("asset", "current"),
    [(None, None), (None, FAILS), (FAILS, LINK)],
    ids=["no link", "a stored link that fails", "a link of the item that fails"],
)
async def test_an_item_without_a_link_is_the_404_for_every_revision(
    w: ItemWorld, caplog: pytest.LogCaptureFixture, asset: str | None, current: str | None
) -> None:
    """5: also for one that never was, and without a revision."""
    caplog.set_level(logging.DEBUG)
    item = await two(w, asset=asset, older=LINK, current=current)
    async with mcp_over(w.reads.app, w.reads.fake, w.reads.authenticator) as mcp:
        seen = Watched(w, mcp, item, caplog)
        await seen.as_one_that_never_was("v1")
        for revision in ("v1", "v2", NEVER, ""):
            (status, _, body), _, gets, _ = await seen.over_http(revision)
            assert (status, body, gets) == (404, NOT_FOUND_BODY, []), revision


async def test_an_older_revision_with_the_links_of_a_git_host(w: ItemWorld) -> None:
    """1 and 3: the repository and the path of now, at the commit of the older text."""
    then, now = "a1" * 20, "b2" * 20
    was = f"https://git.example.test/was-owner/was-name/blob/{then}/a.md"
    here = "https://git.example.test/now-owner/now-name/blob/{}/a.md"
    item = await two(w, asset=here.format(now), older=was, current=here.format(now))
    response = await w.get(item.asset, revision="v1")
    assert b"was-" not in response.content
    (result,) = checked(response)["results"]
    assert (result["content"], result["citation"]["link"]) == ("old\n", here.format(then))
    (result,) = (await w.body(item))["results"]
    assert result["citation"]["link"] == here.format(now)
