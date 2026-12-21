"""``brain.core.coverage_policy`` (M02-6 criteria 2 and 3, amendments M01-9 1 and 2): the whole
transition table, every state against every event, written out here independently of the code."""

from __future__ import annotations

import pytest

from brain.core import coverage_policy as policy
from brain.core.coverage_policy import Coverage, InvalidTransition, Step

D, I, S, X, K, F = "discovered", "indexed", "stale", "denied", "skipped", "failed"  # noqa: E741
NONE = None

# event -> (current -> next); the keys of the inner dict are "no row" and the six states.
TABLE: dict[str, dict[str | None, str | None]] = {
    "discovered": {NONE: D, D: D, I: I, S: S, X: X, K: K, F: F},
    "fetched": {NONE: I, D: I, I: I, S: I, X: I, K: I, F: I},
    "newer_seen": {NONE: D, D: D, I: S, S: S, X: S, K: S, F: S},
    "denied": {NONE: X, D: X, I: X, S: X, X: X, K: X, F: X},
    "skipped": {NONE: K, D: K, I: K, S: K, X: K, K: K, F: K},
    "failed": {NONE: F, D: F, I: F, S: F, X: F, K: F, F: F},
    "deleted": {NONE: NONE, D: NONE, I: NONE, S: NONE, X: NONE, K: NONE, F: NONE},
    "restored": {NONE: D, D: D, I: D, S: D, X: D, K: D, F: D},
}
CELLS = [(event, current, nxt) for event, row in TABLE.items() for current, nxt in row.items()]


def test_the_table_here_covers_every_state_and_every_event() -> None:
    assert set(TABLE) == set(policy.EVENTS)
    assert len(policy.EVENTS) == 8  # the seven of criterion 3 and `restored` (amendment 2)
    assert set(policy.STATES) == {D, I, S, X, K, F}
    for row in TABLE.values():
        assert set(row) == {NONE, *policy.STATES}


@pytest.mark.parametrize(("event", "current", "expected"), CELLS)
def test_next_state_is_the_table(event: str, current: str | None, expected: str | None) -> None:
    assert policy.next_state(current, event) == expected


@pytest.mark.parametrize("event", sorted(TABLE))
def test_a_deleted_asset_is_in_no_state_and_a_row_never_survives_deleted(event: str) -> None:
    after = policy.next_state(None, "deleted")
    assert after is None
    assert policy.next_state(I, "deleted") is None
    assert policy.next_state(after, event) == TABLE[event][NONE]  # it can come back by an event


@pytest.mark.parametrize("event", ["", "fetch", "ignored", "FETCHED", " fetched", "deleted\n"])
def test_an_unknown_event_is_refused(event: str) -> None:
    with pytest.raises(InvalidTransition):
        policy.next_state(I, event)


@pytest.mark.parametrize("state", ["", "indexed ", "deleted", "Indexed", "done"])
def test_an_unknown_state_is_refused(state: str) -> None:
    with pytest.raises(InvalidTransition):
        policy.next_state(state, "fetched")


def test_a_str_subclass_is_not_an_event() -> None:
    class Event(str):
        pass

    with pytest.raises(InvalidTransition):
        policy.next_state(I, Event("fetched"))


# --- reasons ---------------------------------------------------------------------------------


@pytest.mark.parametrize("event", ["denied", "skipped", "failed"])
@pytest.mark.parametrize("reason", [None, "", "  ", "x" * 201, "a\x00b", "a\ud800b"])
def test_denied_skipped_and_failed_need_a_clean_reason_code(event: str, reason: str | None) -> None:
    with pytest.raises(InvalidTransition):
        policy.transition(Coverage(I, None), Step(event, reason))


@pytest.mark.parametrize("event", ["discovered", "restored", "fetched", "newer_seen", "deleted"])
def test_the_other_events_carry_no_reason(event: str) -> None:
    with pytest.raises(InvalidTransition):
        policy.transition(Coverage(I, None), Step(event, "text"))


def test_a_reason_must_be_exactly_a_str() -> None:
    class Text(str):
        pass

    for reason in (Text("code"), 5, b"code", ["x"]):
        with pytest.raises(InvalidTransition):
            policy.transition(None, Step("failed", reason))  # type: ignore[arg-type]
    assert policy.transition(None, Step("failed", "x" * 200)) == Coverage(F, "x" * 200)


