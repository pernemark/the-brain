"""``/readyz`` with the check ``search``, on the plain and the secured OpenSearch (M12-19).

The secured stand-in, its broken settings and the log helpers are those of
``tests/search/test_secured_opensearch.py``. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from brain.api import app as app_module
from brain.api.app import create_app
from brain.config import Settings
from brain.core.health import Check
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_credential import SEARCH_PASSWORD_SECRET
from brain.search.search_readiness import search_checks
from brain.testing import services
from tests.search.test_search_readiness import FOUND, all_closed, node, record_clients
from tests.search.test_secured_opensearch import (
    CASES,
    WRONG_PASSWORD,
    Secured,
    _broken,
    _forms,
    _log_everything,
    _resolve_other_name,
    _shown,
    _tls_error,
)

pytestmark = pytest.mark.anyio

READY = {"status": "ok", "checks": {"database": "ok", "search": "ok"}}
NOT_READY = {"status": "failed", "checks": {"database": "ok", "search": "failed"}}
NODES = ("plain", "secured")
# The class each failure is logged with: it tells the case apart from any other failure.
SCRIPTED = {
    "closed-port": "IndexUnavailable",
    "error-500": "IndexUnavailable",
    "no-answer": "IndexUnavailable",
    "redirect": "IndexRejected",
}


async def _ok() -> bool:
    return True


@pytest.fixture
def others(monkeypatch: pytest.MonkeyPatch) -> dict[str, Check]:
    """The checks of the other services, one that is ready: these tests are about ``search``."""
    checks: dict[str, Check] = {"database": _ok}
    monkeypatch.setattr(app_module, "default_checks", lambda settings: dict(checks))
    return checks


@pytest.fixture
def alias() -> str:
    return f"t-{uuid4().hex[:16]}"


@pytest.fixture
def secured(tmp_path_factory: pytest.TempPathFactory) -> Secured:
    return Secured(tmp_path_factory.mktemp("secrets"))


def _settings(kind: str, alias: str, directory: Path) -> Settings:
    if kind == "plain":
        return Settings(search_url=services.require(services.OPENSEARCH_URL), search_index=alias)
    return Settings(**Secured(directory).values(search_index=alias))


def _client(app: Any) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def _readyz(app: Any) -> httpx.Response:
    async with _client(app) as client:
        return await client.get("/readyz")


@asynccontextmanager
async def _index(settings: Settings, alias: str, wanted: bool) -> AsyncIterator[None]:
    """The alias, with one index, if ``wanted``; deleted afterwards."""
    if not wanted:
        yield
        return
    client = OpenSearchClient(settings)
    name = f"{alias}-m1-synthetic"
    body = {"settings": {"number_of_shards": 1, "number_of_replicas": 0}}
    try:
        await client.create_index(name, body, exists_ok=False)
        await client.put_alias(name, alias)
        yield
    finally:
        await client.delete_index(name)
        await client.aclose()


def _failures(records: Iterable[logging.LogRecord]) -> list[Any]:
    """The logged failures of the check: exactly its name and the class of the error."""
    return [
        record.__dict__["fields"]
        for record in records
        if record.name == "brain.core.health" and record.levelno == logging.WARNING
    ]


async def _error_of(settings: Settings) -> list[BaseException]:
    try:
        await search_checks(settings)["search"]()
    except Exception as error:
        return [error]
    return []


async def _assert_nothing_shown(
    settings: Settings,
    response: httpx.Response,
    records: list[logging.LogRecord],
    passwords: tuple[str, ...],
) -> None:
    errors = await _error_of(settings)
    check = search_checks(settings)["search"]
    told = response.text + repr(response.headers) + repr(check)
    username = settings.search_username or "synthetic-no-user"
    everything = told + _shown(records, errors)
    for form in _forms(username, *passwords):
        assert form not in everything
    own = told + _shown((r for r in records if r.name.split(".")[0] == "brain"), [])
    own += "".join(f"{error} {error!r} {error.args}" for error in errors)
    host = httpx.URL(settings.search_url).host
    for value in (host, settings.search_index, settings.search_username):
        assert value is None or value not in own
    logged = response.text + _shown(records, [])
    assert not any(str(error) in logged for error in errors)


@pytest.mark.parametrize("with_alias", [False, True])
@pytest.mark.parametrize("kind", NODES)
async def test_a_reachable_node_is_ready_with_and_without_the_alias(
    others: dict[str, Check],
    alias: str,
    kind: str,
    with_alias: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _settings(kind, alias, tmp_path)
    app = create_app(settings)
    async with _index(settings, alias, with_alias):
        _log_everything(caplog, monkeypatch)
        response = await _readyz(app)
        assert response.status_code == 200
        assert response.json() == READY
        assert any(record.name.startswith("httpcore") for record in caplog.records)
        file = tmp_path / SEARCH_PASSWORD_SECRET
        passwords = (file.read_text(),) if kind == "secured" else ()
        await _assert_nothing_shown(settings, response, list(caplog.records), passwords)


@pytest.mark.parametrize("case", sorted(CASES))
async def test_a_broken_connection_is_not_ready_and_tells_nothing(
    others: dict[str, Check],
    secured: Secured,
    alias: str,
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _resolve_other_name(monkeypatch)
    broken = _broken(case, secured, tmp_path)
    settings = Settings(**secured.values(search_index=alias, **broken))
    if CASES[case].__name__ == "IndexUnavailable":
        assert "CERTIFICATE_VERIFY_FAILED" in await _tls_error(settings)
    app = create_app(settings)
    _log_everything(caplog, monkeypatch)
    response = await _readyz(app)
    assert response.status_code == 503
    assert response.json() == NOT_READY
    assert _failures(caplog.records) == [{"check": "search", "error": CASES[case].__name__}]
    passwords = (secured.password, WRONG_PASSWORD)
    await _assert_nothing_shown(settings, response, list(caplog.records), passwords)


@pytest.mark.parametrize("case", sorted(SCRIPTED))
async def test_a_node_that_does_not_answer_well_is_not_ready(
    others: dict[str, Check],
    alias: str,
    case: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with node(lambda path: FOUND) as target:
        status = {"error-500": 500, "redirect": 302}.get(case, 200)
        location = f"Location: {target.url}/\r\n" if case == "redirect" else ""
        async with node(lambda path: (status, FOUND[1]), location) as found:
            if case == "no-answer":
                found.gate.clear()
            if case == "closed-port":
                await found.stop()
            settings = Settings(search_url=found.url, search_index=alias)
            app = create_app(settings)
            _log_everything(caplog, monkeypatch)
            started = time.monotonic()
            response = await _readyz(app)
            assert time.monotonic() - started < 5
            assert response.status_code == 503
            assert response.json() == NOT_READY
            assert _failures(caplog.records) == [{"check": "search", "error": SCRIPTED[case]}]
            await _assert_nothing_shown(settings, response, list(caplog.records), ())
        assert target.requests == []


async def test_it_recovers_when_the_node_is_back(others: dict[str, Check], alias: str) -> None:
    async with node(lambda path: FOUND) as found:
        app = create_app(Settings(search_url=found.url, search_index=alias))
        assert (await _readyz(app)).json() == READY
        await found.stop()
        assert (await _readyz(app)).json() == NOT_READY
        await found.start()
        assert (await _readyz(app)).json() == READY


async def test_it_recovers_when_the_password_is_right_again(
    others: dict[str, Check], secured: Secured, alias: str
) -> None:
    app = create_app(Settings(**secured.values(search_index=alias)))
    file = secured.secrets_dir / SEARCH_PASSWORD_SECRET
    file.write_text(WRONG_PASSWORD)
    assert (await _readyz(app)).json() == NOT_READY
    file.write_text(secured.password)
    assert (await _readyz(app)).json() == READY


async def test_without_a_url_the_checks_are_those_of_today() -> None:
    for app, names in (
        (create_app(Settings()), ["database", "content_store"]),
        (
            create_app(Settings(search_url="http://127.0.0.1:9200")),
            ["database", "content_store", "search"],
        ),
    ):
        assert list((await _readyz(app)).json()["checks"]) == names


async def test_explicit_checks_are_used_as_given() -> None:
    async with node(lambda path: FOUND) as found:
        app = create_app(Settings(search_url=found.url), {"dep": _ok})
        assert (await _readyz(app)).json() == {"status": "ok", "checks": {"dep": "ok"}}
        assert found.requests == []


async def test_nothing_is_left_open_or_written(
    others: dict[str, Check], secured: Secured, alias: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def held() -> list[str]:
        """The node's indexes and aliases of this test's name."""
        indexes = (await secured.call("GET", "/_all/_alias?expand_wildcards=all")).json()
        return sorted(f"{name} {found}" for name, found in indexes.items() if alias in str(found))

    clients = record_clients(monkeypatch)
    app = create_app(Settings(**secured.values(search_index=alias)))
    file = secured.secrets_dir / SEARCH_PASSWORD_SECRET
    before = await held()
    for number in range(20):
        ready = number % 2 == 0
        file.write_text(secured.password if ready else WRONG_PASSWORD)
        assert (await _readyz(app)).json() == (READY if ready else NOT_READY)
    assert len(clients) == 20
    assert all_closed(clients)
    assert await held() == before == []


async def test_many_requests_at_once_make_one_login(others: dict[str, Check], alias: str) -> None:
    async with node(lambda path: (401, b"")) as found:
        found.gate.clear()
        app = create_app(Settings(search_url=found.url, search_index=alias))
        asked = [asyncio.ensure_future(_readyz(app)) for _ in range(20)]
        await found.asked()
        await asyncio.sleep(0.2)
        found.gate.set()
        assert [response.json() for response in await asyncio.gather(*asked)] == [NOT_READY] * 20
        assert len(found.requests) == 1


async def test_a_search_that_hangs_changes_no_other_check(
    others: dict[str, Check], alias: str
) -> None:
    async def failed() -> bool:
        return False

    others["other"] = failed
    async with node(lambda path: FOUND) as found:
        found.drip = True  # within the request's time-out: only the whole check's bound ends it
        app = create_app(Settings(search_url=found.url, search_index=alias))
        started = time.monotonic()
        response = await _readyz(app)
        assert time.monotonic() - started < 6
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "other": "failed", "search": "failed"}
