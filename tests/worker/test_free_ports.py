"""Two ports for one process are never the same (``docs/work/M12-119.md`` criterion 5)."""

from __future__ import annotations

import socket
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from tests.worker import console_process


class SameAgain:
    """Sockets of a system that gives the lowest port that no open socket holds: one after the
    other, they all get the same."""

    held: ClassVar[set[int]] = set()

    def __init__(self) -> None:
        self.port = 0

    def bind(self, address: tuple[str, int]) -> None:
        self.port = min(set(range(50000, 50100)) - self.held)
        self.held.add(self.port)

    def getsockname(self) -> tuple[str, int]:
        return "127.0.0.1", self.port

    def __enter__(self) -> SameAgain:
        return self

    def __exit__(self, *error: Any) -> None:
        self.held.discard(self.port)


def test_ports_that_are_chosen_together_differ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console_process, "socket", SimpleNamespace(socket=SameAgain))
    assert console_process.free_port() == console_process.free_port()  # the stand-in does so
    assert console_process.free_ports(3) == [50000, 50001, 50002]
    assert not SameAgain.held


def test_the_ports_are_free_to_listen_on() -> None:
    found = console_process.free_ports(3)
    assert len(set(found)) == 3
    for port in found:
        with socket.create_server(("127.0.0.1", port)):
            pass