def test_the_reasons_each_state_carries() -> None:
    assert policy.transition(None, Step("denied", "denied")) == Coverage(X, "denied")
    assert policy.transition(Coverage(I, None), Step("failed", "ConnectorError")) == Coverage(
        F, "ConnectorError"
    )
    assert policy.transition(None, Step("skipped", "max_item_bytes")) == Coverage(
        K, "max_item_bytes"
    )
    assert policy.transition(Coverage(I, None), Step("newer_seen")) == Coverage(S, "newer_revision")
    assert policy.transition(Coverage(S, "newer_revision"), Step("fetched")) == Coverage(I, None)
    assert policy.transition(Coverage(X, "denied"), Step("restored")) == Coverage(D, None)
    assert policy.transition(Coverage(F, "Boom"), Step("newer_seen")) == Coverage(
        S, "newer_revision"
    )


def test_discovering_an_item_that_has_a_row_keeps_its_state_and_reason() -> None:
    for current in (Coverage(I, None), Coverage(S, "newer_revision"), Coverage(F, "Boom")):
        assert policy.transition(current, Step("discovered")) == current
    assert policy.transition(None, Step("discovered")) == Coverage(D, None)


def test_deleted_leaves_no_state() -> None:
    assert policy.transition(Coverage(F, "Boom"), Step("deleted")) is None
    assert policy.transition(None, Step("deleted")) is None  # no row: a no-op (amendment 1)


# --- folding the events of one observation ---------------------------------------------------


def test_restored_then_fetched_moves_a_restored_asset_on_as_usual() -> None:
    steps = policy.observation_steps("restored", "fetched")
    assert [s.event for s in steps] == ["restored", "fetched"]
    assert policy.fold(None, steps) == Coverage(I, None)  # from no row (a tombstone)
    assert policy.fold(Coverage(I, None), steps) == Coverage(I, None)  # after a deleted asset


@pytest.mark.parametrize(
    ("kind", "outcome", "reason", "behind", "expected_events", "result"),
    [
        ("added", "fetched", None, False, ["discovered", "fetched"], Coverage(I, None)),
        ("changed", "fetched", None, False, ["newer_seen", "fetched"], Coverage(I, None)),
        ("renamed", "fetched", None, False, ["newer_seen", "fetched"], Coverage(I, None)),
        ("added", "denied", "denied", False, ["discovered", "denied"], Coverage(X, "denied")),
        (
            "changed",
            "skipped",
            "max_item_bytes",
            False,
            ["newer_seen", "skipped"],
            Coverage(K, "max_item_bytes"),
        ),
        ("restored", "failed", "Boom", False, ["restored", "failed"], Coverage(F, "Boom")),
        (
            "changed",
            "fetched",
            None,
            True,
            ["newer_seen", "newer_seen"],
            Coverage(S, "newer_revision"),
        ),
    ],
)
def test_the_events_of_one_observation(
    kind: str,
    outcome: str,
    reason: str | None,
    behind: bool,
    expected_events: list[str],
    result: Coverage,
) -> None:
    steps = policy.observation_steps(kind, outcome, reason, behind=behind)
    assert [s.event for s in steps] == expected_events
    start = Coverage(I, None) if kind in ("changed", "renamed") else None
    assert policy.fold(start, steps) == result


def test_a_fetched_item_behind_the_source_is_stale_only_when_it_had_content() -> None:
    steps = policy.observation_steps("changed", "fetched", behind=True)
    assert policy.fold(Coverage(I, None), steps) == Coverage(S, "newer_revision")
    assert policy.fold(None, steps) == Coverage(D, None)  # nothing stored yet: only discovered


def test_an_ignored_change_causes_no_transition_and_a_deletion_is_one_event() -> None:
    assert policy.observation_steps("ignored", "fetched") == ()
    assert policy.observation_steps("ignored", "anything") == ()
    assert policy.observation_steps("deleted", "gone") == (Step("deleted"),)
    assert policy.fold(Coverage(I, None), ()) == Coverage(I, None)


@pytest.mark.parametrize(
    ("kind", "outcome"), [("failed", "fetched"), ("added", "gone"), ("x", "y")]
)
def test_an_unknown_kind_or_outcome_is_refused(kind: str, outcome: str) -> None:
    with pytest.raises(InvalidTransition):
        policy.observation_steps(kind, outcome, "code")


def test_may_lag_needs_a_reported_revision_that_differs() -> None:
    assert policy.may_lag("r2", "r1") is True
    assert policy.may_lag("r1", "r1") is False
    assert policy.may_lag(None, "r1") is False
