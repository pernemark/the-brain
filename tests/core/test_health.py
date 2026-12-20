import asyncio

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


def test_default_checks_include_the_database() -> None:
    assert list(default_checks(Settings())) == ["database"]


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
