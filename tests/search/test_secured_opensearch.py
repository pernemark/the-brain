"""The document index on an OpenSearch with its security plugin on (M08-11 criteria 1, 2 and 4).

The stand-in is ``opensearch-secure`` of ``scripts/dev/test-services.sh``: a synthetic CA and
certificate (``localhost`` and 127.0.0.1) and a random admin password, made for the run.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import socket
import traceback
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any

import httpx
import pytest
import trustme

from brain.config import MissingSecret, Settings
from brain.core import fetch_transport, jobs, worker
from brain.core.embeddings import Embedder
from brain.search import index_job
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_credential import SEARCH_PASSWORD_SECRET
from brain.search.search_errors import IndexRejected, IndexUnavailable, SearchError
from brain.testing import services
from tests.search.support import World, job, lines

WRONG_PASSWORD = "synthetic-Wrong-Pw-5521"
OTHER_NAME = "other.example.test"


class Secured:
    """The stand-in: settings that reach it, with the password file in a secrets directory of the
    test, and direct requests as its admin."""

    def __init__(self, secrets_dir: Path) -> None:
        self.url = services.require(services.OPENSEARCH_SECURE_URL)
        self.ca_file = Path(services.require(services.OPENSEARCH_SECURE_CA_FILE))
        self.username = services.require(services.OPENSEARCH_SECURE_USERNAME)
        password_file = Path(services.require(services.OPENSEARCH_SECURE_PASSWORD_FILE))
        self.password = password_file.read_text()
        self.secrets_dir = secrets_dir
        (secrets_dir / SEARCH_PASSWORD_SECRET).write_text(self.password)

    def values(self, **values: Any) -> dict[str, Any]:
        return {
            "search_url": self.url,
            "search_username": self.username,
            "secrets_dir": self.secrets_dir,
            "search_ca_file": self.ca_file,
            **values,
        }

    async def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        context = fetch_transport.tls_context(self.ca_file)
        auth = (self.username, self.password)
        async with httpx.AsyncClient(
            base_url=self.url, auth=auth, verify=context, trust_env=False, timeout=60
        ) as client:
            return await client.request(method, path, json=body)

    async def count(self, alias: str) -> int:
        await self.call("POST", f"/{alias}/_refresh")
        return int((await self.call("GET", f"/{alias}/_count")).json()["count"])


@pytest.fixture
async def secured(world: World, tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Secured]:
    """``world`` with its settings on the stand-in; the alias's indexes are deleted afterwards."""
    found = Secured(tmp_path_factory.mktemp("secrets"))
    world.settings = world.make_settings(**found.values())
    try:
        yield found
    finally:
        listed = await found.call("GET", f"/_cat/indices/{world.alias}*?format=json")
        for row in listed.json():
            await found.call("DELETE", f"/{row['index']}")


def _forms(username: str, *passwords: str) -> list[str]:
    """What must appear nowhere: each password, and its Base64 alone and in the header."""
    return [
        form
        for password in passwords
        for form in (
            password,
            base64.b64encode(password.encode()).decode().rstrip("="),
            base64.b64encode(f"{username}:{password}".encode()).decode().rstrip("="),
        )
    ]


