"""Credential state, next runs and times, pure (M13-5 criteria 4 and 5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from itertools import chain, combinations, product
from uuid import UUID

import pytest

from brain.core.catalog.source_overview import SourceOverview
from brain.core.secret_binding_policy import (
    Binding,
    binding_state,
    effective_names,
)
from brain.core.source_secret_names_policy import source_secret_name
from brain.core.source_secrets import Held
from brain.operations.console_answer_calc import (
    Directory,
    SourceFacts,
    credential_state,
    detail_answer,
    next_due,
    shown_time,
)

A = UUID("0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
B = UUID("ffeeddcc-bbaa-4998-8776-655443322110")
STORED, ABSENT = source_secret_name(A, "stored"), source_secret_name(A, "absent")
FOREIGN, MALFORMED = source_secret_name(B, "stored"), "ui.stored"
PLACED, PLATFORM = "a_file_that_is_not_there", "database_password"
NAMES = (STORED, ABSENT, FOREIGN, MALFORMED, PLACED, PLATFORM)
FIELDS = frozenset({"stored"})
BINDINGS = (None, "none", "outdated", "partial", "a state of tomorrow", "")


def subsets() -> list[tuple[str, ...]]:
    return list(chain.from_iterable(combinations(NAMES, n) for n in range(len(NAMES) + 1)))


def test_the_first_rule_that_applies_wins_for_every_combination() -> None:
    seen = set()
    for names, binding in product(subsets(), BINDINGS):
        if not names:
            expected = "not_needed"
        elif {ABSENT, FOREIGN, MALFORMED} & set(names):
            expected = "missing"
        elif binding == "outdated":
            expected = "outdated"
        elif binding is None:
            expected = "ready"
        else:
            expected = "unapproved"
        assert credential_state(names, A, FIELDS, binding) == expected, (names, binding)
        seen.add(expected)
    assert len(seen) == 5


@pytest.mark.parametrize(
    ("names", "stored", "binding", "expected"),
    [
        ([PLACED], frozenset(), None, "ready"),  # the server does not claim that the file exists
        ([PLACED], frozenset(), "none", "unapproved"),
        ([STORED], frozenset(), None, "missing"),
        ([STORED, PLACED], FIELDS, "partial", "unapproved"),
        ([STORED], FIELDS, "outdated", "outdated"),
        ([STORED], FIELDS, None, "ready"),
        ([FOREIGN], FIELDS, None, "missing"),
    ],
)
def test_the_rows_the_page_relies_on(
    names: list[str], stored: frozenset[str], binding: str | None, expected: str
) -> None:
    assert credential_state(names, A, stored, binding) == expected


def test_ready_means_that_the_engine_gives_every_referenced_name() -> None:
    """With the real binding rules: also the platform names, for which nothing is ever `ready`."""
    ready, platform = 0, set()
    for names, bound, current in product(subsets(), subsets(), (True, False)):
        referenced = frozenset(names)
        binding = Binding(A, frozenset(bound), "d" if current else "old") if bound else None
        effective = effective_names(referenced, binding, "d")
        state = credential_state(
            names, A, FIELDS, binding_state(referenced, binding, "d", effective)
        )
        if state == "ready":
            assert referenced
            assert effective == referenced
            ready += 1
        if names == (PLATFORM,):
            platform.add((binding is not None and not current, state))
    assert ready
    # `unapproved` whatever is bound, but `outdated` comes first while the approval is outdated.
    assert platform == {(False, "unapproved"), (True, "outdated")}


# --- criterion 4: next runs -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("schedule", "now", "expected"),
    [
        ("*/5 * * * *", "2026-06-01T12:05:00", "2026-06-01T12:10:00.000000Z"),  # a due minute
        ("*/5 * * * *", "2026-06-01T12:05:59.999999", "2026-06-01T12:10:00.000000Z"),
        ("*/5 * * * *", "2026-06-01T12:04:59", "2026-06-01T12:05:00.000000Z"),
        ("30 2 * * *", "2026-01-31T23:59:00", "2026-02-01T02:30:00.000000Z"),
        ("0 0 31 * *", "2026-03-31T00:00:00", "2026-05-31T00:00:00.000000Z"),
        ("0 0 1 1 *", "2026-12-31T23:59:59", "2027-01-01T00:00:00.000000Z"),
        (None, "2026-06-01T12:05:00", None),
        ("not a schedule", "2026-06-01T12:05:00", None),
        ("0 0 30 2 *", "2026-06-01T12:05:00", None),
    ],
)
def test_next_due(schedule: str | None, now: str, expected: str | None) -> None:
    moment = datetime.fromisoformat(now).replace(tzinfo=UTC)
    assert next_due("on", schedule, moment) == expected
    for state in ("draft", "off", "removed", "a state of tomorrow"):
        assert next_due(state, schedule, moment) is None


def test_times_have_six_digits_so_their_order_as_text_is_their_order() -> None:
    whole = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    moments = [whole + timedelta(microseconds=n) for n in (0, 1, 10, 500_000, 999_999, 1_000_000)]
    shown = [shown_time(each) for each in moments]
    assert shown[0] == "2026-06-01T12:00:00.000000Z"
    assert shown == sorted(shown)
    assert len({len(each) for each in shown}) == 1
    elsewhere = whole.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert shown_time(elsewhere) == shown[0]


# --- the directory as an answer sees it -----------------------------------------------------------


def test_only_a_read_that_worked_proves_that_nothing_is_left() -> None:
    read = Directory(True, {A: Held(dict.fromkeys(FIELDS, 1), True), B: Held({}, False)})
    assert (read.readable, read.fields(A), read.left(A), read.left(B)) == (
        True,
        FIELDS,
        True,
        False,
    )
    broken = Directory(True, None)
    assert (broken.readable, broken.fields(A), broken.left(A)) == (False, frozenset(), True)
    unset = Directory(False, None)
    assert (unset.readable, unset.fields(A), unset.left(A)) == (False, frozenset(), False)
    unasked = Directory(True, {})  # an id the read was not for
    assert (unasked.fields(A), unasked.left(A)) == (frozenset(), True)


def test_an_approval_s_names_are_in_the_form_of_the_page() -> None:
    """Each shown form once, sorted (M13-45): the id of another source is in no answer."""
    moment = datetime(2026, 6, 1, tzinfo=UTC)
    approved = (FOREIGN, source_secret_name(B, "other"), STORED, PLACED)
    source = SourceOverview(
        id=A,
        name="synthetic",
        connector_type="web",
        schedule=None,
        reconcile_schedule=None,
        state="off",
        removed_at=None,
        secret_names=(),
        binding_state=None,
        last_sync=None,
        last_reconcile=None,
        last_sync_success_at=None,
        last_reconcile_success_at=None,
        updated_at=moment,
        approved_at=None,
        approved_names=approved,
    )
    answer = detail_answer(SourceFacts(source, {}, {}), moment, Directory(False, None))
    assert answer["source"]["approved_names"] == [
        PLACED,
        "console:(not usable)",
        "console:stored",
    ]
    assert str(B) not in str(answer)
