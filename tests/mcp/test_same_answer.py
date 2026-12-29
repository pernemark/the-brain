"""A tool gives the route's answer: its body, byte for byte, or its fixed detail (M10-7 criterion
2). ``create_app`` on real PostgreSQL and the real S3 stand-in. Synthetic data only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.api import read_route
from brain.core.s3_content_store import S3ContentStore
from tests.api.item_support import FAKE, OTHERS, fake, item_world
from tests.api.parts_support import WHOLE_UP_TO, Given, forget, large, other_format, pages, text_of
from tests.api.run_support import new_service
from tests.api.search_support import search_world
from tests.api.test_related_route import world as related_world
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider
from tests.mcp.support import Headers, Mcp, Told, mcp_over
from tests.relationships.support import AConn

pytestmark = pytest.mark.anyio

NEVER = "00000000-0000-4000-8000-00000000dead"


async def same(
    mcp: Mcp,
    name: str,
    arguments: dict[str, Any],
    headers: Headers | None = None,
    *,
    mode: str,
    status: int = 200,
) -> Told:
    """The tool and the route asked the same, with the same headers. The route's query is made here,
    not by ``brain.mcp``."""
    own = mcp.bearer() if headers is None else headers
    params = {
        key: ",".join(value) if isinstance(value, list) else str(value)
        for key, value in arguments.items()
        if key != "asset"
    }
    path = f"/{name}" + (f"/{arguments['asset']}" if "asset" in arguments else "")
    direct = await mcp.direct(path, own, **params)
    assert direct.status_code == status, direct.text
    answer = await mcp.call(name, arguments, own, mode=mode)
    expected = direct.text if status == 200 else direct.json()["detail"]
    assert answer == Told(expected, status != 200)
    return answer


async def test_a_document_in_parts(db_url: str, s3_env: S3Env, mode: str) -> None:
    """M10-15 criterion 8: the pieces, a page, a place that is not there, a set that is not whole,
    and ``too_large`` once there is no set."""
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as w:
        document = pages(WHOLE_UP_TO + 1, failures=2)
        item = await large(w, document, revision="v1")
        async with mcp_over(w.reads.app, w.reads.fake, w.reads.authenticator) as mcp:

            async def read(expected: str, **more: Any) -> dict[str, Any]:
                answer = await same(mcp, "read", {"asset": str(item.asset), **more}, mode=mode)
                body: dict[str, Any] = json.loads(answer.text)
                assert body["status"] == expected
                return body

            body = await read("ok", limit=100_000)
            held = body["results"][0]["content"]
            while body["next"] is not None:
                body = await read("ok", limit=100_000, revision="v1", start=body["next"])
                held += body["results"][0]["content"]
            assert held == text_of(document)
            await read("ok", range="page=7")
            await read("ok", revision="v1", range="page=2-300", start=100_000)
            await read("no_such_range", range="page=99999")
            await other_format(w, item)
            await read("too_large", range="page=7")
            await forget(w, item)
            await read("too_large")
            await w.extract(None, Given({}))
            await read("ok", range="page=7")
            await w.execute("DELETE FROM extraction_parts WHERE kind = 'text' AND position = 0")
            await read("not_ready")


def scope(*values: object) -> tuple[str, str]:
    return ("X-Brain-Sources", ",".join(str(value) for value in values))


PAGES = fake("layout paged", "at page=1", "text one", "at page=2", "lost unreadable")


async def test_every_status_of_read(
    db_url: str, s3_env: S3Env, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as w:
        text = await w.item("text", ("é\u2028\"'<&>\x07\U0001f600 " * 9).encode(), revision="v1")
        paged = await w.item("paged", PAGES, FAKE)
        broken = await w.item("broken", b"not the format", FAKE)
        partial = await w.item("partial", source=await w.new_source(complete=False))
        hidden = await w.item("hidden", groups=(OTHERS,))
        reads = w.reads
        async with mcp_over(reads.app, reads.fake, reads.authenticator) as mcp:
            own = mcp.bearer()

            async def read(expected: str, item: Any, headers: Any = None, **rest: Any) -> None:
                asked = {"asset": str(item.asset), **rest}
                answer = await same(mcp, "read", asked, headers, mode=mode)
                assert f'"status":"{expected}"' in answer.text

            await read("not_ready", paged)
            await w.extract()
            await read("ok", text)
            await read("ok", text, revision="v1", start=3, limit=7)
            await read("ok", text, revision="v1", range="lines=1")
            await read("ok", paged, range="page=1-2")
            await read("ok", text, form="extracted")
            await read("ok", text, revision="v1", range="lines=1", form="extracted")
            await read("revision_unavailable", text, revision="never", form="extracted")
            await read("unreadable", broken, form="extracted")
            await read("ok", partial)
            await read("ok", text, [*own, scope(w.source)])
            await read("ok", text, [*own, scope(w.source, uuid4())])
            await read("revision_unavailable", text, revision="never")
            await read("unreadable", broken)
            await read("no_such_range", text, range="lines=99")
            with monkeypatch.context() as patch:
                patch.setattr(read_route, "MAX_SOURCE_BYTES", 1)
                await read("too_large", text)
            for headers in (None, [*own, scope()], [*own, scope(uuid4())]):
                asked = {"asset": str(hidden.asset)}
                answer = await same(mcp, "read", asked, headers, mode=mode, status=404)
                assert answer.text == "not_found"
            refused: list[dict[str, Any]] = [
                {"limit": 0},
                {"start": 1},
                {"range": "lines=2-1"},
                {"revision": ""},
                {"form": ""},
                {"form": "source"},
            ]
            for wrong in refused:
                asked = {"asset": str(text.asset), **wrong}
                answer = await same(mcp, "read", asked, mode=mode, status=400)
                assert answer.text == "invalid_request"
            async with w.extraction.connect() as conn:
                await new_service(conn, "indexer", [w.source], ("github:team/readers",))
            service = mcp.bearer("indexer", "service")
            await read("ok", text, service)
            w.store.failure = RuntimeError("synthetic")
            asked = {"asset": str(text.asset)}
            answer = await same(mcp, "read", asked, mode=mode, status=503)
            assert answer.text == "unavailable"


async def test_the_answers_of_search(mode: str) -> None:
    async with search_world() as w:
        source, other = await w.source(), await w.source()
        for number in range(3):
            await w.page(source, f"p{number}", title='Ünï "quoted" \u2028\U0001f600')
        await w.page(other, "elsewhere")
        reads = w.reads
        async with mcp_over(reads.app, reads.fake, reads.authenticator) as mcp:
            own = mcp.bearer()
            needle: dict[str, Any] = {"query": "needle"}
            for headers in (
                own,
                [*own, scope(source)],
                [*own, scope(source, uuid4())],
                [*own, scope()],
                mcp.bearer("eve"),
            ):
                answer = await same(mcp, "search", needle, headers, mode=mode)
                assert '"results":[' in answer.text
            await same(mcp, "search", {**needle, "limit": 2}, mode=mode)
            for wrong in ({"query": " "}, {"query": "q" * 513}, {**needle, "limit": 51}):
                answer = await same(mcp, "search", wrong, mode=mode, status=400)
                assert answer.text == "invalid_request"
            for bad in (("X-Brain-Sources", "x"), scope(source, "")):
                answer = await same(mcp, "search", needle, [*own, bad], mode=mode, status=400)
                assert answer.text == "invalid_sources"


async def test_the_answers_of_related(db_url: str, aconn: AConn, tmp_path: Path, mode: str) -> None:
    async with related_world(db_url, aconn, tmp_path) as w:
        for name in ("root", "one", "two"):
            await w.doc(name)
        hidden = await w.doc("hidden", groups=())
        await w.record("root", w.claim("root", "one"), w.claim("root", "two", predicate="uses"))
        reads = w.reads
        async with mcp_over(reads.app, reads.fake, reads.authenticator) as mcp:
            own, root = mcp.bearer("a"), {"asset": w.docs["root"].id}
            asked: list[dict[str, Any]] = [
                {},
                {"depth": 2},
                {"types": ["uses", "defines"], "limit": 1},
            ]
            for more in asked:
                answer = await same(mcp, "related", {**root, **more}, own, mode=mode)
                assert '"edges":[{' in answer.text
            refused: list[dict[str, Any]] = [
                {"types": []},
                {"types": ["nope"]},
                {"depth": 4},
                {"limit": 201},
            ]
            for wrong in refused:
                await same(mcp, "related", {**root, **wrong}, own, mode=mode, status=400)
            for asset in (NEVER, hidden.id):
                await same(mcp, "related", {"asset": asset}, own, mode=mode, status=404)
