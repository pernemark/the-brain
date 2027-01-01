"""Which revisions a removal takes (M12-111 decisions 2 and 3). Synthetic data only."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from brain.core.catalog.revision_removal import Revision
from brain.operations import revisions_calc as calc

START = datetime(2026, 1, 1, tzinfo=UTC)


def revision(n: int, status: str = "fetched", content_hash: str | None = "a" * 64) -> Revision:
    return Revision(uuid4(), f"r{n}", START + timedelta(n), status, content_hash, 0)


def code_of(call: object) -> str:
    with pytest.raises(calc.Refused) as raised:
        call()  # type: ignore[operator]
    return raised.value.code


def test_the_current_revision_is_listed_only_when_it_is_not_fetched() -> None:
    old, current = revision(1), revision(2)
    assert calc.listed([old, current], current.id) == [old]
    emptied = dataclasses.replace(current, status="removed")
    assert calc.listed([old, emptied], current.id) == [old, emptied]


def test_what_is_chosen() -> None:
    old, begun = revision(1), revision(2, "removed")
    done, current = revision(3, "removed", None), revision(4)
    every = [old, begun, done, current]
    assert calc.chosen(every, current.id, None) == [old, begun]
    assert calc.chosen(every, current.id, [done.id, old.id, old.id]) == [old]
    assert code_of(lambda: calc.chosen(every, current.id, [current.id])) == calc.CURRENT
    assert code_of(lambda: calc.chosen(every, current.id, [UUID(int=1)])) == "unknown_revision"


def test_at_most_a_hundred() -> None:
    every = [revision(n) for n in range(101)]
    assert code_of(lambda: calc.chosen(every, None, None)) == calc.TOO_MANY
    assert code_of(lambda: calc.chosen(every, None, [each.id for each in every])) == calc.TOO_MANY
    assert len(calc.chosen(every[:100], None, None)) == 100


def test_the_digest_is_compared_only_when_a_removal_begins() -> None:
    old, begun = revision(1), revision(2, "removed")
    every = [old, begun]
    given = calc.digest_of(every)
    calc.check_digest(every, None, [old], given)
    calc.check_digest(every, None, [begun], "0" * 64)
    assert code_of(lambda: calc.check_digest(every, None, [old], "0" * 64)) == calc.CHANGED


@pytest.mark.parametrize(
    "change",
    [{"source_revision": "x"}, {"shared": 1}, {"status": "removed"}, {"fetched_at": START}],
)
def test_the_digest_is_of_what_the_count_shows(change: dict[str, object]) -> None:
    old = revision(1)
    assert calc.digest_of([old]) != calc.digest_of([dataclasses.replace(old, **change)])  # type: ignore[arg-type]


def test_a_report_shows_a_hundred_and_no_hash() -> None:
    every = [revision(n) for n in range(103)]
    report = calc.Count(uuid4(), "item", every, {}).report()
    assert (len(report["revisions"]), report["more"]) == (100, 3)
    assert "a" * 64 not in repr(report)
