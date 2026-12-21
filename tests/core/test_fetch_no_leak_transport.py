"""No data in logs or errors through the REAL transport (M04-1 criterion 13, security review B1).

``httpcore`` traces every request and response header to its own loggers at ``DEBUG``. Each test
here builds the real transport against a server on 127.0.0.1, then sets every one of those
loggers back to ``DEBUG``, enabled and propagating, with a handler of its own (what a later
logging configuration could do), with the root logger at ``DEBUG`` and capturing too. The canary
is in the host name, path, query, a connector header, the credential, ``Set-Cookie``, another
response header and ``Location``; it appears in no record and no error. Names are synthetic.
"""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import httpcore
import pytest
import trustme

from brain.config import Settings
from brain.core import fetch_transport
from brain.core.connector_errors import FetchFailed, FetchRefused
from brain.core.fetch_client import Fetcher
from brain.core.fetch_settings import for_source
from brain.core.fetch_transport import QUIET_LOGGERS, HttpTransport
from brain.core.fetch_values import Credential
from brain.core.log import JsonFormatter, configure
from brain.core.secret_refs import Secret
from brain.testing.fake_fetch import FakeResolver
from tests.core.fetch_servers import serve
from tests.core.fetch_support import SOURCE, entry, settings

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-WIRE"
LOWER = CANARY.lower()
HOST = f"{LOWER}.test"


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(JsonFormatter())
        self.records: list[logging.LogRecord] = []
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self.lines.append(self.format(record))


def _reopen_library_loggers(handler: logging.Handler) -> list[tuple[logging.Logger, Any]]:
    """Undo what a later logging configuration can undo; return what to restore."""
    saved = []
    for name in QUIET_LOGGERS:
        logger = logging.getLogger(name)
        saved.append((logger, (logger.level, logger.disabled, logger.propagate)))
        logger.setLevel(logging.DEBUG)
        logger.disabled = False
        logger.propagate = True
        logger.addHandler(handler)
    return saved


@pytest.fixture
def capture() -> Iterator[Capture]:
    handler = Capture()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    HttpTransport(None)  # the transport silences its libraries when it is built...
    saved = _reopen_library_loggers(handler)  # ...and a later configuration reopens them
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
        for logger, (old_level, disabled, propagate) in saved:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
            logger.disabled = disabled
            logger.propagate = propagate


def _assert_clean(capture: Capture, error: BaseException | None, *objects: object) -> None:
    texts = list(capture.lines)
    for record in capture.records:
        texts += [record.getMessage(), repr(record.args), repr(vars(record))]
    seen = 0
    while error is not None and seen < 10:
        texts += [str(error), repr(error), repr(error.args)]
        error = error.__cause__ or error.__context__
        seen += 1
    texts += [repr(o) for o in objects]
    for text in texts:
        assert CANARY not in text, text
        assert LOWER not in text, text
    assert all(not r.name.startswith(("httpcore", "h11")) for r in capture.records)


def _client(port: int, answers: dict[str, Any], *, ca_file: Path | None = None) -> Fetcher:
    allow = [entry(HOST, [port], ["127.0.0.1/32"], plain_http_credentials=True)]
    configured = settings(allow, fetch_ca_file=ca_file)
    transport = HttpTransport(configured.fetch_ca_file)
    return Fetcher(for_source(configured, SOURCE), FakeResolver(answers), transport)


def _response(*headers: str, status: str = "200 OK", body: bytes = b"") -> bytes:
    lines = [f"HTTP/1.1 {status}", *headers, f"Content-Length: {len(body)}", "", ""]
    return "\r\n".join(lines).encode("latin-1") + body


async def test_a_successful_exchange_logs_no_header(capture: Capture) -> None:
    response = _response(
        "Content-Type: text/plain",
        f"Set-Cookie: session={CANARY}",
        f"X-Server-Note: {CANARY}",
        body=b"ok",
    )
    async with serve(response) as server:
        client = _client(server.port, {HOST: ("127.0.0.1",)})
        credential = Credential.bearer(f"http://{HOST}:{server.port}", Secret(CANARY))
        result = await client.get(
            f"http://{HOST}:{server.port}/{CANARY}?q={CANARY}",
            headers={"X-Note": CANARY},
            credential=credential,
        )
    assert result.status == 200
    assert result.content == b"ok"
    assert CANARY.encode() in server.requests[0]  # the request did carry the canary
    _assert_clean(capture, None, result, client)  # a credential's repr shows its origin


