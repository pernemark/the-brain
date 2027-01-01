"""The index, the purge and the bucket on the page (``docs/work/M13-33.md`` decisions 3 and 4,
criterion 4): what a person reads before he confirms what cannot be taken back, what became of
each, and that the page has words for everything that the two performers can give."""

from __future__ import annotations

from typing import Any

import pytest

from brain.core import operator_request_steps_policy as steps
from brain.operations import purge, runner_steps
from brain.worker import request_steps
from tests.console import request_contract as contract
from tests.console.fake_requests import Asked, RequestConsole, result
from tests.console.page import Page
from tests.console.request_page.reader import Reader

COUNTED_AT = "2026-12-22T09:30:00Z"  # five hours before the "now" of the fake
LONG_AGO = "2026-12-21T14:00:00Z"  # more than 24 hours before it
MONTH = 30 * 86_400
PURGE: dict[str, Any] = {"action": "purge"}
REBUILD: dict[str, Any] = {
    "action": "rebuild_index",
    "lock_wait_seconds": 600,
    "grace_seconds": None,
}
MANY = "however many they are."
DUE = {"removed": 3, "retired": 0, "deleted": 41}
COUNTS = {
    "objects": 900,
    "rows": 901,
    "adopted": 2,
    "lost_results": 1,
    "lost_sources": 0,
    "lost_unused": 0,
    "foreign": 0,
}
CHECKED = {"counts": COUNTS, "refused": ["too_many_missing"]}
TOTALS = {
    "indexes": 1,
    "removed": 3,
    "retired": 0,
    "deleted": 41,
    "collections": 2,
    "relationships": 5,
    "repositories": 0,
    "waiting": 1,
    "mirrors": 0,
    "records": 44,
    "blobs": 12,
}
STOPPED = {"step": "blobs", "state": "failed", "error_type": "SyntheticError", "source_id": None}
REPORTS: dict[str, dict[str, Any]] = {
    "reindex": {"job_id": "00000000-0000-4000-8000-000000000001"},
    "check_index": {
        "state": "pending",
        "index": "synthetic-index",
        "documents": 0,
        "indexed": 0,
        "pending": 7,
    },
    "rebuild_index": {
        "index": "synthetic-index",
        "replaced": 1,
        "sources": 2,
        "items": 30,
        "documents": 31,
        "catch_up_failed": 0,
    },
    "count_purge": {"window_seconds": MONTH, "due": DUE},
    "purge": {"window_seconds": MONTH, "totals": TOTALS, "stopped": [STOPPED], "stopped_more": 0},
    "check_content_store": CHECKED,
    "repair_content_store": {"counts": COUNTS, "refused": []},
    "count_revisions": {
        "source": "00000000-0000-4000-8000-000000000002",
        "item": "synthetic-item",
        "revisions": [
            {
                "id": "00000000-0000-4000-8000-000000000003",
                "source_revision": "synthetic-revision",
                "fetched_at": "2026-12-01T08:15:00.000000Z",
                "size": 120,
                "shared": 2,
                "state": "fetched",
            }
        ],
        "more": 0,
        "digest": "a" * 64,
    },
    "remove_revisions": {
        "source": "00000000-0000-4000-8000-000000000002",
        "item": "synthetic-item",
        "removed": ["00000000-0000-4000-8000-000000000003"],
        "unfinished": [],
        "held_elsewhere": 2,
        "waits_until": None,
        "waits_for": "extract",
    },
}
REVISIONS = {
    key: REPORTS["count_revisions"]["source" if key == "source" else key]
    for key in ("source", "item")
}
REMOVE: dict[str, Any] = {
    "action": "remove_revisions",
    **REVISIONS,
    "revisions": None,
    "expected_digest": "a" * 64,
}
WORDS = {
    "reindex": ["The job that does it00000000-0000-4000-8000-000000000001"],
    "check_index": [
        "What was foundSome of what is stored is not in the index yet",
        "Still to be indexed7",
    ],
    "rebuild_index": ["Older indexes replaced1", "Entries31"],
    "count_purge": ["Retention window30 days", "Items of removed sources3", "Deleted items41"],
    "purge": [
        "Retention window30 days",
        "Stored copies in the bucket12",
        "Steps that did not finishblobs failed SyntheticError",
    ],
    "check_content_store": ["Objects without a record2", "RefusedToo much is missing"],
    "repair_content_store": ["Records in the database901", "RefusedNothing"],
    "count_revisions": ["Stored, fetched 2026-12-01 08:15 UTC. 120 bytes.", "More revisions"],
    "remove_revisions": ["stay readable2", "has to run this job to its endextract"],
}


