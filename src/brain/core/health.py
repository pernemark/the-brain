"""Readiness checks. A check returns True when its dependency is usable."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping

from brain.config import Settings
from brain.core.db import database_check
from brain.core.http_embedder import embeddings_check
from brain.core.s3_content_store import content_store_check

Check = Callable[[], Awaitable[bool]]

CHECK_TIMEOUT_SECONDS = 5.0

_log = logging.getLogger(__name__)


def default_checks(settings: Settings) -> dict[str, Check]:
    """Checks for the configured dependencies. Adapters add theirs as they land."""
    checks = {
        "database": database_check(settings),
        "content_store": content_store_check(settings),
    }
    if settings.embeddings_endpoint is not None:
        checks["embeddings"] = embeddings_check(settings)
    return checks


async def _run_one(name: str, check: Check) -> bool:
    try:
        return await asyncio.wait_for(check(), timeout=CHECK_TIMEOUT_SECONDS) is True
    except Exception as exc:
        # The type is logged for operators; the text is never logged or returned.
        _log.warning(
            "readiness check failed", extra={"fields": {"check": name, "error": type(exc).__name__}}
        )
        return False


async def run_checks(checks: Mapping[str, Check]) -> dict[str, bool]:
    """Run every check; a check that returns anything but True, raises or times out failed."""
    names = list(checks)
    results = await asyncio.gather(*(_run_one(name, checks[name]) for name in names))
    return dict(zip(names, results, strict=True))
