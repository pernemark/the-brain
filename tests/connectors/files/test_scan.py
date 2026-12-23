"""Hashing a listed file and the per-call hash budget (``docs/work/M04-6.md`` decision 9 and
criterion 9; synthetic files only)."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.connectors.files import local_backend, passes
from brain.connectors.files.backend import BackendFailure, FileRead
from brain.connectors.files.errors import ListingFailed
from tests.connectors.files import support
from tests.connectors.files.support import Clock, settle, write

pytestmark = pytest.mark.anyio


async def test_a_backend_failure_while_hashing_fails_the_call(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not a ``meta:`` marker and not an omission: a partial listing is never complete."""
    write(root, "a.txt", b"first")
    write(root, "b.txt", b"second")
    clock.value = settle()

    async def failing(self: object, path: tuple[str, ...], file_id: int, limit: int) -> FileRead:
        raise BackendFailure

    monkeypatch.setattr(local_backend.LocalBackend, "read_file", failing)
    src = support.source(root)
    with pytest.raises(ListingFailed) as listed:
        await support.discover(src, guard=False)
    with pytest.raises(ListingFailed) as changed:
        await support.changes(src, None, guard=False)
    for raised in (listed.value, changed.value):
        assert raised.__cause__ is None
        assert raised.__context__ is None


async def test_the_hash_budget_ends_a_page(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c", "d", "e"):
        write(root, name, b"x" * 10)
    clock.value = settle()
    src = support.source(root, page_size=1000)
    unbounded, _, _ = await support.full_pass(src)
    assert len(unbounded) == 5
    monkeypatch.setattr(passes, "HASH_BUDGET", 20)  # two 10-byte files reach it
    first = await support.changes(support.with_view(src), None)
    assert [c.path for c in first.changes] == ["a", "b"]
    assert not first.complete
    found, starts, _ = await support.full_pass(support.with_view(src))
    assert [c.path for c in found] == [c.path for c in unbounded]
    # Four calls (a b, c d, e and the walk's end, the sweep); the first from no checkpoint.
    assert len(starts) == 3


def test_the_budgets() -> None:
    assert passes.HASH_BUDGET == 64 * 1024 * 1024
    assert passes.VISIT_BUDGET == 5000
