"""The sentences of the actions, the states, the codes and the outcomes, how a request is stopped,
and what a client means that was switched off (criterion 5 and amendment 4).

The tables here have the names of the contract: one that is added there without a sentence is red.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from tests.console import request_contract as contract
from tests.console.fake import Row
from tests.console.fake_requests import (
    APPROVE,
    CREDENTIALS,
    ENABLE,
    SET_UP,
    TEST,
    RequestConsole,
    result,
)
from tests.console.page import Page
from tests.console.request_page.reader import Reader
from tests.console.stub import Stub

TABLES = """
(async () => { const text = await import('./static/request_text.js');
  const { ACTIONS } = await import('./static/request_actions.js');
  const keys = (map) => [...map.keys()];
  return { states: keys(text.STATES), codes: keys(text.CODES), why: keys(text.WHY_NOT),
    outcomes: keys(text.OUTCOMES), since: keys(text.SINCE), actions: keys(ACTIONS),
    keys: Object.fromEntries([...ACTIONS].map(([name, entry]) => [name, Object.keys(entry.keys)])),
    unstopped: keys(ACTIONS).filter(name => ACTIONS.get(name).stop === null),
    missing: keys(ACTIONS).filter(name => { const e = ACTIONS.get(name);
      return e.stop === undefined || !e.name
        || !['console', 'worker', 'runner'].includes(e.by); }) }; })()
