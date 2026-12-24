"""A delete is one request to the store (M12-29 criterion 4).

The store is a local stand-in that does not answer, or answers 503. The requests are counted there,
not read from the client's configuration.
"""

from __future__ import annotations

import secrets
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from brain.core.content_purge import blob_cutoff, purge_blobs
from brain.core.content_store import ContentStoreUnavailable, hash_bytes
from brain.core.s3_content_store import S3ContentStore
from tests.core.content_store_support import ledger_rows, provider, settings_for, write_secrets

pytestmark = pytest.mark.anyio


class StandIn:
    def __init__(self, *, answers: bool) -> None:
        self.requests: list[str] = []
        self.done = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_DELETE(self) -> None:
                outer.requests.append(f"DELETE {self.path}")
                if not answers:
                    outer.done.wait(60)
                    return
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.done.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


@pytest.fixture(params=["silent", "503"])
def stand_in(request: pytest.FixtureRequest) -> Iterator[StandIn]:
    made = StandIn(answers=request.param == "503")
    yield made
    made.close()


@pytest.mark.parametrize("through", ["purge", "delete"])
async def test_a_failed_delete_sent_one_request_and_kept_the_row(
    stand_in: StandIn, engine_url: str, tmp_path: Path, through: str
) -> None:
    connect = provider(engine_url)
    settings = settings_for(
        write_secrets(tmp_path, "synthetic-access", "synthetic-secret"),
        stand_in.endpoint,
        "brain-test-stand-in",
    )
    store = S3ContentStore(settings, connect)
    content_hash = hash_bytes(secrets.token_bytes(16))
    async with connect() as conn:
        await conn.execute(
            "INSERT INTO content_objects (content_hash, size, media_type, stored_at) "
            "VALUES (%s, 16, 'text/plain', now() - interval '2 days')",
            (content_hash,),
        )
        row = await (await conn.execute("SELECT now()")).fetchone()
        assert row is not None
        before = await ledger_rows(engine_url, content_hash)
        call = (
            purge_blobs(conn, store, blob_cutoff(row[0]))
            if through == "purge"
            else store.delete(content_hash)
        )
        with pytest.raises(ContentStoreUnavailable):
            await call
    assert len(stand_in.requests) == 1
    assert content_hash in stand_in.requests[0]
    assert len(before) == 1
    assert await ledger_rows(engine_url, content_hash) == before
