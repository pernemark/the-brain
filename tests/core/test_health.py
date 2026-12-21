import asyncio
import logging

import pytest

from brain.config import Settings
from brain.core import health
from brain.core.health import default_checks, run_checks

pytestmark = pytest.mark.anyio


async def _ok() -> bool:
    return True


async def _false() -> bool:
    return False


async def _boom() -> bool:
    raise RuntimeError("secret-sentinel-text")


def test_default_checks_include_the_database_and_the_content_store() -> None:
    assert list(default_checks(Settings())) == ["database", "content_store"]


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
