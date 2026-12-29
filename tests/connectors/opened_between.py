"""One act of the source just before a connector's first read of permissions, for the tests of
``docs/work/M12-100.md`` criterion 3. SYNTHETIC FIXTURES."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import pytest


def before_permissions(
    monkeypatch: pytest.MonkeyPatch, connector: type, act: Callable[[], object]
) -> list[bool]:
    """``act`` happens once, before the first ``permissions`` or ``permissions_of`` call. The list
    holds one entry when it has happened."""
    done: list[bool] = []

    def wrap(real: Any) -> Any:
        async def call(self: Any, *args: Any) -> Any:
            if not done:
                done.append(True)
                result = act()
                if inspect.isawaitable(result):
                    await result
            return await real(self, *args)

        return call

    for name in ("permissions", "permissions_of"):
        if hasattr(connector, name):
            monkeypatch.setattr(connector, name, wrap(getattr(connector, name)))
    return done
