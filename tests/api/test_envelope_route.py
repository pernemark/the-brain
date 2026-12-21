"""The envelope through ``read_in_run`` on real PostgreSQL (M10-2 criterion 9).

The synthetic leak corpus (reused unchanged) and the test-only route below, never mounted in
``create_app``. The route reads the asset through ``views.get_asset`` and, with a test-only query,
the current revision's ``source_revision``, ``canonical_url`` and ``fetched_at``. That query stands
in for the permissions-lane read of the follow-up (``docs/work/M10-2.md``, "Out of scope").
Synthetic data only.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import Request, Response

from brain.api import envelope
from brain.api.refusals import not_found
from brain.api.run_headers import path_id
from brain.api.run_reads import RunSnapshot, read_in_run
from brain.permissions import views
from tests.api.corpus_reads import NEVER, CorpusReads, corpus_reads
from tests.api.read_support import NOT_FOUND_BODY
from tests.api.run_support import UNAVAILABLE_BODY, raw
from tests.permissions.leak.corpus import Corpus
from tests.permissions.leak.harness import AConn

pytestmark = pytest.mark.anyio

CITED = "/_test/cited/{}"
CANARY = "LEAK-CANARY-M10-2"


def mount(run: CorpusReads) -> None:
    async def cited(
        asset_id: str, request: Request, response: Response, poison: bool = False
    ) -> Response:
        wanted = path_id(asset_id)
        if wanted is None:
            raise not_found()

        async def read(snap: RunSnapshot) -> bytes | None:
            ctx = snap.context
            asset = await views.get_asset(
                snap.conn,
                ctx.subject,
                ctx.scope,
                wanted,
                freshness=snap.freshness,
                cache=snap.cache,
            )
            if asset is None or asset.current_revision_id is None:
                return None
            cursor = await snap.conn.execute(
                "SELECT source_revision, canonical_url, fetched_at "
                "FROM asset_revisions WHERE id = %s",
                (asset.current_revision_id,),
            )
            row = await cursor.fetchone()
            assert row is not None
            label, revision_link, fetched = row
            content = f"{CANARY}\ud800" if poison else f"body of {asset.path}"
            item = envelope.CitedItem(
                asset, asset.current_revision_id, label, fetched, revision_link, None, content,
                False, False,
            )  # fmt: skip
            return envelope.render(envelope.build(ctx, [item]))

        body = await read_in_run(request, response, read)
        if body is None:
            raise not_found()
        return envelope.respond(body)

    run.reads.app.add_api_route("/_test/cited/{asset_id}", cited, methods=["GET"])


async def fetch(run: CorpusReads, name: str, asset: object, **kwargs: Any) -> httpx.Response:
    return await run.reads.get(CITED.format(asset), run.token(name), **kwargs)


async def test_visible_asset_is_cited_with_the_catalog_revision(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    ids, main = corpus.ids, str(corpus.source)
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        mount(run)
        answer = await fetch(run, "alice", ids["a1"], sources=main)
        cursor = await corpus_conn.execute(
            "SELECT source_revision, fetched_at, canonical_url FROM asset_revisions WHERE id = %s",
            (corpus.revisions["a1"],),
        )
        row = await cursor.fetchone()
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["content-type"] == "application/json"
    parsed = json.loads(answer.content)
    assert parsed["warnings"] == []
    assert parsed["evidence"] == "untrusted"
    (result,) = parsed["results"]
    assert row is not None
    assert result["asset"] == str(ids["a1"])
    assert result["citation"]["revision"] == row[0]
    assert result["citation"]["captured_at"] == row[1].strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    assert result["citation"]["link"] == row[2]
    assert result["citation"]["revision_id"] == str(corpus.revisions["a1"])


async def test_hidden_asset_answers_like_a_missing_one(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    main = str(corpus.source)
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        mount(run)
        hidden = await fetch(run, "alice", corpus.ids["a2"], sources=main)  # no grant for alice
        missing = await fetch(run, "alice", NEVER, sources=main)
    assert hidden.status_code == 404
    assert hidden.content == NOT_FOUND_BODY
    assert raw(hidden) == raw(missing)


async def test_run_warnings_follow_the_run(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    ids, main = corpus.ids, str(corpus.source)
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        mount(run)
        user = await fetch(run, "alice", ids["a3"], sources=main)
        service = await fetch(run, "indexer", ids["a3"], sources=main)
        narrowed = await fetch(run, "alice", ids["a3"], sources=f"{main},{NEVER}")
    assert json.loads(user.content)["warnings"] == []
    assert json.loads(service.content)["warnings"] == ["permission_unverified"]
    assert narrowed.status_code == 200
    assert json.loads(narrowed.content)["warnings"] == ["scope_incomplete"]


async def test_a_body_that_cannot_be_built_is_the_fixed_503(
    corpus_url: str,
    corpus_conn: AConn,
    corpus: Corpus,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    main = str(corpus.source)
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        mount(run)
        answer = await fetch(run, "alice", corpus.ids["a1"], sources=main, params={"poison": "1"})
    assert answer.status_code == 503
    assert answer.content == UNAVAILABLE_BODY
    assert answer.headers["cache-control"] == "no-store"
    assert CANARY not in repr(raw(answer))
    assert all(CANARY not in record.getMessage() for record in caplog.records)
    assert all(CANARY not in repr(record.__dict__) for record in caplog.records)
