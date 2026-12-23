"""Running ``brain.operations.retire`` in tests (M12-5). Synthetic data only."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from brain.config import Settings
from brain.operations import retire

Run = tuple[int, str, str]


def connecting(url: str, wrap: Callable[[Any], Any] | None = None) -> retire.Connect:
    """The command's connection, made to ``url``; ``wrap`` may put a double around it."""

    async def connect(settings: Settings) -> Any:
        conn = await psycopg.AsyncConnection.connect(url, autocommit=True)
        return conn if wrap is None else wrap(conn)

    return connect


async def run(
    capsys: pytest.CaptureFixture[str],
    url: str,
    *argv: str,
    wrap: Callable[[Any], Any] | None = None,
) -> Run:
    """Exit code, stdout and stderr of one command (in a thread: it runs its own event loop)."""
    capsys.readouterr()
    try:
        code = await asyncio.to_thread(retire.main, argv, connect=connecting(url, wrap))
    except SystemExit as exit_:  # argparse
        code = int(exit_.code or 0)
    out, err = capsys.readouterr()
    return code, out, err
