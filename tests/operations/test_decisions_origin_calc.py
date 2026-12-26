"""Which word a saved file of decisions gets, and the form of ``made`` in the file
(``docs/work/M12-97.md`` decisions 1 and 2, criteria 1, 5 and 6). Pure. Each row of the work file's
table is here; ``scripts/dev/smoke-decisions-origin.sh`` makes the ones that need servers of their
own, and ``test_decisions_origin.py`` the others.

Mutations, each alone, each red: a missing value taken as equal, or as different; recovery that the
server did not say taken as none; the start not compared, for a file made in recovery too, or the
time of the file compared with it; recovery not looked at, or before the same server; a higher
timeline taken as another database; the table's file not looked at, or taken as another database.
"""

from __future__ import annotations

import json
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from brain.operations import decisions_origin_calc as origin
from brain.operations.decisions_calc import Decisions
from brain.operations.decisions_file_calc import NotSaved, parse, text_of
from brain.operations.decisions_origin_calc import Made, row, word

COUNTS, NOTHING, REPLICA, UNSURE = (
    origin.MAY_COUNT,
    origin.SHOWS_NOTHING,
    origin.A_REPLICA,
    origin.CANNOT_TELL,
)
START = datetime(2026, 1, 5, 3, 0, tzinfo=UTC)
AT = START + timedelta(days=1)
OTHER_START = AT + timedelta(hours=1)

OLD = Made(AT, "7523454779285663783", 1, 16384, 16400, 16400, False, START)
"""The database that is lost, before the event. What came back is built from it."""
PROMOTED = replace(OLD, timeline=2, started=START + timedelta(hours=1))
FOLLOWS = replace(OLD, timeline=None, in_recovery=True, started=OTHER_START)


@pytest.mark.parametrize(
    ("came_back", "of_the_old", "of_itself"),
    [
        pytest.param(PROMOTED, COUNTS, NOTHING, id="a replica, promoted"),
        pytest.param(replace(OLD, timeline=3, started=OTHER_START), COUNTS, NOTHING, id="a time"),
        pytest.param(
            Made(AT, "7523454779285663999", 1, 16384, 16400, 16400, False, OTHER_START),
            *(COUNTS, NOTHING),
            id="a dump, into a new server",
        ),
        pytest.param(
            replace(OLD, database=17000, table=17010, table_file=17010),
            *(COUNTS, NOTHING),
            id="a dump, into a new database of the same server",
        ),
        pytest.param(
            replace(OLD, table=17010, table_file=17010),
            *(COUNTS, NOTHING),
            id="a dump, into the same database with --clean",
        ),
        pytest.param(
            replace(OLD, table_file=17010),
            *(UNSURE, NOTHING),
            id="the data alone, after a TRUNCATE",
        ),
        pytest.param(OLD, NOTHING, NOTHING, id="the data alone, after a DELETE: nothing differs"),
        pytest.param(
            replace(OLD, started=OTHER_START),
            *(UNSURE, NOTHING),
            id="a copy of the volume",
        ),
        pytest.param(
            replace(OLD, started=AT - timedelta(minutes=1)),
            *(UNSURE, NOTHING),
            id="a copy of the volume that was started before the file was made",
        ),
        pytest.param(FOLLOWS, UNSURE, NOTHING, id="the old server, back as a standby"),
        pytest.param(
            replace(OLD, timeline=3, started=OTHER_START),
            *(COUNTS, NOTHING),
            id="that one, promoted later",
        ),
    ],
)
def test_each_row_of_the_table(came_back: Made, of_the_old: str, of_itself: str) -> None:
    """The file of the old database, and one that was made after the event."""
    assert word(OLD, came_back) == of_the_old
    for later in (timedelta(0), timedelta(days=400), timedelta(days=-400)):  # clocks differ
        assert word(replace(came_back, at=AT + later), came_back) == of_itself
        assert word(replace(OLD, at=AT + later), came_back) == of_the_old
    again = replace(came_back, started=OTHER_START + timedelta(days=1))
    assert word(OLD, again) == (UNSURE if of_the_old == NOTHING else of_the_old)
    assert word(came_back, again) == (REPLICA if came_back.in_recovery else UNSURE)


@pytest.mark.parametrize(
    ("file", "now", "found"),
    [
        pytest.param(None, OLD, UNSURE, id="a file of an older release"),
        pytest.param(FOLLOWS, PROMOTED, REPLICA, id="made on another replica"),
        pytest.param(
            replace(FOLLOWS, started=PROMOTED.started),
            *(PROMOTED, NOTHING),
            id="made on the replica that took over, before that",
        ),
        pytest.param(
            replace(FOLLOWS, started=PROMOTED.started, table_file=1),
            *(PROMOTED, REPLICA),
            id="and the table was written anew since",
        ),
        pytest.param(
            replace(FOLLOWS, started=None), replace(PROMOTED, started=None), REPLICA, id="no start"
        ),
        pytest.param(
            replace(FOLLOWS, identifier="1"), PROMOTED, REPLICA, id="a replica of another server"
        ),
        pytest.param(PROMOTED, OLD, UNSURE, id="a higher timeline"),
        pytest.param(replace(OLD, timeline=2), OLD, UNSURE, id="that, with the same start"),
        pytest.param(PROMOTED, replace(PROMOTED, timeline=3), COUNTS, id="between two events"),
        pytest.param(
            replace(OLD, table_file=1), replace(OLD, timeline=2), COUNTS, id="timeline and file"
        ),
        pytest.param(
            replace(OLD, timeline=None, identifier="1"),
            *(OLD, COUNTS),
            id="another server, without the timeline",
        ),
        pytest.param(
            replace(OLD, timeline=None, in_recovery=None, identifier="1"),
            *(OLD, UNSURE),
            id="another server, or a replica of it: it did not say",
        ),
        pytest.param(
            replace(OLD, identifier=None),
            PROMOTED,
            COUNTS,
            id="a lower timeline, without the server",
        ),
        pytest.param(Made(AT), Made(AT), UNSURE, id="nothing is known of either"),
    ],
)
def test_the_other_cases(file: Made | None, now: Made, found: str) -> None:
    assert word(file, now) == found