async def test_a_refused_redirect_logs_no_location(capture: Capture) -> None:
    response = _response(f"Location: http://{HOST}2.test/{CANARY}", status="302 Found")
    async with serve(response) as server:
        client = _client(server.port, {HOST: ("127.0.0.1",), f"{HOST}2.test": ("10.0.0.1",)})
        with pytest.raises(FetchRefused) as info:
            await client.get(f"http://{HOST}:{server.port}/{CANARY}")
    assert info.value.reason == "address"
    _assert_clean(capture, info.value, client)


async def test_a_tls_failure_logs_no_name(capture: Capture, tmp_path: Path) -> None:
    ca = trustme.CA()
    ca_file = tmp_path / "ca.pem"
    ca.cert_pem.write_to_path(str(ca_file))
    server_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert("other.test").configure_cert(server_context)
    async with serve(tls=server_context) as server:
        client = _client(server.port, {HOST: ("127.0.0.1",)}, ca_file=ca_file)
        with pytest.raises(FetchFailed) as info:
            await client.get(f"https://{HOST}:{server.port}/{CANARY}")
    assert info.value.reason == "tls"
    _assert_clean(capture, info.value, client)


def test_every_httpcore_logger_is_silenced() -> None:
    """The installed ``httpcore`` names no logger outside :data:`QUIET_LOGGERS`."""
    package = Path(httpcore.__file__).parent
    names = set()
    for path in package.rglob("*.py"):
        names |= set(re.findall(r"getLogger\(\s*[\"']([^\"']+)[\"']", path.read_text("utf-8")))
    assert names
    assert names <= set(QUIET_LOGGERS)
    HttpTransport(None)
    for name in QUIET_LOGGERS:
        logger = logging.getLogger(name)
        assert logger.level > logging.CRITICAL
        assert not logger.filter(logging.makeLogRecord({"name": name, "msg": "x"}))


def test_silencing_is_idempotent() -> None:
    fetch_transport.quiet_library_logs()
    fetch_transport.quiet_library_logs()
    for name in QUIET_LOGGERS:
        assert len(logging.getLogger(name).filters) == 1


async def test_a_cancelled_tls_handshake_closes_its_socket() -> None:
    """Security review note 3: a handshake cancelled by the caller leaves no open socket."""
    accepted = asyncio.Event()
    closed = asyncio.Event()
    writers: list[asyncio.StreamWriter] = []

    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        accepted.set()
        while await reader.read(4096):  # never answers the ClientHello
            pass
        closed.set()

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        client = _client(port, {HOST: ("127.0.0.1",)})
        task = asyncio.create_task(client.get(f"https://{HOST}:{port}/"))
        await asyncio.wait_for(accepted.wait(), 5)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(closed.wait(), 2)
    finally:
        server.close()
        for writer in writers:
            writer.close()
        await server.wait_closed()


def test_every_anyio_logger_is_silenced() -> None:
    """``anyio`` logs through ``getLogger(__name__)`` only, in ``anyio.streams.tls``."""
    package = Path(anyio.__file__).parent
    modules = set()
    for path in package.rglob("*.py"):
        text = path.read_text("utf-8")
        assert not re.search(r"getLogger\(\s*[\"']", text), path
        if "getLogger(__name__)" in text:
            relative = path.relative_to(package.parent).with_suffix("")
            modules.add(".".join(relative.parts))
    assert modules == {"anyio.streams.tls"}
    assert modules <= set(QUIET_LOGGERS)


def test_logging_configuration_silences_the_libraries() -> None:
    """``brain.core.log.configure`` silences them too, before any transport exists."""
    saved = {}
    for name in QUIET_LOGGERS:
        logger = logging.getLogger(name)
        saved[name] = (logger.level, list(logger.filters))
        logger.setLevel(logging.NOTSET)
        for f in list(logger.filters):
            logger.removeFilter(f)
    root = logging.getLogger()
    level, handlers = root.level, list(root.handlers)
    try:
        configure(Settings.model_validate({"log_level": "DEBUG"}))
        for name in QUIET_LOGGERS:
            logger = logging.getLogger(name)
            assert logger.level > logging.CRITICAL
            assert not logger.filter(logging.makeLogRecord({"name": name, "msg": "x"}))
    finally:
        root.setLevel(level)
        for h in list(root.handlers):
            if h not in handlers:
                root.removeHandler(h)
        for name, (old, filters) in saved.items():
            logger = logging.getLogger(name)
            logger.setLevel(old)
            for f in list(logger.filters):
                logger.removeFilter(f)
            for f in filters:
                logger.addFilter(f)
