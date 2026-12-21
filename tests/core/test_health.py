import asyncio
import logging
import socket

import pytest

from brain.config import Settings
from brain.core import health
from brain.core.health import default_checks, run_checks
from brain.testing.embeddings_stand_in import EmbeddingsStandIn, Scripted

pytestmark = pytest.mark.anyio


async def _ok() -> bool:
    return True


async def _false() -> bool:
    return False


async def _boom() -> bool:
    raise RuntimeError("secret-sentinel-text")


def test_default_checks_include_the_database_and_the_content_store() -> None:
    assert list(default_checks(Settings())) == ["database", "content_store"]


def embeddings_settings(url: str, dimension: int = 8) -> Settings:
    return Settings(
        embeddings_endpoint=url,
        embeddings_model="test-model",
        embeddings_model_version="1",
        embeddings_dimension=dimension,
    )


def test_the_embeddings_check_exists_only_with_an_endpoint() -> None:
    assert "embeddings" not in default_checks(Settings())
    checks = default_checks(embeddings_settings("http://127.0.0.1:9"))
    assert list(checks) == ["database", "content_store", "embeddings"]


async def test_the_embeddings_check_is_ready_with_a_stand_in() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        results = await run_checks(
            {"embeddings": default_checks(embeddings_settings(stand_in.url))["embeddings"]}
        )
        assert [r.body for r in stand_in.requests] == [
            b'{"model":"test-model","input":["readiness"],"encoding_format":"float"}'
        ]
    assert results == {"embeddings": True}


async def test_the_embeddings_check_is_not_ready_on_the_wrong_dimension() -> None:
    with EmbeddingsStandIn(4) as stand_in:
        checks = {"embeddings": default_checks(embeddings_settings(stand_in.url, 8))["embeddings"]}
        assert await run_checks(checks) == {"embeddings": False}


async def test_the_embeddings_check_is_not_ready_on_a_closed_port() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    checks = {
        "embeddings": default_checks(embeddings_settings(f"http://127.0.0.1:{port}"))["embeddings"]
    }
    assert await run_checks(checks) == {"embeddings": False}


async def test_the_embeddings_check_makes_one_attempt() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(status=503), times=3)
        checks = {"embeddings": default_checks(embeddings_settings(stand_in.url))["embeddings"]}
        assert await run_checks(checks) == {"embeddings": False}
        assert len(stand_in.requests) == 1


async def test_run_checks_reports_each_check() -> None:
    results = await run_checks({"ok": _ok, "false": _false, "boom": _boom})
    assert results == {"ok": True, "false": False, "boom": False}


async def test_non_true_result_fails() -> None:
    async def truthy() -> bool:
        return 1  # type: ignore[return-value]

    assert await run_checks({"truthy": truthy}) == {"truthy": False}


async def test_slow_check_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)

    async def slow() -> bool:
        await asyncio.sleep(5)
        return True

    assert await run_checks({"slow": slow}) == {"slow": False}


async def test_exception_text_never_reaches_the_log(caplog: pytest.LogCaptureFixture) -> None:
    dsn = "postgresql://brain:sentinel-health-password@db.internal:5432/brain"

    async def leaky() -> bool:
        raise RuntimeError(f"could not connect to {dsn} with password sentinel-health-password")

    caplog.set_level(logging.DEBUG)
    assert await run_checks({"database": leaky}) == {"database": False}
    assert caplog.records, "the failure was not logged at all"
    everything = caplog.text + " ".join(str(vars(record)) for record in caplog.records)
    assert "sentinel-health-password" not in everything
    assert "db.internal" not in everything
    assert any("RuntimeError" in str(vars(record)) for record in caplog.records)