"""
SENTENCES = {
    "credentials": "Enter credentialsUse the credentials that you enter below.",
    "approve": "Approve credentialsLet this source use these credentials, and send them to the "
    "addresses below:",
    "test": "Test the connectionConnect once to the addresses below with these credentials, for at "
    "most 2 minutes, and look at up to 5 items. Nothing is stored.",
    "enable": "Switch onSwitch the source on. If it was never read, its first sync starts shortly; "
    "from then on it is read by its schedule. What is read can be found by everybody who may see "
    "it.",
    "edit": "Change settingsChange the settings of the source as shown below.",
    "remove": "Remove a sourceRemove the source. Its content is hidden at once and its stored "
    "credential is deleted. Stored copies stay until the retention purge. The name stays taken. "
    "This cannot be undone.",
    "retire": "Retire a collectionRetire this collection. Its content is hidden at once.",
    "reinstate": "Take a collection backTake this collection back. Its content can be found again. "
    "What the purge has deleted does not come back by it.",
    "operator_add": "Add an operatorAdd an operator identity with this name. From then on it may "
    "act as an operator of this platform. It reads nothing through the read API.",
    "operator_enable": "Allow an operatorAllow this operator identity again. From then on it may "
    "act as an operator of this platform.",
    "operator_disable": "Block an operatorBlock this operator identity. From then on it may do "
    "nothing as an operator.",
    "identity_add": "Add a service identityAdd a service identity, switched off and holding "
    "nothing. It reads nothing until a person switches it on.",
    "identity_enable": "Switch a service identity onSwitch this service identity on. From then "
    "on it reads what it holds below.",
    "identity_set_sources": "Change the sources of a service identityLet this service identity "
    "read the sources below, and no others.",
    "identity_set_principals": "Change the principals of a service identityLet this service "
    "identity act as the principals below, and no others.",
    "reindex": "Index a source againIndex the source anew from what is stored. Nothing is fetched.",
    "check_index": "Check the search indexCompare the search index with what is stored. Nothing is "
    "changed.",
    "rebuild_index": "Build the search index anewBuild the search index anew from what is stored.",
    "count_purge": "Count what the purge would deleteCount what a purge would remove for good now. "
    "Nothing is removed.",
    "purge": "Purge deleted contentRemove for good the stored copies of what was deleted, retired "
    "or removed longer ago than",
    "check_content_store": "Check the content storeCompare the records with the bucket. Nothing is "
    "changed.",
    "ensure_bucket": "Make the bucketMake the bucket of the content store, if it is not there.",
    "repair_content_store": "Repair the content storeCompare the records with the bucket, and "
    "change the records.",
    "count_revisions": "Count earlier revisionsList the earlier revisions of one item of a source. "
    "Nothing is removed.",
    "remove_revisions": "Remove earlier revisionsRemove for good the stored copies of",
}
SERIES = (
    "These steps are done one after the other. The first that does not work ends the request, and "
    "what was done before it stays done."
)
ENDED = (
    "somebody switched off or took away what it was about, or switched off the operator in whose "
    "name it was done."
)
CODES = {
    "changed": "The source's settings were changed after the request.",
    "removed": "The source was removed.",
    "not_ready": "The source was not ready for this step: a credential is missing or not approved.",
    "credential_entry_off": "This deployment takes no credential in the browser.",
    "invalid": "What was asked for does not fit the source.",
    "test_failed": "The connection test did not pass.",
    "changed_since": "The source was switched off or changed after the confirmation.",
    "busy": "Something else of the same kind was at work: a connection test, a purge or a rebuild "
    "of the index. Ask again later.",
    "gave_way": "A person started a connection test or confirmed a request, and that goes first.",
    "not_allowed": "The operator that it was carried out for is not allowed any more.",
    "not_confirmed": "It needs a person, and nobody had confirmed it.",
    "stopped": f"It was stopped before it was done: the server was stopped, or {ENDED}",
    "unavailable": "The server lost the database, the search or the store on the way.",
    "error": "The platform made a mistake while it did this. Its log has the class of the error.",
    "source_off": "The source is switched off.",
    "incomplete": "It was not done to its end. What was done stays done. Ask for it again.",
    "no_window": "No retention window is set, so nothing is removed.",
    "clocks_differ": "The clocks of the platform and its database differ by more than five "
    "minutes. Nothing was done.",
    "refused": "Too much is missing or unknown, and the request did not allow that. Nothing was "
    "changed. Check the settings of the bucket and the database first.",
    "not_counted": "Nobody had counted what this would remove. Nothing was done.",
    "window_changed": "The process that deletes has another retention window now than the one that "
    "was counted with. Nothing was done.",
    "current_revision": "One of the named revisions is the current one. Nothing was removed.",
    "list_changed": "The earlier revisions of the item changed after they were counted. Nothing "
    "was removed. Count again.",
    "too_young": "A stored copy was put less than 24 hours ago. Nothing was removed. Ask again "
    "later.",
    "index_behind": "The search index has not yet taken the current revision. Nothing was removed. "
    "Ask again when it has.",
    "too_many": "More than 100 revisions. Nothing was removed. Name at most 100.",
}
LEFT = (
    "A credential that was entered for it stays stored until it is replaced or the source is "
    "removed."
)
STAYS = "What was done before stays done."


def test_the_tables_have_the_names_of_the_contract(reader: Reader, page: Page) -> None:
    found = page.js(TABLES)
    assert set(found["states"]) == set(contract.STATES)
    assert set(found["codes"]) == set(contract.FAILED_CODES) == set(CODES)
    assert set(found["why"]) == set(contract.WHY_NOT) - {"state"}
    assert set(found["outcomes"]) == set(contract.OUTCOMES)
    assert set(found["since"]) == set(contract.SINCE)
    assert set(found["actions"]) == set(SENTENCES) == set(contract.STEPS)
    for name, keys in found["keys"].items():
        assert set(keys) == set(contract.STEPS[name]), name
    # How it is stopped may be left out only on purpose, and each says who carries it out.
    assert found["unstopped"] == [
        "credentials", "test", "remove", "operator_disable", "reindex", "check_index",
        "rebuild_index", "count_purge", "count_revisions", "check_content_store", "ensure_bucket",
    ]  # fmt: skip
    assert found["missing"] == []


def test_each_action_alone_and_together(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    sets: list[list[Any]] = [[step] for step in SET_UP]
    sets += [list(some) for n in (2, 3, 4) for some in itertools.combinations(SET_UP, n)]
    for steps in sets:
        fake.asked.clear()
        reader.request(fake.ask(steps=steps))
        shown = page.texts("ol.steps > li")
        assert len(shown) == len(steps)
        for step, text in zip(steps, shown, strict=True):
            assert text.startswith(SENTENCES[step["action"]])
        what = reader.section("What is asked for")
        assert (SERIES in what) is (len(steps) > 1)
        assert what.count("Sync schedule") == 1
        assert page.js("getComputedStyle(document.querySelector('ol.steps')).listStyleType") == (
            "decimal"
        )
    names = ["email", "token"]
    fake.asked.clear()
    row = fake.row("issue-tracker")
    row.settings = {**row.settings, "email_ref": "console:email"}
    steps = [{"action": "credentials", "fields": names},
             {"action": "test", "sample": 1, "timeout_seconds": 45}]  # fmt: skip
    text = reader.request(fake.ask(steps=steps))
    assert "Credential: emailCredential: token" in text
    assert "for at most 45 seconds, and look at up to 1 item. Nothing" in text
    row.schedule, row.reconcile_schedule = "17 3 * * 1-5", None
    text = reader.request(fake.ask(steps=[ENABLE]))
    assert "Sync schedule17 3 * * 1-5Reconcile scheduleno schedule" in text


UNSCHEDULED = (
    "Switch onSwitch the source on. It has no sync schedule: it is read only when somebody starts "
    "a sync. What is read can be found by everybody who may see it."
)


@pytest.mark.parametrize(
    ("schedule", "reconcile", "words"),
    [
        ("0 * * * *", "0 2 * * *", SENTENCES["enable"]),
        (None, None, UNSCHEDULED),
        (None, "0 2 * * *", UNSCHEDULED),
    ],
    ids=["a sync schedule", "none", "a reconcile schedule alone"],
)
def test_switch_on_says_what_the_sync_schedule_allows(
    schedule: str | None,
    reconcile: str | None,
    words: str,
    reader: Reader,
    page: Page,
    fake: RequestConsole,
) -> None:
    row = fake.row("issue-tracker")
    row.schedule, row.reconcile_schedule = schedule, reconcile
    for steps in ([ENABLE], SET_UP):
        fake.asked.clear()
        reader.request(fake.ask(steps=steps))
        assert page.texts("ol.steps > li")[-1].startswith(words)


UNKNOWN = (
    "Switch onSwitch the source on. With a sync schedule it is read by that schedule; without one "
    "it is read only when somebody starts a sync. What is read can be found by everybody who may "
    "see it."
)


@pytest.mark.parametrize("schedule", ["0 * * * *", None], ids=["a sync schedule", "none"])
@pytest.mark.parametrize("state", contract.STATES[1:])
def test_switch_on_of_a_request_that_does_not_wait_claims_no_schedule(
    state: str, schedule: str | None, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """The page has no schedule then, whatever the source's is."""
    fake.row("issue-tracker").schedule = schedule
    for steps in ([ENABLE], SET_UP):
        fake.asked.clear()
        asked = fake.ask(steps=steps, failed_code="busy" if state == "failed" else None)
        if state in ("done", "failed"):
            outcome = "done" if state == "done" else "not_started"
            asked.result = result(*((step["action"], outcome, None) for step in steps))
        reader.request(asked.moved(state, None if state == "withdrawn" else BY))
        assert page.texts("ol.steps > li")[-1] == UNKNOWN