def repair(missing: bool, unknown: bool) -> dict[str, Any]:
    return {"action": "repair_content_store", "allow_missing": missing, "allow_unknown": unknown}


def asks(fake: RequestConsole, step: dict[str, Any], proposed: Any, **more: Any) -> Asked:
    fake.asked.clear()
    return fake.ask(None, steps=[step], shown={"proposed": proposed}, **more)


def count(window: int = MONTH, at: str = COUNTED_AT) -> dict[str, Any]:
    return {"finished_at": at, "report": {"window_seconds": window, "due": DUE}}


@pytest.mark.parametrize("own", [MONTH, 7 * 86_400, None])
def test_a_purge_shows_the_window_of_the_count(
    own: int | None, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    text = reader.request(asks(fake, PURGE, {"window_seconds": own, "last_count": count()}))
    assert "longer ago than 30 days. This cannot be undone." in text
    assert "7 days" not in text
    counted = reader.section("What the last count found")
    assert "Counted at 2026-12-22 09:30 UTC." in counted
    assert "Items of removed sources3Items of retired collections0Deleted items41" in counted
    other = (
        "This console has another retention window than the process that deletes: 30 days. Look "
        "at the deployment's settings."
    )
    assert (other in counted) is (own != MONTH)


def test_a_purge_that_nobody_has_counted(reader: Reader, page: Page, fake: RequestConsole) -> None:
    proposed = {"window_seconds": MONTH, "last_count": None}
    text = reader.request(asks(fake, PURGE, proposed, why_not="not_counted"))
    assert (
        "Nobody has counted in the last 24 hours what this would remove. Ask for a count " in text
    )
    assert "longer ago than the retention window." in text
    assert "Nobody has counted what this would remove." in text
    assert "another retention window" not in text
    assert not page.exists(".not-understood")


@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("unknown", [False, True])
def test_each_pair_of_options_of_a_repair(
    missing: bool, unknown: bool, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    reader.request(asks(fake, repair(missing, unknown), {"last_check": None}))
    text = reader.section("What is asked for")
    assert (f"Delete the records of missing objects, {MANY}" in text) is missing
    assert ("Change nothing when too many are missing." in text) is not missing
    assert (f"Take in unknown objects, {MANY} The next purge deletes for good" in text) is unknown
    assert ("Change nothing when too many are unknown." in text) is not unknown
    assert "What the next purge deletes cannot be brought back." in text
    strong = page.texts("ol.steps strong")
    assert strong == ["however many"] * (missing + unknown)
    assert "Nobody has checked the bucket." in reader.section("What the last check found")


@pytest.mark.parametrize("at", [COUNTED_AT, LONG_AGO])
def test_the_last_check_of_a_repair(
    at: str, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    last = {"finished_at": at, "report": CHECKED}
    reader.request(asks(fake, repair(False, False), {"last_check": last}))
    checked = reader.section("What the last check found")
    assert "Objects in the bucket900" in checked
    assert "RefusedToo much is missing" in checked
    assert ("This is old." in checked) is (at == LONG_AGO)


def test_a_rebuild(reader: Reader, page: Page, fake: RequestConsole) -> None:
    text = reader.request(asks(fake, REBUILD, None))
    assert (
        "This can take hours; when the deployment uses an embedding service, every text is "
        "embedded again. The search goes on with the old index; what is new or changed is not "
        "found until it ends. It waits at most 10 minutes for index jobs that are running, and "
        "keeps the old index for four search time-outs of this deployment after the switch." in text
    )
    text = reader.request(asks(fake, {**REBUILD, "grace_seconds": 90}, None))
    assert "keeps the old index for 90 seconds after the switch." in text


@pytest.mark.parametrize("action", sorted(WORDS))
def test_each_report(action: str, reader: Reader, page: Page, fake: RequestConsole) -> None:
    step = {
        "rebuild_index": REBUILD,
        "repair_content_store": repair(False, False),
        "count_revisions": {"action": action, **REVISIONS},
        "remove_revisions": REMOVE,
    }.get(action, {"action": action})
    assert not contract.job_report_problems(action, REPORTS[action])
    fake.asked.clear()
    asked = fake.ask(None, steps=[step]).moved("done")
    asked.result = result((action, "done", None))
    asked.result["steps"][0]["report"] = REPORTS[action]
    reader.request(asked)
    text = reader.section("State")
    for words in WORDS[action]:
        assert words in text, words
    assert not page.exists(".not-understood")
    assert "This page does not know" not in text


def test_a_key_of_a_report_that_the_page_does_not_know(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    fake.outside = True
    asked = fake.ask(None, steps=[{"action": "count_purge"}]).moved("done")
    asked.result = result(("count_purge", "done", None))
    asked.result["steps"][0]["report"] = {**REPORTS["count_purge"], "later": 1}
    reader.request(asked)
    assert "This page does not know this part of a report: later: 1" in reader.section("State")
    assert page.exists(".not-understood")


def test_a_count_with_a_key_that_the_page_does_not_know(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """What a person reads is not whole: nobody confirms it here."""
    fake.outside = True
    last = count()
    last["report"] = {**last["report"], "later": 1}
    reader.request(asks(fake, PURGE, {"window_seconds": MONTH, "last_count": last}))
    assert page.exists(".not-understood")


def listed(digest: str = "a" * 64) -> dict[str, Any]:
    return {
        "source_name": "wiki",
        "revisions": {key: value for key, value in REMOVE.items() if key != "action"},
        "last_count": {
            "finished_at": COUNTED_AT,
            "report": {**REPORTS["count_revisions"], "digest": digest},
        },
    }


def test_what_a_person_reads_before_a_removal_of_revisions(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    text = reader.request(asks(fake, REMOVE, listed()))
    assert "This cannot be undone." in text
    part = reader.section("What would be removed")
    for words in ("Source: wiki", "Item: synthetic-item", "Revisions: 1.", "same bytes: 2."):
        assert words in part, words
    assert "fetched 2026-12-01 08:15 UTC." in part
    assert "removing the copy is no cure" in part
    assert "fetched and stored as new" in part
    assert not page.exists(".not-understood")


def test_a_removal_whose_count_is_of_another_list(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    reader.request(asks(fake, REMOVE, listed("b" * 64), why_not="not_counted"))
    assert "Nobody has counted this list" in reader.section("What would be removed")


STOP = {
    "purge": (PURGE, "What was deleted by then cannot be brought back."),
    "repair_content_store": (repair(True, False), "What was changed by then stays changed."),
}


@pytest.mark.parametrize("action", sorted(STOP))
def test_how_to_stop_what_the_runner_does(
    action: str, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    step, rest = STOP[action]
    for state in ("queued", "running"):
        fake.asked.clear()
        reader.request(fake.ask(None, steps=[step]).moved(state, "operator-two"))
        assert (
            f"To stop it: Stop the process 'request-runner'. {rest} Disable the operator that "
            "confirmed it (operator-two)" in reader.section("State")
        )


def test_how_to_stop_a_rebuild(reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.asked.clear()
    reader.request(fake.ask(None, steps=[REBUILD]).moved("running", "operator-two"))
    text = reader.section("State")
    assert "To stop it: Disable the operator that confirmed it" in text
    assert "The search goes on with the index that is in use." in text
    assert "request-runner" not in text


# --- the page and the two performers --------------------------------------------------------------

TABLES = """
(async () => { const { ACTIONS } = await import('./static/request_actions.js');
  const { REPORTS } = await import('./static/request_job_parts.js');
  const shape = table => Object.fromEntries(Object.entries(table).map(([key, value]) =>
    [key, Array.isArray(value) ? null : shape(value)]));
  return { by: Object.fromEntries([...ACTIONS].map(([name, entry]) => [name, entry.by])),
    reports: shape(REPORTS) }; })()
"""


def _keys(of: dict[str, Any]) -> dict[str, Any]:
    return {key: _keys(value) if isinstance(value, dict) else None for key, value in of.items()}


def test_the_page_has_what_the_two_performers_give(reader: Reader, page: Page) -> None:
    found = page.js(TABLES)
    for by, actions in (("worker", request_steps.ACTIONS), ("runner", runner_steps.ACTIONS)):
        assert {name for name, each in found["by"].items() if each == by} == set(actions), by
    # The contract's reports are what the server's tests hold the performers' reports to.
    assert found["reports"] == _keys(contract.JOB_REPORTS)
    assert set(found["reports"]) == set(request_steps.ACTIONS) | set(runner_steps.ACTIONS)
    codes = set(page.js("(async () => [...(await import('./static/request_text.js'))"
                        ".CODES.keys()])()"))  # fmt: skip
    given = {
        request_steps.REMOVED, request_steps.SOURCE_OFF, request_steps.BUSY,
        request_steps.INCOMPLETE, runner_steps.NOT_COUNTED, runner_steps.WINDOW_CHANGED,
        runner_steps.REFUSED, runner_steps.INCOMPLETE, *purge.CODES.values(),
        steps.INVALID, steps.NOT_CONFIRMED, steps.NOT_ALLOWED, steps.UNAVAILABLE, steps.STOPPED,
        steps.ERROR,
    }  # fmt: skip
    assert given <= codes
    assert codes == set(contract.FAILED_CODES)