def _log_everything(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """``DEBUG`` for every logger, the HTTP libraries' too. Code another test ran in this process
    may have silenced those, by level (``HttpEmbedder``) or by a filter that drops every record
    (``brain.core.library_logs``): both are lifted for this test, so it sees what they would log."""
    caplog.set_level(logging.DEBUG)
    for name in list(logging.root.manager.loggerDict):
        if name.split(".")[0] in ("httpx", "httpcore"):
            caplog.set_level(logging.DEBUG, logger=name)
            monkeypatch.setattr(logging.getLogger(name), "filters", [])


def _shown(records: Iterable[logging.LogRecord], errors: Iterable[BaseException]) -> str:
    logged = [f"{r.getMessage()} {r.exc_text} {r.__dict__}" for r in records]
    raised = []
    for error in errors:
        found = traceback.TracebackException.from_exception(error, capture_locals=True)
        raised += [*found.format(), str(error), repr(error), repr(error.args)]
    return "\n".join(logged + raised)


@pytest.mark.anyio
async def test_the_stand_in_refuses_anonymous_requests(secured: Secured) -> None:
    context = fetch_transport.tls_context(secured.ca_file)
    async with httpx.AsyncClient(verify=context, trust_env=False) as client:
        assert (await client.get(secured.url)).status_code == 401


@pytest.mark.anyio
async def test_index_creation_bulk_write_and_mapping(
    world: World,
    secured: Secured,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _log_everything(caplog, monkeypatch)
    source = await world.source()
    asset = await world.add(source, "a", lines("words"))
    await world.run(source)
    assert set(await world.entries()) == {asset}
    assert await secured.count(world.alias) == 1
    client = OpenSearchClient(world.settings)
    try:
        found = await client.index_mapping(world.alias)
        assert found is not None
        ((name, meta),) = found.items()
        assert name.startswith(f"{world.alias}-m")
        assert meta
        shown = repr(client) + repr(client._client) + repr(client._client.auth)
        shown += repr(vars(client._client.auth)) + repr(world.settings)
    finally:
        await client.aclose()
    assert any(record.name.startswith("httpcore") for record in caplog.records)
    shown += _shown(caplog.records, [])
    for form in _forms(secured.username, secured.password):
        assert form not in shown


def _other_ca(directory: Path) -> Path:
    path = directory / "other-ca.pem"
    trustme.CA().cert_pem.write_to_path(path)
    return path


def _broken(case: str, secured: Secured, directory: Path) -> dict[str, Any]:
    """The settings of one case of criterion 2, each one thing away from the working ones."""
    if case == "no-password-file":
        return {"secrets_dir": directory}
    if case in ("empty-password-file", "wrong-password"):
        text = WRONG_PASSWORD if case == "wrong-password" else ""
        (directory / SEARCH_PASSWORD_SECRET).write_text(text)
        return {"secrets_dir": directory}
    if case == "no-ca-file":
        return {"search_ca_file": None}
    if case == "another-ca":
        return {"search_ca_file": _other_ca(directory)}
    assert case == "another-name"
    return {"search_url": f"https://{OTHER_NAME}:{httpx.URL(secured.url).port}"}


CASES: dict[str, type[Exception]] = {
    "no-password-file": MissingSecret,
    "empty-password-file": MissingSecret,
    "wrong-password": IndexRejected,
    "no-ca-file": IndexUnavailable,
    "another-ca": IndexUnavailable,
    "another-name": IndexUnavailable,
}


def _resolve_other_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """``OTHER_NAME`` is 127.0.0.1, without a lookup; every other name stays blocked."""
    guarded = socket.getaddrinfo

    def resolve(host: Any, *args: Any, **kwargs: Any) -> Any:
        found = "127.0.0.1" if host in (OTHER_NAME, OTHER_NAME.encode()) else host
        return guarded(found, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


async def _tls_error(settings: Settings) -> str:
    """The text of the TLS failure itself, so a stand-in that is merely down cannot pass."""
    context = fetch_transport.tls_context(settings.search_ca_file)
    async with httpx.AsyncClient(verify=context, trust_env=False) as client:
        with pytest.raises(httpx.ConnectError) as caught:
            await client.get(settings.search_url)
    return str(caught.value)


async def _run_job(
    world: World, settings: Settings, embedder: Embedder | None = None
) -> tuple[BaseException, str]:
    """One index job through the real queue: what its handler raised, and the stored error."""
    client = OpenSearchClient(settings)
    handler = index_job.build_handler(world.env, embedder, client)
    raised: list[BaseException] = []

    async def recording(found: Any) -> None:
        try:
            await handler(found)
        except Exception as error:
            raised.append(error)
            raise

    (source,) = (await world.rows("SELECT id FROM sources"))[0]
    async with world.connect() as conn:
        await jobs.enqueue(conn, "index", job(source).payload, "secured", max_attempts=1)
    stop = asyncio.Event()
    task = asyncio.create_task(
        worker.run(world.connect, {"index": recording}, stop, kinds=["index"], poll_seconds=0.05)
    )
    try:
        for _ in range(400):
            row = (await world.rows("SELECT * FROM jobs"))[0]
            if "dead" in row:
                break
            await asyncio.sleep(0.05)
    finally:
        stop.set()
        await task
        await client.aclose()
    assert "dead" in row
    (error,) = raised
    return error, json.dumps([str(value) for value in row])


@pytest.mark.anyio
@pytest.mark.parametrize("case", sorted(CASES))
async def test_a_broken_connection_writes_nothing_and_tells_nothing(
    world: World,
    secured: Secured,
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    source = await world.source()
    first = await world.add(source, "a", lines("words"))
    await world.run(source)
    await world.add(source, "b", lines("other words"))
    _resolve_other_name(monkeypatch)
    broken = _broken(case, secured, tmp_path)
    settings = world.make_settings(**secured.values(**broken))
    if CASES[case] is IndexUnavailable:
        text = await _tls_error(settings)
        assert "CERTIFICATE_VERIFY_FAILED" in text
        assert ("Hostname mismatch" in text) is (case == "another-name")

    _log_everything(caplog, monkeypatch)
    stored = ""
    error: BaseException
    if CASES[case] is MissingSecret:
        with pytest.raises(MissingSecret) as caught:
            OpenSearchClient(settings)
        error = caught.value
        assert SEARCH_PASSWORD_SECRET in str(error)
    else:
        error, stored = await _run_job(world, settings)
        assert isinstance(error, SearchError)
        assert str(error) == type(error).text
        assert any(record.name.startswith("httpcore") for record in caplog.records)
    assert type(error) is CASES[case]
    assert set(await world.entries()) == {first}
    assert await secured.count(world.alias) == 1
    shown = stored + _shown(caplog.records, [error])
    for form in _forms(secured.username, secured.password, WRONG_PASSWORD):
        assert form not in shown

    await world.run(source)  # the same work with the working settings goes through
    assert await secured.count(world.alias) == 2