def test_switch_on_with_a_detail_without_a_schedule_claims_none(reader: Reader, page: Page) -> None:
    """No server gives a source without the key, so the sentence is asked for directly."""
    said = page.js(
        "(async () => { const { ACTIONS } = await import('./static/request_actions.js');"
        " const { sentence } = ACTIONS.get('enable');"
        " return [undefined, null, {}].map(detail => sentence({}, null, detail)); })()"
    )
    assert said == [UNKNOWN.removeprefix("Switch on")] * 3


def test_every_reader_is_said_from_the_review(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """GitHub with public repositories: `access` decides, not the type."""
    every = "Every reader can find what"
    settings: dict[str, Any] = {
        "deployments": [{"id": "main", "api_url": "https://api.github.example.org",
                         "web_url": "https://github.example.org", "token_ref": "gh"}],
        "repositories": ["example/public"],
    }  # fmt: skip
    row = Row("code", "github", settings, state="draft").approve()
    fake.rows.append(row)
    review = row.review()
    for code in (None, "anonymous_public", "all_public"):
        access = [] if code is None else [{"code": code, "where": None}]
        row.shown = {"review": {**review, "access": access}}
        reader.request(fake.ask("code", steps=[ENABLE]))
        assert (every in reader.section("Who can see it")) is (code is not None)
        assert (every in page.text("ol.steps")) is (code is not None)
    # A step that switches nothing on does not say it, the part does.
    reader.request(fake.ask("code", steps=[TEST]))
    assert every not in page.text("ol.steps")
    assert every in reader.section("Who can see it")


def test_each_state(reader: Reader, page: Page, fake: RequestConsole) -> None:
    alone = {"needs_person": False, "steps": [TEST]}
    done = result(("test", "done", None))
    by, gone = "operator-two", "It was ended before it was done: its process has gone, or "
    unknown = f"{gone}{ENDED} What was done is not known."
    cases: list[tuple[str, str | None, dict[str, Any], str]] = [
        ("waiting", None, {}, "Waits for a person until 2026-12-23 14:00 UTC. That is in 23 "
         "hours."),
        ("queued", by, {}, "Confirmed by operator-two. It is carried out next."),
        ("queued", None, alone, "It is carried out next."),
        ("running", by, {}, "It is being carried out since 2026-12-22 14:36 UTC. That was 3 "
         "minutes ago."),
        ("done", None, {**alone, "result": done}, "Done."),
        ("rejected", by, {}, f"Rejected by operator-two. Nothing was done.{LEFT}"),
        ("withdrawn", None, {}, f"The client took it back. Nothing was done.{LEFT}"),
        ("withdrawn", None, {"steps": [ENABLE]}, "The client took it back. Nothing was done.Open"),
        ("expired", None, {}, f"Nobody decided in time. Nothing was done.{LEFT}"),
        ("expired", by, {}, "Confirmed by operator-two, but not carried out in time. Nothing was "
         f"done.{LEFT}"),
        ("expired", None, alone, "Not carried out in time. Nothing was done.Open"),
        ("lost", by, {}, f"{unknown} Look at the source.Open"),
    ]  # fmt: skip
    assert {state for state, *_ in cases} | {"failed"} == set(contract.STATES)
    for state, person, more, sentence in cases:
        asked = fake.ask()
        for key, value in more.items():
            setattr(asked, key, value)
        asked.moved(state, person)
        reader.request(asked)
        assert reader.section("State").startswith(sentence), (state, more)
        assert page.js("document.querySelector('.source-link').getAttribute('href')") == (
            f"#/sources/{asked.row.id}"  # type: ignore[union-attr]
        )
        fake.asked.clear()
    # Without a source there is none to look at.
    reader.request(fake.ask(None, steps=[TEST]).moved("lost"))
    assert reader.section("State") == unknown


@pytest.mark.parametrize("group", range(3))
def test_each_code(group: int, reader: Reader, page: Page, fake: RequestConsole) -> None:
    for code in list(CODES)[group::3]:
        asked = fake.ask(steps=[APPROVE, TEST, ENABLE])
        asked.moved("failed", failed_code=code)
        asked.result = result(
            ("approve", "done", None), ("test", "failed", code), ("enable", "not_started", None)
        )
        reader.request(asked)
        text = reader.section("State")
        assert text.startswith(f"{CODES[code]}Approve credentials: done.Test the connection: did ")
        assert text.count(CODES[code]) == 1
        assert f"Switch on: not started.{STAYS}Open the source" in text
        assert ('"error_class": "SyntheticError"' in page.visible_text()) is False
        assert ('{"error_class":"SyntheticError"}' in text) is (code == "error")
        assert ("Test failed. Some sampled items could not be read." in text) is (
            code == "test_failed"
        )


@pytest.mark.parametrize("stored", [True, False])
def test_the_report_of_a_test_with_and_without_the_setting(
    reader: Reader, page: Page, fake: RequestConsole, stored: bool
) -> None:
    """A report that was stored before ``failed_setting`` was there is shown (M12-125)."""
    asked = fake.ask(steps=[TEST]).moved("failed", failed_code="test_failed")
    asked.result = result(("test", "failed", "test_failed"))
    report = {**asked.result["steps"][0]["report"], "failed_code": "settings-refused"}
    report["failed_setting"] = "base_url"
    if not stored:
        del report["failed_setting"]
    asked.result["steps"][0]["report"] = report
    reader.request(asked)
    named = ": look at base_url" if stored else ""
    wanted = f"Test failed. The connector refuses the settings of this source{named}."
    assert wanted in reader.section("State")


def test_the_outcome_of_each_step(reader: Reader, page: Page, fake: RequestConsole) -> None:
    asked = fake.ask(steps=[APPROVE, TEST, ENABLE]).moved("failed", failed_code="stopped")
    asked.result = result(
        ("approve", "done", None), ("test", "unknown", "stopped"), ("enable", "not_started", None)
    )
    reader.request(asked)
    text = reader.section("State")
    assert "Test the connection: not known whether it was done. Look at the source." in text
    assert text.count(CODES["stopped"]) == 1
    assert STAYS in text
    line = "[...document.querySelectorAll('.outcomes p')].map(e => e.className)"
    assert page.js(line).count("is-warning has-sign") == 1
    # A request that is done says no more than that, with the report of the test.
    asked.moved(
        "done",
        failed_code=None,
        result=result(*((a, "done", None) for a in ("approve", "test", "enable"))),
    )
    reader.request(asked)
    text = reader.section("State")
    assert text.startswith("Done.Approve credentials: done.Test the connection: done.")
    assert STAYS not in text


BY = "operator-two"
ALWAYS = (
    f"Disable the operator that confirmed it ({BY}), and enable it again. How is in the guide, "
    "'How to stop a confirmed request'. What is done by then stays done."
)
SWITCH = "Switch the source off. Open the source "
COMMAND = (
    "Run the command 'onboard disable' for this source. It is off already, but the command ends "
    "the request too. The switch on this page can only switch it on. "
)
APPROVAL = "Take the approval of the source away. The guide has the command. "


@pytest.mark.parametrize("state", ["on", "off", "draft", "removed", "paused"])
def test_how_to_stop_it(state: str, reader: Reader, page: Page, fake: RequestConsole) -> None:
    row = fake.row("issue-tracker")
    row.name = "$(touch x)"
    row.state = state
    row.removed_at = "2026-12-22T14:10:00Z" if state == "removed" else None
    fake.outside = state == "paused"  # a state that the page does not know
    enable = {"on": SWITCH, "off": COMMAND, "draft": COMMAND}.get(state, "")
    approve = APPROVAL if state in ("on", "off", "draft") else ""
    for steps, words in (
        ([ENABLE], enable),
        ([APPROVE], approve),
        ([CREDENTIALS], ""),
        ([TEST], ""),
        ([CREDENTIALS, TEST], ""),
        ([APPROVE, TEST], approve),
        ([APPROVE, TEST, ENABLE], enable),
        (SET_UP, enable),
    ):
        fake.asked.clear()
        for status in ("queued", "running"):
            asked = fake.ask(row.name, steps=steps).moved(status, BY)
            reader.request(asked)
            text = reader.section("State")
            assert f"To stop it: {words}{ALWAYS}" in text, steps
            assert row.name not in text
            assert (page.js("document.querySelectorAll('.source-link').length") == 3) is (
                words == SWITCH
            )


def test_what_needs_no_stop(reader: Reader, page: Page, fake: RequestConsole) -> None:
    for state in contract.STATES:
        if state in ("queued", "running", "done", "failed"):
            continue
        by = None if state in ("waiting", "withdrawn") else BY
        assert "To stop it" not in reader.request(fake.ask(steps=[ENABLE]).moved(state, by))
    for state in ("queued", "running"):  # nobody confirmed it
        asked = fake.ask(steps=[TEST], needs_person=False).moved(state, None)
        assert "To stop it" not in reader.request(asked)


def test_a_client_that_was_switched_off(reader: Reader, page: Page, fake: RequestConsole) -> None:
    begin = "The client that asked for this may not act any more"
    worker = (
        "The client that asked for this is switched off, or was taken off the list of operators. "
        "If it is switched off, this ends within about two minutes. Taking it off the list alone "
        "does not stop it."
    )
    ends = {
        "queued": f"{begin}, so it will not be carried out.",
        "running": f"{begin}, so it ends within about two minutes.",
    }
    confirmed = f"{begin}. That alone does not stop it, because {BY} confirmed it."
    reindex = {"action": "reindex"}
    for state in ("queued", "running"):
        for steps, by, words in (
            ([TEST], None, ends[state]),
            ([TEST], BY, confirmed),
            (SET_UP, BY, confirmed),
            ([reindex], None, worker),
        ):
            for off in (True, False):
                asked = fake.ask(steps=steps, needs_person=by is not None, asker_off=off)
                text = reader.request(asked.moved(state, by))
                assert (words in text) is off, (state, steps, by)
                assert text.count("The client that asked for this") == int(off)
    for state in contract.STATES[4:]:
        asked = fake.ask(
            steps=[ENABLE], asker_off=True, failed_code="busy" if state == "failed" else None
        )
        asked.result = result(("enable", "failed", "busy")) if state == "failed" else None
        asked.moved(state, None if state == "withdrawn" else BY)
        assert "The client that asked" not in reader.request(asked), state