@pytest.mark.parametrize("missing", [each.name for each in fields(Made) if each.name != "at"])
def test_a_value_that_is_missing_is_neither_the_same_nor_another(missing: str) -> None:
    absent: dict[str, Any] = {missing: None}
    if missing == "in_recovery":
        absent["timeline"] = None
    lacks = replace(OLD, **absent)
    for file, now in ((lacks, OLD), (OLD, lacks), (lacks, lacks)):
        assert word(file, now) == UNSURE


def test_the_line_says_when_the_file_was_made_in_utc() -> None:
    east = replace(OLD, at=AT.astimezone(timezone(timedelta(hours=5))))
    assert row(east, PROMOTED) == {
        "file": COUNTS,
        "made": "2026-01-06T03:00:00Z",
        "means": origin.MEANS[COUNTS],
    }
    assert row(None, OLD) == {"file": UNSURE, "made": None, "means": origin.MEANS[UNSURE]}
    assert "a copy for tests" in origin.MEANS[COUNTS]


# --- the file -------------------------------------------------------------------------------------


def of(made: Made | None) -> dict[str, Any]:
    found = json.loads(text_of(Decisions(made=made)))
    assert isinstance(found, dict)
    return found


@pytest.mark.parametrize(
    "made",
    [
        *(OLD, PROMOTED, FOLLOWS, Made(AT)),
        replace(OLD, identifier="-9223372036854775808", table_file=2**32 - 1),
        replace(OLD, at=AT + timedelta(microseconds=1), started=START.replace(year=1)),
        replace(OLD, at=AT.astimezone(timezone(timedelta(hours=-8)))),
    ],
)
def test_the_file_gives_back_where_it_was_made(made: Made) -> None:
    text = text_of(Decisions(made=made))
    assert parse(text.encode()).made == made
    assert '"server_started_at": "20' in text or made.started != START


def test_a_file_without_it_is_read_as_before() -> None:
    assert "made" not in of(None)
    assert parse(text_of(Decisions()).encode()).made is None


LONG = "7" * 1024 * 1024


@pytest.mark.parametrize(
    ("key", "values"),
    [
        ("at", [None, "", "yesterday", "2026-01-06", "2026-01-06T03:00:00", 1, True, LONG]),
        ("at", ["2026-01-06T03:00:00Z", "2026-01-06T05:00:00+02:00", "2026-02-30T03:00:00+00:00"]),
        ("at", ["0001-01-01T00:00:00+23:00", "9999-12-31T23:59:59-23:00", ["2026"], {}]),
        ("server_started_at", ["", "infinity", "2026-01-06", 0, False, LONG]),
        ("system_identifier", ["", "0", "07", "1 ", "1\n", "\u0661", "-", "1e3", 1, True, LONG]),
        ("timeline", [0, -1, 2**32, 1.0, "1", True, LONG, [], 10**4000]),
        ("database_oid", [0, -1, 2**32, 1.0, "1", True]),
        ("sources_oid", [0, -1, 2**32, 1.5, "1", False]),
        ("sources_file", [0, -1, 2**32, "", True]),
        ("in_recovery", [0, 1, "false", "", [], True]),  # in recovery there is no timeline
        ("more", [None, 1]),
    ],
)
def test_a_wrong_value_is_no_file_and_the_error_says_nothing_of_it(
    key: str, values: list[Any]
) -> None:
    for value in values:
        payload = of(OLD)
        payload["made"][key] = value
        refused(json.dumps(payload))


@pytest.mark.parametrize("made", [None, [], {}, "1", True, 1, [of(OLD)["made"]]])
def test_made_is_a_table_with_every_key(made: Any) -> None:
    refused(json.dumps({**of(OLD), "made": made}))
    for key in of(OLD)["made"]:
        payload = of(OLD)
        del payload["made"][key]
        refused(json.dumps(payload))


def test_a_timeline_needs_a_server_that_said_it_does_not_follow() -> None:
    payload = of(OLD)
    payload["made"]["in_recovery"] = None
    refused(json.dumps(payload))


def refused(text: str) -> None:
    with pytest.raises(NotSaved) as caught:
        parse(text.encode())
    assert str(caught.value) == "not a file of `decisions save`"
    assert caught.value.__context__ is None
