"""A listing that failed or was cut is an error, never a short list (M12-32 decision 2), against a
loopback server that answers what a broken store or proxy could. No store needed.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from brain.core.content_store import ContentStoreUnavailable, object_key
from brain.core.s3_content_store import S3ContentStore
from tests.core.content_store_support import no_database, settings_for, write_secrets

pytestmark = pytest.mark.anyio

A, B = "a" * 64, "b" * 64


def listing(*hashes: str, truncated: str | None = "false", token: str | None = None) -> bytes:
    body = "".join(f"<Contents><Key>{object_key(h)}</Key><Size>1</Size></Contents>" for h in hashes)
    if truncated is not None:
        body += f"<IsTruncated>{truncated}</IsTruncated>"
    if token is not None:
        body += f"<NextContinuationToken>{token}</NextContinuationToken>"
    return f"<ListBucketResult>{body}</ListBucketResult>".encode()


class Server:
    """Answers each request with the next of ``answers`` (the last one again and again)."""

    def __init__(self) -> None:
        self.answers: list[tuple[bytes, int, int]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body, status, missing = (
                    outer.answers.pop(0) if len(outer.answers) > 1 else outer.answers[0]
                )
                self.send_response(status)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(body) + missing))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def log_message(self, *_: object) -> None:
                return None

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)

    def say(self, body: bytes, status: int = 200, missing: int = 0) -> None:
        self.answers.append((body, status, missing))


@pytest.fixture
def server() -> Iterator[Server]:
    made = Server()
    thread = threading.Thread(target=made.http.serve_forever, daemon=True)
    thread.start()
    yield made
    made.http.shutdown()
    made.http.server_close()
    thread.join()


def store(server: Server, tmp_path: Path) -> S3ContentStore:
    write_secrets(tmp_path, "synthetic-access", "synthetic-secret")
    endpoint = f"http://127.0.0.1:{server.http.server_address[1]}"
    return S3ContentStore(settings_for(tmp_path, endpoint, "brain-test-cut"), no_database)


async def test_the_stand_in_answers_a_listing(server: Server, tmp_path: Path) -> None:
    server.say(listing(A, truncated="true", token="one"))
    server.say(listing(B))
    page = await store(server, tmp_path).stored("", 10)
    assert [blob.content_hash for blob in page.blobs] == [A, B]


WHOLE = listing(A, B)


@pytest.mark.parametrize(
    "answers",
    [
        [(WHOLE[: len(WHOLE) // 2], 200, 0)],
        [(WHOLE[:-5], 200, 5)],
        [(b"", 200, 0)],
        [(b"<html><body>gateway</body></html>", 200, 0)],
        [(listing(A, truncated=None), 200, 0)],
        [(listing(A, truncated="true"), 200, 0)],
        [(listing(A, truncated="true", token="one"), 200, 0), (b"<Error/>", 500, 0)],
        [
            (listing(A, truncated="true", token="one"), 200, 0),
            (listing(truncated="true", token="one"), 200, 0),
        ],
        [(listing(B, A), 200, 0)],
        [(listing(A, A), 200, 0)],
        [(b"<Error><Code>NoSuchBucket</Code></Error>", 404, 0)],
    ],
    ids=[
        "half the XML",
        "fewer bytes than announced",
        "nothing",
        "another document",
        "not said whether whole",
        "cut without a token",
        "the second page fails",
        "the same token again",
        "not in order",
        "a key twice",
        "no bucket",
    ],
)
async def test_a_failed_or_cut_listing_raises(
    server: Server, tmp_path: Path, answers: list[tuple[bytes, int, int]]
) -> None:
    for body, status, missing in answers:
        server.say(body, status, missing)
    with pytest.raises(ContentStoreUnavailable) as caught:
        await store(server, tmp_path).stored("", 10)
    assert str(caught.value) == "content store unavailable"
    assert caught.value.__cause__ is None
