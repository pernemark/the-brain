"""The pure permission rule (M03-2 criteria 1, 2 and 8; amendments M02-8 1 and M02-9 2, 3).

Every branch is invisible with its own reason; only the case where all conditions hold is visible.
Synthetic principals only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from brain.config import MAX_PERMISSION_FRESHNESS_SECONDS
from brain.core.principals import InvalidPrincipal, Principal, Subject, parse_principal
from brain.permissions.permission_policy import (
    MAX_WINDOW_SECONDS,
    AssetFacts,
    Decision,
    Freshness,
    decide,
    remaining,
)
from brain.permissions.scope_policy import EffectiveScope
from tests.permissions.support import DAY, FRESHNESS, NOW, facts, scope, service, user

SRC = uuid4()
OTHER = uuid4()
ALICE = user("alice", "github:team/x")


def run(
    f: AssetFacts,
    subject: Subject = ALICE,
    in_scope: EffectiveScope | None = None,
    now: datetime = NOW,
    freshness: Freshness = FRESHNESS,
) -> Decision:
    return decide(subject, in_scope or scope(SRC), f, now, freshness=freshness)


CASES: list[tuple[str, AssetFacts, str]] = [
    ("granted by a held principal", facts(SRC), "visible"),
    ("granted by public", facts(SRC, principals=["public"]), "visible"),
    ("deleted with a public grant", facts(SRC, principals=["public"], deleted=True), "deleted"),
    ("tombstone", facts(SRC, status=None, deleted=True), "deleted"),
    ("no current evidence", facts(SRC, status=None), "no_evidence"),
    (
        "status unknown, public",
        facts(SRC, status="unknown", principals=["public"]),
        "evidence_unknown",
    ),
    ("status error", facts(SRC, status="error", principals=[]), "evidence_unknown"),
    ("status not in the schema", facts(SRC, status="KNOWN"), "evidence_unknown"),
    ("principals missing", facts(SRC, principals=None), "evidence_unknown"),
    (
        "malformed stored principal",
        facts(SRC, principals=["github:team/x", "PUBLIC"]),
        "evidence_unknown",
    ),
    ("read_at in the future", facts(SRC, age=timedelta(seconds=-1)), "evidence_unknown"),
    ("stale", facts(SRC, age=timedelta(days=2)), "evidence_stale"),
    ("stale public", facts(SRC, principals=["public"], age=timedelta(days=2)), "evidence_stale"),
    ("source outside scope, public", facts(OTHER, principals=["public"]), "out_of_scope"),
    ("source disabled, public", facts(SRC, principals=["public"], enabled=False), "out_of_scope"),
    ("no principal in common", facts(SRC, principals=["github:team/y"]), "no_grant"),
    ("known, empty principals", facts(SRC, principals=[]), "no_grant"),
]


@pytest.mark.parametrize(("label", "case", "reason"), CASES, ids=[c[0] for c in CASES])
def test_rule_table(label: str, case: AssetFacts, reason: str) -> None:
    del label
    assert run(case) == Decision(reason == "visible", reason)  # type: ignore[arg-type]


def test_only_visible_has_visible_true() -> None:
    for _, case, _ in CASES:
        decision = run(case)
        assert decision.visible is (decision.reason == "visible")


def test_the_first_failing_condition_gives_the_reason() -> None:
    every_failure = facts(OTHER, status="unknown", principals=[], deleted=True, enabled=False)
    assert run(every_failure).reason == "deleted"
    assert run(facts(OTHER, status="unknown", principals=[])).reason == "evidence_unknown"
    assert run(facts(OTHER, age=timedelta(days=3))).reason == "evidence_stale"
    assert run(facts(OTHER, principals=["github:team/y"])).reason == "out_of_scope"


def test_empty_scope_shows_nothing_even_public() -> None:
    assert run(facts(SRC, principals=["public"]), in_scope=scope()).reason == "out_of_scope"


# --- criterion 2: freshness boundaries -----------------------------------------------------------


@pytest.mark.parametrize(
    ("offset", "reason"),
    [(-1, "visible"), (0, "evidence_stale"), (1, "evidence_stale")],
    ids=["window-1s", "exactly", "window+1s"],
)
def test_freshness_boundary(offset: int, reason: str) -> None:
    case = facts(SRC, age=timedelta(seconds=DAY + offset))
    assert run(case).reason == reason


@pytest.mark.parametrize(
    ("offset", "reason"), [(-1, "visible"), (0, "evidence_stale"), (1, "evidence_stale")]
)
def test_override_boundary(offset: int, reason: str) -> None:
    fresh = Freshness(DAY, {"wiki": 60})
    case = facts(SRC, connector_type="wiki", age=timedelta(seconds=60 + offset))
    assert run(case, freshness=fresh).reason == reason
    # Another type keeps the default window.
    other = facts(SRC, connector_type="fake", age=timedelta(seconds=60 + offset))
    assert run(other, freshness=fresh).reason == "visible"


def test_override_zero_is_stale_at_once() -> None:
    fresh = Freshness(DAY, {"fake": 0})
    assert run(facts(SRC, age=timedelta(0)), freshness=fresh).reason == "evidence_stale"
    assert (
        run(facts(SRC, age=timedelta(microseconds=1)), freshness=fresh).reason == "evidence_stale"
    )


def test_read_at_now_is_fresh_and_a_microsecond_ahead_is_unknown() -> None:
    assert run(facts(SRC, age=timedelta(0))).reason == "visible"
    assert run(facts(SRC, age=timedelta(microseconds=-1))).reason == "evidence_unknown"


def test_time_zones_do_not_shift_the_window() -> None:
    plus_two = timezone(timedelta(hours=2))
    read_at = (NOW - timedelta(seconds=DAY - 1)).astimezone(plus_two)
    assert run(facts(SRC, read_at=read_at)).reason == "visible"
    read_at = (NOW - timedelta(seconds=DAY)).astimezone(plus_two)
    assert run(facts(SRC, read_at=read_at)).reason == "evidence_stale"
    # `now` in another zone: same instant, same answer.
    assert run(facts(SRC, read_at=read_at), now=NOW.astimezone(plus_two)).reason == "evidence_stale"


def test_naive_times_fail_closed() -> None:
    naive = NOW.replace(tzinfo=None)
    assert run(facts(SRC, read_at=naive - timedelta(minutes=1))).reason == "evidence_unknown"
    assert run(facts(SRC), now=naive).reason == "evidence_unknown"


def test_remaining_freshness() -> None:
    case = facts(SRC, age=timedelta(hours=1))
    assert remaining(case, NOW, FRESHNESS) == timedelta(hours=23)
    assert remaining(facts(SRC, status=None), NOW, FRESHNESS) == timedelta(0)


@pytest.mark.parametrize("bad", [-1, 1.5, True, "60"])
def test_freshness_refuses_invalid_windows(bad: object) -> None:
    with pytest.raises(ValueError, match=WINDOW_TEXT):
        Freshness(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=WINDOW_TEXT):
        Freshness(DAY, {"fake": bad})  # type: ignore[dict-item]


# --- amendment M02-10 4: the bounds of a window and the end of the datetime range ---------------

WINDOW_TEXT = "^freshness windows are whole seconds from 0 to 366 days$"
LAST = datetime.max.replace(tzinfo=UTC)


@pytest.mark.parametrize("bad", [367 * DAY, 366 * DAY + 1, -1, 10**18, 2**63])
def test_freshness_refuses_windows_outside_0_to_366_days(bad: int) -> None:
    with pytest.raises(ValueError, match=WINDOW_TEXT):
        Freshness(bad)
    with pytest.raises(ValueError, match=WINDOW_TEXT):
        Freshness(DAY, {"fake": bad})


def test_freshness_accepts_the_bounds_settings_enforce() -> None:
    assert MAX_WINDOW_SECONDS == MAX_PERMISSION_FRESHNESS_SECONDS == 366 * DAY
    assert Freshness(366 * DAY, {"fake": 0}).window("other") == timedelta(days=366)


def test_read_at_at_the_end_of_the_range_is_unknown_and_never_raises() -> None:
    case = facts(SRC, read_at=LAST - timedelta(microseconds=1))
    assert run(case).reason == "evidence_unknown"
    assert run(case, now=datetime.now(UTC)).reason == "evidence_unknown"
    assert remaining(case, NOW, FRESHNESS) == timedelta(0)
    assert remaining(case, NOW, Freshness(366 * DAY)) == timedelta(0)


def test_a_read_at_after_now_has_no_remaining_freshness() -> None:
    ahead = facts(SRC, read_at=NOW + timedelta(hours=1))
    assert remaining(ahead, NOW, FRESHNESS) == timedelta(0)
    assert run(ahead).reason == "evidence_unknown"


def test_now_at_the_end_of_the_range_never_raises() -> None:
    now = LAST - timedelta(microseconds=1)
    case = facts(SRC, read_at=now - timedelta(seconds=1))
    # read_at + window cannot be computed: no remaining freshness, so stale, never an error.
    assert remaining(case, now, Freshness(366 * DAY)) == timedelta(0)
    assert run(case, now=now, freshness=Freshness(366 * DAY)).reason == "evidence_stale"
    assert run(case, now=now).reason == "evidence_stale"


def test_freshness_overrides_cannot_be_changed_afterwards() -> None:
    overrides = {"fake": 10}
    fresh = Freshness(DAY, overrides)
    overrides["fake"] = DAY * 10
    assert fresh.window("fake") == timedelta(seconds=10)
    with pytest.raises(TypeError):
        fresh.overrides["fake"] = 1  # type: ignore[index]


# --- criterion 8 and amendments: look-alike principals ---------------------------------------


@pytest.mark.parametrize(
    "stored",
    [
        "github:team/X",  # case
        "github:team/\uff58",  # fullwidth x, a compatibility form the grammar accepts as another id
        "github:team/x\u0301",  # x with a combining acute, NFC already, another id
        "github:team/xx",
        "github:group/x",  # another kind
        "gitlab:team/x",  # another namespace
    ],
)
def test_look_alike_principal_gives_no_grant(stored: str) -> None:
    parse_principal(stored)  # each is a storable, different id
    assert run(facts(SRC, principals=[stored])).reason == "no_grant"


@pytest.mark.parametrize(
    "value",
    ["github:team/x ", "github:team/x\u200b", "github:team/e\u0301"],
    ids=["trailing-space", "zero-width-space", "nfd"],
)
def test_values_the_grammar_refuses_are_evidence_unknown_if_ever_read(value: str) -> None:
    # These cannot be stored (write-path test in test_write_path.py); if such a row were read
    # anyway, the rule fails closed instead of comparing it.
    with pytest.raises(InvalidPrincipal):
        parse_principal(value)
    subject = user("alice", "github:team/x", "github:team/\u00e9")
    assert run(facts(SRC, principals=[value]), subject=subject).reason == "evidence_unknown"


def test_public_lookalikes_never_grant() -> None:
    for value in ("PUBLIC", "Public", " public", "public ", "publi\u0441"):
        assert run(facts(SRC, principals=[value])).reason == "evidence_unknown"


def test_own_platform_principal_grants_only_its_owner() -> None:
    svc = service("indexer")
    case = facts(SRC, principals=["service:name/indexer"])
    assert run(case, subject=svc).reason == "visible"
    assert run(case, subject=service("indexer2")).reason == "no_grant"
    assert run(case, subject=user("indexer")).reason == "no_grant"
    mine = facts(SRC, principals=["user:id/alice"])
    assert run(mine, subject=user("alice", "github:team/z")).reason == "visible"
    assert run(mine, subject=user("alice2", "github:team/z")).reason == "no_grant"


def test_wrong_types_fail_closed() -> None:
    good = facts(SRC)
    assert decide(ALICE, scope(SRC), "facts", NOW, freshness=FRESHNESS).visible is False  # type: ignore[arg-type]
    assert decide("alice", scope(SRC), good, NOW, freshness=FRESHNESS).reason == "no_grant"  # type: ignore[arg-type]
    assert decide(ALICE, {SRC}, good, NOW, freshness=FRESHNESS).reason == "out_of_scope"  # type: ignore[arg-type]
    assert decide(ALICE, scope(SRC), good, NOW, freshness=DAY).reason == "evidence_stale"  # type: ignore[arg-type]
    listed = AssetFacts(**{**good.__dict__, "principals": ["github:team/x"]})
    assert run(listed).reason == "evidence_unknown"
    not_bool = AssetFacts(**{**good.__dict__, "deleted": 0})
    assert run(not_bool).reason == "deleted"
    enabled_int = AssetFacts(**{**good.__dict__, "source_enabled": 1})
    assert run(enabled_int).reason == "out_of_scope"


def test_repr_hides_principals() -> None:
    assert "team" not in repr(facts(SRC))


def test_held_principal_compared_on_value_only() -> None:
    assert Principal("github:team/x") == parse_principal("github:team/x")
    utc_now = datetime.now(UTC)
    case = facts(SRC, now=utc_now)
    assert decide(ALICE, scope(SRC), case, utc_now, freshness=FRESHNESS).visible
