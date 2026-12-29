"""Both kinds of client over a loopback socket (M10-7 criterion 1), on real PostgreSQL, S3,
OpenSearch, Zoekt and Tika, with the clients that the process opens from its settings. The client is
the SDK's own; the data is synthetic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import httpx2
import pytest
from mcp.client.streamable_http import streamable_http_client

from brain.config import Settings
from brain.extraction.anchors import LineAnchor
from brain.mcp.server import create_mcp_app
from brain.relationships import store
from brain.relationships.claims import Claim, RevisionRef
from brain.testing.fake_identity import FakeMappingProvider
from mcp import Client
from tests.api.read_support import Reads, pool_settings, reads_app
from tests.api.test_read_end_to_end import Library
from tests.core.conftest import S3Env
from tests.mcp.support import LEGACY, MODERN, listening
from tests.search.combined_support import Both
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio

PAGE = b"Prune the quince.\nKeep the medlar cool.\n"


@pytest.fixture
def library(both: Both, s3_env: S3Env, tmp_path: Path) -> Library:
    secrets = tmp_path / "app-secrets"
    secrets.mkdir()
    return Library(both, s3_env, secrets)


def opened(library: Library) -> tuple[Settings, Reads]:
    """The read API over the library's engines. Nothing is open: the server's lifespan opens it."""
    settings = pool_settings(
        library.world.connect.url,
        library.secrets,
        search_url=library.world.url,
        search_index=library.world.alias,
        zoekt_url=library.both.code.zoekt_url,
        content_store_endpoint=library.s3.endpoint,
        content_store_bucket=library.s3.settings.content_store_bucket,
        content_store_region="us-east-1",
    )
    return settings, reads_app(settings, mapping=FakeMappingProvider(direct={"alice": [ALICE]}))


async def linked(library: Library, source: UUID, subject: str, target: str) -> tuple[str, str]:
    """A link from one item to the other; their ids."""
    rows = await library.world.rows(
        "SELECT external_id, id, current_revision_id FROM assets WHERE source_id = %s", source
    )
    ids = {name: (asset, revision) for name, asset, revision in rows}
    asset, revision = ids[subject]
    key = f"url:https://example.test/{target}"
    claim = Claim(asset, "links_to", key, ids[target][0], LineAnchor(3, 3), "link", None)
    async with library.world.connect() as conn:
        ref = RevisionRef(asset, revision)
        await store.record(conn, ref, frozenset({"link"}), [claim])
    return str(asset), str(ids[target][0])


@pytest.mark.parametrize(
    ("client_mode", "version"),
    [("auto", MODERN), ("legacy", LEGACY)],
    ids=["modern", "legacy"],
)
async def test_a_client_searches_reads_and_follows(
    library: Library, client_mode: Any, version: str
) -> None:
    source = await library.world.source()
    await library.add(source, "page", "text/markdown", PAGE)
    await library.add(source, "other", "text/markdown", b"# Ladder\n\nA tool.\n")
    await library.index(source)
    page, other = await linked(library, source, "page", "other")

    settings, reads = opened(library)
    app = create_mcp_app(settings, reads.app)
    token = {"Authorization": f"Bearer {reads.token('user', 'alice')}"}
    async with (
        app.lifespan_context(app),
        listening(app) as url,
        listening(reads.app) as api,
        httpx2.AsyncClient(headers=token) as wire,
        Client(streamable_http_client(f"{url}/mcp", http_client=wire), mode=client_mode) as mcp,
        httpx.AsyncClient(headers=token, base_url=api) as http,
    ):
        assert mcp.protocol_version == version
        listed = (await mcp.list_tools()).tools
        assert [tool.name for tool in listed] == ["search", "read", "related"]

        async def call(name: str, path: str, route: dict[str, str], **arguments: Any) -> Any:
            """The tool's answer, the same bytes as the route's."""
            result = await mcp.call_tool(name, arguments)
            (content,) = result.content
            assert content.type == "text"
            assert not result.is_error, content.text
            assert result.structured_content is None
            direct = await http.get(path, params=route)
            assert (direct.status_code, direct.content) == (200, content.text.encode())
            return json.loads(content.text)

        query = "medlar"
        (hit,) = (await call("search", "/search", {"query": query}, query=query))["results"]
        assert hit["asset"] == page
        assert query in hit["content"]
        cited = hit["citation"]
        assert cited["link"]
        place = {"revision": cited["revision"], "range": cited["anchor"]}
        read = await call("read", f"/read/{page}", place, asset=page, **place)
        assert read["status"] == "ok"
        (given,) = read["results"]
        assert hit["content"].strip() in given["content"]
        assert given["citation"] == cited
        form = {**place, "form": "extracted"}
        extracted = await call("read", f"/read/{page}", form, asset=page, **form)
        assert extracted["status"] == "ok"
        assert hit["content"] in extracted["results"][0]["content"]
        refused = await mcp.call_tool("read", {"asset": page, "format": "extracted"})
        assert refused.is_error
        related = await call("related", f"/related/{page}", {}, asset=page)
        (edge,) = related["edges"]
        assert (edge["subject"], edge["predicate"], edge["object"]) == (page, "links_to", other)
