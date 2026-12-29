"""The examples of the contract of the operator requests, its tables and its check
(``docs/work/M13-32.md``). No service is needed."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.core import operator_request_policy as core_policy
from tests.console import contract_check as console
from tests.console import request_contract as contract

ROOT = Path(__file__).parents[2]
DOCUMENT = (ROOT / "docs" / "work" / "M13-18.md").read_text(encoding="utf-8")
EXAMPLES = Path(__file__).parent / "contract_requests"
FILES = sorted(EXAMPLES.glob("*.json"))
ONE = contract.ONE
LIST = "GET api/requests"
GET = f"GET {ONE}"
ASK = "POST api/requests"
CONFIRM = f"POST {ONE}/confirm"
AT = "2026-12-24T09:00:00Z"
DIGEST = "c53e8b8fb38548e3fd084be06b917de20d41e31f5c284ac509dd23296770bb45"


def example(name: str) -> dict[str, Any]:
    text = (EXAMPLES / f"request-{name}.json").read_text(encoding="utf-8")
    value: dict[str, Any] = json.loads(text)
    return value


def found(value: dict[str, Any]) -> list[str]:
    return contract.problems(value["request"], value["status"], value["body"])


# --- The document ----------------------------------------------------------------------------


def _part(document: str) -> str:
    return document.split("\n### The contract\n")[1].split("\n## Lane and shared files\n")[0]


def _fences(document: str) -> dict[str, bytes]:
    each = re.finditer(
        r"^`(request-[a-z-]+\.json)`[^\n]*:\n\n```json\n(.*?\n)```\n", _part(document), re.M | re.S
    )
    return {match[1]: match[2].encode("utf-8") for match in each}


def _spans(text: str) -> list[str]:
    return re.findall(r"`([^`]+)`", text)


def _bare(text: str) -> str:
    """The text without what stands in parentheses."""
    before = ""
    while before != text:
        before, text = text, re.sub(r"\([^()]*\)", "", text)
    return text


def _paragraph(document: str, start: str) -> str:
    return next(line for line in _part(document).splitlines() if line.startswith(start))


def _rows(document: str, after: str) -> list[list[str]]:
    """The cells of the first table after ``after``, without its head."""
    lines = _part(document).split(after)[1].splitlines()
    first = next(place for place, line in enumerate(lines) if line.startswith("|"))
    rows = []
    for line in lines[first:]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows[2:]


def _keys_of(rows: list[list[str]]) -> set[str]:
    return {key for row in rows for key in _spans(row[0])}


def _requests(document: str) -> dict[str, tuple[tuple[str, ...], int | None, int]]:
    table = {}
    for line, door, body, answer in _rows(document, "JSON in UTF-8"):
        size = re.search(r"(\d+) KiB", body)
        status = re.match(r"\d{3}", answer)
        assert status is not None
        table[_spans(line)[0]] = (
            ("mcp", "console") if door == "both" else tuple(_spans(door)),
            None if size is None else int(size[1]) * 1024,
            int(status[0]),
        )
    return table


def _codes(document: str) -> dict[str, tuple[tuple[str, ...], ...]]:
    """Each row of the refusals: the codes before and after a semicolon."""
    return {
        status: tuple(tuple(_spans(half)) for half in _bare(cell).split(";"))
        for status, cell in _rows(document, "**Refusals:**")
    }


def _steps(document: str) -> dict[str, str]:
    return {action: row[1] for row in _rows(document, "**Steps.**") for action in _spans(row[0])}


def _differences(document: str) -> list[str]:
    """Where the tables of the document and those of the check are not the same."""
    steps = _steps(document)
    keys = {
        action: {each for each in _spans(cell) if each.isidentifier() and each != "is_field"}
        for action, cell in steps.items()
    }
    cells = " ".join(steps.values())
    bounds = {
        key: (
            int(low.replace(",", "")),
            int(high.replace(",", "")),
            int(default) if default.isdigit() else None,
            bool(or_null),
        )
        for key, low, high, or_null, default in re.findall(
            r"`(\w+)` ([\d,]+) to ([\d,]+)( or null)? \((\d+|null)", cells
        )
    }
    detail = _rows(document, "**`RequestDetail`**")
    why_not = next(row[1] for row in detail if row[0] == "`why_not`")
    states = _bare(_paragraph(document, "**`state`:**")).split("The last")[0]
    failed = _bare(_paragraph(document, "**`failed_code`**")).split(":", 1)[1]
    fields = _paragraph(document, "**Refusals:**").split("one of")[1].split("Those of")[0]
    outcomes = _paragraph(document, "**`result`:**").split("`outcome`:")[1].split(".")[0]
    together = _paragraph(document, "`credentials`, `approve`, `test` and `enable`")
    codes = _codes(document)
    pairs: dict[str, tuple[object, object]] = {
        "requests": (_requests(document), contract.REQUESTS),
        "RequestLine": (_keys_of(_rows(document, "**`RequestLine`:**")), set(contract.LINE)),
        "RequestDetail": (_keys_of(detail), set(contract.DETAIL)),
        "states": (_spans(states)[1:], list(contract.STATES)),
        "why_not": (
            [each for each in _spans(_bare(why_not)) if each != "confirmable"],
            list(contract.WHY_NOT),
        ),
        "failed_code": (_spans(failed), list(contract.FAILED_CODES)),
        "outcome": (_spans(outcomes), list(contract.OUTCOMES)),
        "fields": (_spans(fields), list(contract.FIELDS)),
        "steps": (keys, {action: set(each) for action, each in contract.STEPS.items()}),
        "bounds": (bounds, contract.BOUNDS),
        "names": (
            f"1 to {contract.MAX_NAMES} " in steps["credentials"],
            f"1 to {contract.MAX_NAMES} " in steps["approve"],
        ),
        "external id": (f"1 to {contract.MAX_EXTERNAL_ID:,} bytes" in steps["retire"], True),
        "together": (_spans(together.split("go together")[0]), list(contract.TOGETHER)),
        "codes": (
            codes,
            {
                "404": (contract.NOT_FOUND, ()),
                "409, asking": (contract.ASKING,),
                "409, confirming": (contract.CONFIRMING, ()),
                "409, rejecting and withdrawing": (
                    contract.REJECTING,
                    contract.WITHDRAWING[len(contract.REJECTING) :],
                ),
                "413": (contract.TOO_LARGE,),
                "422": (contract.INVALID,),
            },
        ),
    }
    return [name for name, (written, held) in pairs.items() if written != held]


def test_the_tables_of_the_document_are_those_of_the_check() -> None:
    assert _differences(DOCUMENT) == []


@pytest.mark.parametrize(
    ("old", "new", "table"),
    [
        ("`not_found`: the request;", "`not_found`, `gone`: the request;", "codes"),
        (
            "`credential_entry_off`, `expired`,",
            "`credential_entry_off`, `frozen`, `expired`,",
            "codes",
        ),
        ("| `number` | a whole number |", "| `number`, `colour` | a whole number |", "RequestLine"),
        ("| `proposed` | null here;", "| `colour` | null here;", "RequestDetail"),
        ("`sample` 1 to 20 (5)", "`sample` 1 to 21 (5)", "bounds"),
        ("| `remove` | - |", "| `remove` | `force` |", "steps"),
        ("`lost` (its process has gone)", "`lost`, `paused` (its process has gone)", "states"),
    ],
)
def test_a_change_of_the_document_alone_is_seen(old: str, new: str, table: str) -> None:
    assert DOCUMENT.count(old) >= 1
    assert table in _differences(DOCUMENT.replace(old, new, 1))


# --- The examples ----------------------------------------------------------------------------


def test_the_examples_are_the_documents_bytes_and_no_other() -> None:
    fences = _fences(DOCUMENT)
    assert len(fences) == 10
    assert {each.name: each.read_bytes() for each in EXAMPLES.iterdir()} == fences


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_an_example_keeps_to_the_contract(path: Path) -> None:
    value = json.loads(path.read_text(encoding="utf-8"))
    assert set(value) == {"request", "status", "body"}
    assert found(value) == []


def test_what_the_document_shows_as_sent_keeps_to_the_contract() -> None:
    part = _part(DOCUMENT)
    ask = re.search(r"What the client sends[^\n]*\n\n```json\n(.*?\n)```\n", part, re.S)
    assert ask is not None
    assert contract.sent_problems(ASK, json.loads(ask[1])) == []
    sent = re.findall(r"^`request-([a-z]+)\.json` \(sent: `(.*)`\):$", part, re.M)
    assert [name for name, _ in sent] == ["confirmed", "rejected", "withdrawn"]
    for name, body in sent:
        assert contract.sent_problems(example(name)["request"], json.loads(body)) == []


# --- Each key of each example ----------------------------------------------------------------

# Objects whose keys are not those of the contract: settings, and counts by free names.
FREE = ("settings", "items", "refused", "changes", "outcomes")


def _walk(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[tuple[Any, ...], Any]]:
    """Each object and list that the contract describes, with its path."""
    yield path, value
    items = value.items() if type(value) is dict else enumerate(value)
    for key, each in items:
        if type(each) in (dict, list) and key not in FREE:
            yield from _walk(each, (*path, key))


def _at(body: Any, path: tuple[Any, ...]) -> Any:
    for step in path:
        body = body[step]
    return body


def _changed_copy(value: dict[str, Any], path: tuple[Any, ...]) -> tuple[dict[str, Any], Any]:
    changed = copy.deepcopy(value)
    return changed, _at(changed["body"], path)


def _refused(value: dict[str, Any]) -> bool:
    return found(value) != []


def _not_known(value: dict[str, Any], where: tuple[Any, ...]) -> bool:
    """Steps of a request that has ended, which a newer version may have carried out: they are
    shown, and the check sees that they are not those of the table."""
    if where[:2] != ("request", "steps") or value["body"]["request"]["state"] == "waiting":
        return False
    return contract.step_problems(value["body"]["request"]["steps"], stored=True) != []


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_each_key_of_an_example_is_held(path: Path) -> None:
    value = json.loads(path.read_text(encoding="utf-8"))
    accepted = []
    for where, each in _walk(value["body"]):
        keys = list(each) if type(each) is dict else list(range(len(each)))
        if type(each) is dict:
            changed, at = _changed_copy(value, where)
            at["one_more"] = 1
            assert _refused(changed) or _not_known(changed, where), (where, "one more")
        for key in keys:
            changed, at = _changed_copy(value, where)
            at[key] = 1.5
            assert _refused(changed) or _not_known(changed, where), (where, key, "another type")
            if type(each[key]) is int:
                changed, at = _changed_copy(value, where)
                at[key] = True
                assert _refused(changed) or _not_known(changed, where), (
                    where,
                    key,
                    "true for a number",
                )
            if type(each) is not dict:
                continue
            changed, at = _changed_copy(value, where)
            del at[key]
            assert _refused(changed) or _not_known(changed, where), (where, key, "taken away")
            changed, at = _changed_copy(value, where)
            at[f"{key}_x"] = at.pop(key)
            assert _refused(changed) or _not_known(changed, where), (where, key, "renamed")
            if each[key] is not None:
                changed, at = _changed_copy(value, where)
                at[key] = None
                if not (_refused(changed) or _not_known(changed, where)):
                    accepted.append(".".join(map(str, (*where, key))))
    assert set(accepted) == NULLABLE.get(path.stem, set())


# Where an example's value may also be null: "or null" in the tables, and no state says otherwise.
NULLABLE = {
    "request-asked": {"request.source"},
    "request-confirmed": {"request.source"},
    "request-rejected": {"request.source"},
    "request-withdrawn": {"request.source"},
    "request-list": {"requests.0.source", "requests.1.source"},
    "request-waiting": {
        "request.settings_digest",
        "request.source_detail.schedule",
        "request.source_detail.reconcile_schedule",
        # Both schemes, or the usual port of each: a rule of a web site.
        "request.source_detail.review.addresses.0.scheme",
        "request.source_detail.review.addresses.0.port",
    },
    "request-done": {
        "request.source",
        "request.settings_digest",
        # "A count that was not reached is null" (``docs/work/M13-9.md`` decision 24).
        *[
            f"request.result.steps.2.report.{key}"
            for key in (
                "collections",
                "complete",
                "next_checkpoint",
                "sampled",
                "fetched_bytes",
            )
        ],
    },
}


@pytest.mark.parametrize(
    "name", ["asked", "list", "waiting", "done", "confirmed", "rejected", "withdrawn"]
)
@pytest.mark.parametrize("form", ["2026-12-24 09:00:00", "2026-12-24T09:00:00+00:00", ""])
def test_a_time_in_another_form_is_refused(name: str, form: str) -> None:
    value = example(name)
    times = [
        (where, key)
        for where, each in _walk(value["body"])
        if type(each) is dict
        for key, at in each.items()
        if type(at) is str and console.TIME.fullmatch(at)
    ]
    assert times
    for where, key in times:
        changed, at = _changed_copy(value, where)
        at[key] = form
        assert _refused(changed), (where, key)


# --- Each state ------------------------------------------------------------------------------

BY = ("decided_by", "decided_at")
STATE_KEYS = ("expires_at", *BY, "started_at", "finished_at", "failed_code")
# (state, needs a person): the keys that are filled; every other of STATE_KEYS is null.
STATE_TABLE: list[tuple[str, bool, tuple[str, ...]]] = [
    ("waiting", True, ("expires_at",)),
    ("queued", True, ("expires_at", *BY)),
    ("queued", False, ("expires_at",)),
    ("running", True, (*BY, "started_at")),
    ("running", False, ("started_at",)),
    ("done", True, (*BY, "started_at", "finished_at")),
    ("done", False, ("started_at", "finished_at")),
    ("failed", True, (*BY, "started_at", "finished_at", "failed_code")),
    ("failed", False, ("started_at", "finished_at", "failed_code")),
    ("rejected", True, BY),
    ("withdrawn", True, ()),
    ("expired", True, ()),
    ("expired", True, BY),
    ("expired", False, ()),
    ("lost", True, (*BY, "started_at")),
    ("lost", False, ("started_at",)),
]
VALUES = {
    "expires_at": "2026-12-25T09:00:00Z",
    "decided_by": "operator",
    "decided_at": AT,
    "started_at": AT,
    "finished_at": AT,
    "failed_code": "stopped",
}


def _line(state: str, person: bool, given: tuple[str, ...]) -> dict[str, Any]:
    line: dict[str, Any] = example("asked")["body"]["request"]
    line.update({key: VALUES[key] if key in given else None for key in STATE_KEYS})
    line.update(state=state, needs_person=person)
    return line


def _listed(*lines: dict[str, Any]) -> list[str]:
    body = {"now": AT, "requests": list(lines), "next": None, "waiting": 1}
    return contract.problems(LIST, 200, body)


@pytest.mark.parametrize(("state", "person", "given"), STATE_TABLE)
def test_each_state_has_its_keys(state: str, person: bool, given: tuple[str, ...]) -> None:
    line = _line(state, person, given)
    assert _listed(line) == []
    for key in STATE_KEYS:
        other = {**line, key: None if key in given else VALUES[key]}
        assert _listed(other) != [], key


@pytest.mark.parametrize("state", ["waiting", "rejected", "withdrawn"])
def test_a_request_that_waited_needs_a_person(state: str) -> None:
    given = next(given for each, _, given in STATE_TABLE if each == state)
    assert _listed(_line(state, False, given)) != []


def _done(**change: Any) -> dict[str, Any]:
    value = example("done")
    value["body"]["request"].update(change)
    return value


def _waiting(**change: Any) -> dict[str, Any]:
    value = example("waiting")
    value["body"]["request"].update(change)
    return value


@pytest.mark.parametrize(
    "value",
    [
        _done(confirmable=True, why_not=None),
        _done(why_not=None),
        _done(why_not="changed"),
        _done(result=None),
        _done(source_detail=example("waiting")["body"]["request"]["source_detail"]),
        _done(credentials=example("waiting")["body"]["request"]["credentials"]),
        _done(proposed={}),
        _done(source_state="0" * 64),
        _waiting(source_state="0" * 64),
        _waiting(source_state=None),
        _waiting(credentials=[], source_detail=None, source_state=None, confirmable=False),
        _done(failed_code="busy"),
        _waiting(why_not="changed"),
        _waiting(confirmable=False),
        _waiting(confirmable=False, why_not="state"),
        _waiting(result=example("done")["body"]["request"]["result"]),
        _waiting(source_detail=None),
        _waiting(credentials=[], source_detail=None),
        _waiting(credentials=[]),
        _waiting(settings_digest="0" * 64),
        _waiting(source=None),
        _waiting(actions=["enable", "test"]),
        _waiting(actions=["approve"]),
        _waiting(source={**example("waiting")["body"]["request"]["source"], "name": "other"}),
    ],
)
def test_a_detail_that_does_not_fit_its_state_is_refused(value: dict[str, Any]) -> None:
    assert found(value) != []


@pytest.mark.parametrize("why_not", contract.WHY_NOT[1:])
def test_a_request_that_waits_may_not_be_confirmable(why_not: str) -> None:
    given = {"confirmable": False, "why_not": why_not, "asker_off": why_not == "asker_off"}
    assert found(_waiting(**given)) == []
    assert found(_waiting(**given, source_detail=None, credentials=[])) == []
    # `asker_off` as a key and as the reason go together while a request waits, each way.
    assert found(_waiting(**given | {"asker_off": why_not != "asker_off"})) != []


def test_whether_the_asker_is_off_is_true_or_false() -> None:
    """Of a request that waits it is the reason; of any other it is said as well."""
    assert found(_waiting(asker_off=True)) != []
    assert found(_done(asker_off=True)) == []
    for value in (_waiting(asker_off=None), _done(asker_off=None), _done(asker_off="no")):
        assert found(value) != []


@pytest.mark.parametrize(
    ("key", "to"),
    [
        ("field", "other"),
        ("stored", None),
        ("stored", True),
        ("stored_at", AT),
        ("settings_since", "never"),
        ("asked", False),
        ("name", "ui.token"),
    ],
)
def test_a_credential_that_does_not_fit_is_refused(key: str, to: Any) -> None:
    value = example("waiting")
    value["body"]["request"]["credentials"][0][key] = to
    assert found(value) != []


def test_a_stored_credential_has_a_time_and_a_file_of_the_deployment_has_none() -> None:
    value = example("waiting")
    detail = value["body"]["request"]["source_detail"]
    credential = value["body"]["request"]["credentials"][0]
    credential.update(stored=True, stored_at=AT)
    assert found(value) == []
    detail["settings"]["ca_ref"] = "company-ca"
    detail["references"].insert(0, {"name": "company-ca", "stored": None, "stored_at": None})
    looked_at = {"name": "company-ca", "use": "first", "used_by": [], "more": 0}
    detail["review"]["credentials"].insert(0, looked_at)
    file: dict[str, Any] = {"name": "company-ca", "field": None, "stored": None}
    file.update(stored_at=None, settings_since="same", asked=False)
    value["body"]["request"]["credentials"].insert(0, file)
    assert found(value) == []
    value["body"]["request"]["credentials"].reverse()
    assert found(value) != []


def test_what_an_edit_proposes_has_the_contracts_form() -> None:
    steps: list[dict[str, Any]] = [
        {"action": "edit", "settings": {}, "schedule": None, "reconcile_schedule": None}
    ]
    review = example("waiting")["body"]["request"]["source_detail"]["review"]
    value = _waiting(actions=["edit"], steps=steps)
    value["body"]["request"]["credentials"][0]["asked"] = False
    # Without what it proposes nobody can confirm it (M13-25 decision 4).
    assert found(value) == ["confirmable is true for a request that is not shown whole"]
    value["body"]["request"].update(confirmable=False, why_not="invalid")
    assert found(value) == []
    value["body"]["request"].update(confirmable=True, why_not=None)
    change = {"where": "settings.base_url", "kind": "changed", "before": "a", "after": "b"}
    proposed = {
        "settings": {"base_url": "https://wiki.example.org", "token_ref": "console:token"},
        "schedule": "0 * * * *",
        "reconcile_schedule": None,
        "review": review,
        "changes": [change],
        "changes_more": 0,
    }
    value["body"]["request"]["proposed"] = proposed
    assert found(value) == []
    value["body"]["request"]["proposed"] = {**proposed, "changes_more": 1}
    assert found(value) == ["confirmable is true for a request that is not shown whole"]
    for key, to in [
        *[(key, 1.5) for key in proposed],
        ("changes", [change] * 201),
        ("changes", [{**change, "kind": "moved"}]),
        ("changes", [{**change, "where": "x" * 513}]),
        ("changes", [{**change, "extra": 1}]),
        ("changes", [{key: each for key, each in change.items() if key != "after"}]),
        ("changes_more", -1),
    ]:
        value["body"]["request"]["proposed"] = {**proposed, key: to}
        assert found(value) != [], (key, to)
    for key in proposed:
        value["body"]["request"]["proposed"] = {k: v for k, v in proposed.items() if k != key}
        assert found(value) != [], key
    # The review goes through the same check as that of a source.
    value["body"]["request"]["proposed"] = {**proposed, "review": {**proposed["review"], "more": 1}}
    assert found(value) != []


def _result(outcome: str, code: str | None, report: Any, action: int = 2) -> dict[str, Any]:
    value = _done(state="failed", failed_code="busy")
    step = value["body"]["request"]["result"]["steps"][action]
    step.update(outcome=outcome, code=code, report=report)
    return value


def test_the_result_of_each_step() -> None:
    steps = example("done")["body"]["request"]["result"]["steps"]
    report = example("done")["body"]["request"]["result"]["steps"][2]["report"]
    failed = {**report, "passed": False}
    for good in [
        _result("done", None, report),
        _result("failed", "test_failed", failed),
        _result("failed", "busy", None),
        _result("unknown", "error", {"error_class": "OSError"}),
        _result("not_started", None, None),
        _result("done", None, None, action=0),
    ]:
        assert found(good) == []
    for bad in [
        _result("done", None, None),
        _result("done", "busy", report),
        _result("failed", None, None),
        _result("unknown", None, None),
        _result("not_started", "busy", None),
        _result("not_started", None, report),
        _result("failed", "test_failed", None),
        _result("unknown", "error", None),
        _result("unknown", "error", {"error_class": "it broke: secret"}),
        _result("unknown", "error", {"error_class": "OSError", "message": "x"}),
        _result("done", None, report, action=0),
        _result("done", None, {**report, "extra": 1}),
        _done(result={"steps": example("done")["body"]["request"]["result"]["steps"][:3]}),
        # A request that is done has every step done.
        _done(
            result={"steps": [{**each, "outcome": "not_started", "report": None} for each in steps]}
        ),
    ]:
        assert found(bad) != []


UNKNOWN: list[dict[str, Any]] = [{"action": "test", "depth": 9}, {"no": "action"}, {"action": 7}]


def test_a_stored_request_of_an_unknown_shape_is_shown() -> None:
    step = {"action": "test", "outcome": "not_started", "code": None, "report": None}
    ended: dict[str, Any] = {"state": "failed", "steps": UNKNOWN, "actions": ["test", "7"]}
    value = _done(**ended, failed_code="invalid", result={"steps": [step]})
    assert found(value) == []
    reported: dict[str, Any] = {**step, "outcome": "failed", "code": "busy", "report": {}}
    shapes: list[list[dict[str, Any]]] = [[], [step, step], [reported]]
    for wrong in shapes:
        value["body"]["request"]["result"] = {"steps": wrong}
        assert found(value) != [], wrong
    # A newer version carried it out: what it stored is given as it is.
    done = {**step, "outcome": "done", "report": {"new": 1}}
    for more in ({**ended, "failed_code": "busy"}, {**ended, "state": "done"}):
        assert found(_done(**more, result={"steps": [done]})) == []
        assert found(_done(**more, result=[done])) != []
    for actions in ([], ["test"], ["7", "test"], ["test", "", "7"]):
        assert found(_done(**{**ended, "actions": actions, "failed_code": "busy"})) != [], actions
    for number in (0, 5):
        steps = [{"no": "action"}] * number
        assert found(_done(**{**ended, "steps": steps, "actions": []}, failed_code="busy")) != []


@pytest.mark.parametrize("steps", [UNKNOWN, [{"action": "paint"}], [{"action": "test"}]])
def test_nobody_can_confirm_a_request_of_an_unknown_shape(steps: list[dict[str, Any]]) -> None:
    actions = [str(each["action"]) for each in steps if "action" in each]
    value = _waiting(steps=steps, actions=actions, confirmable=False, why_not="invalid")
    detail = value["body"]["request"]
    detail["credentials"] = [{**each, "asked": False} for each in detail["credentials"]]
    assert found(value) == []
    detail.update(confirmable=True, why_not=None)
    assert found(value) != []
    detail["confirmable"] = False
    # Each reason that comes before it, and no other.
    of_it = {key: detail[key] for key in ("source_detail", "credentials", "settings_digest")}
    for change, first in (
        ({"asker_off": True}, "asker_off"),
        ({"source_detail": None, "credentials": []}, "unreadable"),
        ({"settings_digest": DIGEST[::-1]}, "changed"),
        ({}, "invalid"),
    ):
        detail.update({**of_it, "asker_off": False, **change})
        for reason in contract.WHY_NOT:
            detail["why_not"] = reason
            assert (found(value) == []) == (reason == first), (change, reason)
    detail["source"] = {**detail["source"], "state": "removed"}
    detail["source_detail"] = {**detail["source_detail"], "state": "removed"}
    for reason in ("changed", "invalid"):
        detail["why_not"] = reason
        assert found(value) != []
    detail["credentials"][0]["asked"] = True
    detail["why_not"] = "removed"
    assert found(value) != []


def test_credentials_are_at_most_64_by_name() -> None:
    value = example("waiting")
    detail = value["body"]["request"]["source_detail"]
    credential = value["body"]["request"]["credentials"][0]
    fields = [f"f{n:02}" for n in range(65)]
    detail["settings"] = {f"{field}_ref": f"console:{field}" for field in fields}
    detail["references"] = [
        {"name": f"console:{field}", "stored": False, "stored_at": None} for field in fields
    ]
    looked_at = detail["review"]["credentials"][0]
    detail["review"]["credentials"] = [{**looked_at, "name": f"console:{f}"} for f in fields[:64]]
    detail["review"]["credentials_more"] = 1
    value["body"]["request"]["credentials"] = [
        {**credential, "name": f"console:{field}", "field": field, "asked": False}
        for field in fields[:64]
    ]
    value["body"]["request"]["steps"][0]["fields"] = ["other"]
    assert found(value) == []
    value["body"]["request"]["credentials"].append(
        {**credential, "name": "console:f64", "field": "f64", "asked": False}
    )
    assert found(value) != []


def test_the_list_is_in_order() -> None:
    value = example("list")
    value["body"]["requests"].reverse()
    assert found(value) != []
    for change in ({"next": 40}, {"waiting": 0}, {"next": 0}):
        value = example("list")
        value["body"].update(change)
        assert found(value) != [], change
    value = example("list")
    value["body"]["next"] = 41
    assert found(value) == []
    value["body"].update(requests=[], next=None, waiting=0)
    assert found(value) == []
    line = example("asked")["body"]["request"]
    assert _listed(*[{**line, "number": n} for n in range(101, 0, -1)]) != []


@pytest.mark.parametrize("name", ["asked", "waiting", "done", "confirmed", "rejected", "withdrawn"])
def test_the_message_has_the_number_and_no_other(name: str) -> None:
    for message in ("", "A request waits.", "Request 43 waits.", "Request 42 waits for 1 person."):
        value = example(name)
        value["body"]["message"] = message
        assert found(value) != [], message


@pytest.mark.parametrize(
    ("name", "state"),
    [
        ("confirmed", "waiting"),
        ("confirmed", "rejected"),
        ("rejected", "queued"),
        ("withdrawn", "waiting"),
    ],
)
def test_the_answer_to_a_decision_has_its_state(name: str, state: str) -> None:
    person = True
    given = next(given for each, _, given in STATE_TABLE if each == state)
    value = example(name)
    value["body"]["request"] = _line(state, person, given)
    assert found(value) != []


# --- Refusals --------------------------------------------------------------------------------

ALL_CODES = sorted(
    {code for codes in contract.CODES.values() for each in codes.values() for code in each}
)


def _refusal(request: str, code: str) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "field": None, "message": "Refused."}
    if request == ASK:
        error["number"] = 42 if code == "already_waiting" else None
        error["retry_after"] = 60 if code == "too_many_requests" else None
    return {"error": error}


@pytest.mark.parametrize("request_", contract.REQUESTS)
def test_each_status_has_its_codes(request_: str) -> None:
    for status in (404, 409, 413, 422):
        codes = contract.CODES[request_].get(status, ())
        for code in ALL_CODES:
            wrong = contract.problems(request_, status, _refusal(request_, code))
            assert (wrong == []) == (code in codes), (status, code)
    for status in (200, 201, 202, 401, 403, 503):
        if status != contract.REQUESTS[request_][2]:
            assert contract.problems(request_, status, _refusal(request_, "invalid")) != []


def test_the_keys_of_a_refusal() -> None:
    for field in (None, *contract.FIELDS):
        body = _refusal(CONFIRM, "changed")
        body["error"]["field"] = field
        assert contract.problems(CONFIRM, 409, body) == []
    body = _refusal(CONFIRM, "changed")
    body["error"]["field"] = "channel"
    assert contract.problems(CONFIRM, 409, body) != []
    # Those of `POST api/requests` alone have `number` and `retry_after`.
    assert contract.problems(CONFIRM, 409, _refusal(ASK, "changed")) != []
    assert contract.problems(ASK, 409, _refusal(CONFIRM, "changed")) != []
    for code, key, to in [
        ("already_waiting", "number", None),
        ("changed", "number", 42),
        ("changed", "retry_after", 60),
        ("too_many_requests", "retry_after", -1),
    ]:
        body = _refusal(ASK, code)
        body["error"][key] = to
        assert contract.problems(ASK, 409, body) != [], (code, key, to)
    body = _refusal(ASK, "too_many_requests")
    body["error"]["retry_after"] = None
    assert contract.problems(ASK, 409, body) == []


# --- What is sent ----------------------------------------------------------------------------

NAMES = [f"f{n}" for n in range(65)]


def _step(action: str, **arguments: Any) -> dict[str, Any]:
    return {"action": action, **arguments}


CREDENTIALS = _step("credentials", fields=["token"])
APPROVE = _step("approve", references=["console:token"])
TEST = _step("test")
ENABLE = _step("enable")
EDIT = _step("edit", settings={}, schedule=None, reconcile_schedule="0 2 * * *")
REPAIR = _step("repair_content_store", allow_missing=True, allow_unknown=False)

GOOD: list[list[dict[str, Any]]] = [
    [CREDENTIALS, APPROVE, TEST, ENABLE],
    [APPROVE, ENABLE],
    [TEST],
    *[[CREDENTIALS], [APPROVE], [ENABLE], [EDIT], [REPAIR]],
    *[[_step("credentials", fields=fields)] for fields in (NAMES[:1], NAMES[:64], ["a" * 64])],
    *[
        [_step("approve", references=references)]
        for references in (
            [f"console:{name}" for name in NAMES[:64]],
            ["company-ca", "Company.CA_1"],
        )
    ],
    *[[_step("test", sample=each)] for each in (1, 20)],
    *[[_step("test", timeout_seconds=each)] for each in (1, 900)],
    *[[_step("rebuild_index", lock_wait_seconds=each)] for each in (1, 86_400)],
    *[[_step("rebuild_index", grace_seconds=each)] for each in (None, 0, 3_600)],
    *[[_step(action)] for action, keys in contract.STEPS.items() if not keys],
    *[
        [_step(action, collection=each)]
        for action in ("retire", "reinstate")
        for each in ("a", "a" * 2_048, "é" * 1_024)
    ],
    *[
        [_step(action, name=each)]
        for action in ("operator_add", "operator_enable", "operator_disable")
        for each in ("a", "a-1" + "b" * 29)
    ],
    [_step("identity_add", name="a")],
    [_step("identity_enable", name="a", expected_digest="0" * 64)],
    *[
        [_step("identity_set_sources", name="a", expected_digest="f" * 64, sources=each)]
        for each in ([], ["a"], [f"s{number}" for number in range(256)])
    ],
    [_step("identity_set_principals", name="a", expected_digest="a" * 64, principals=["user:a"])],
    [_step("edit", settings={"a": [1, 1.5, True, None, "x"]}, schedule="", reconcile_schedule="x")],
]

BAD_SETTINGS: tuple[Any, ...] = (
    None,
    [],
    {"a": float("nan")},
    {"a": [float("inf")]},
    {"a\x00": 1},
    {"a": {"b": "\ud800"}},
)

BAD: list[Any] = [
    None,
    {},
    [],
    [TEST] * 5,
    ["test"],
    [{}],
    [_step("unknown")],
    [{"action": 1}],
    [ENABLE, TEST],
    [APPROVE, CREDENTIALS],
    [TEST, TEST],
    [CREDENTIALS, APPROVE, TEST, ENABLE, ENABLE],
    [ENABLE, _step("remove")],
    [_step("reindex"), _step("check_index")],
    [_step("enable", force=True)],
    [_step("test", timeout=5)],
    [_step("credentials")],
    *[
        [_step("credentials", fields=fields)]
        for fields in ([], NAMES, ["a", "a"], ["A"], ["a" * 65], "token", [1], [["a"]], None)
    ],
    *[
        [_step("approve", references=references)]
        for references in (
            [],
            [f"console:{name}" for name in NAMES],
            ["a", "a"],
            ["console:A"],
            ["console:"],
            ["ui.0.token"],
            ["a/b"],
            ["a..b"],
            [""],
        )
    ],
    *[
        [_step("test", **{key: each})]
        for key, over in (("sample", 21), ("timeout_seconds", 901))
        for each in (0, over, True, 5.0, "5", None)
    ],
    *[[_step("rebuild_index", lock_wait_seconds=each)] for each in (0, 86_401, None, True)],
    *[[_step("rebuild_index", grace_seconds=each)] for each in (-1, 3_601, False, "1")],
    [_step("retire")],
    *[
        [_step("retire", collection=each)]
        for each in ("", "a" * 2_049, "é" * 1_025, "a\x00", "\ud800", 1, None)
    ],
    *[[_step("operator_add", name=each)] for each in ("", "1a", "A", "a_b", "a" * 33, "a\n", None)],
    [_step("edit", schedule=None, reconcile_schedule=None)],
    [_step("edit", settings={}, reconcile_schedule=None)],
    [_step("edit", settings={}, schedule=None)],
    *[
        [_step("edit", settings=each, schedule=None, reconcile_schedule=None)]
        for each in BAD_SETTINGS
    ],
    *[
        [_step("edit", settings={}, schedule=each, reconcile_schedule=None)]
        for each in (1, "a\x00", "\udfff")
    ],
    [_step("repair_content_store", allow_missing=True)],
    [_step("repair_content_store", allow_missing=1, allow_unknown=False)],
]


def _ask(steps: Any) -> dict[str, Any]:
    return {
        "source": "7f0c1f0e-6f0a-4f5b-9a55-0d5f5a0f3c21",
        "expected_digest": DIGEST,
        "steps": steps,
    }


def _core_takes(steps: Any) -> bool:
    try:
        core_policy.plan(steps, channel=core_policy.MCP, unconfirmed=False)
    except core_policy.InvalidSteps:
        return False
    return True


@pytest.mark.parametrize("steps", GOOD)
def test_an_ask_that_both_take(steps: Any) -> None:
    assert contract.sent_problems(ASK, _ask(steps)) == []
    assert _core_takes(steps)


@pytest.mark.parametrize("steps", BAD)
def test_an_ask_that_both_refuse(steps: Any) -> None:
    assert contract.sent_problems(ASK, _ask(steps)) != []
    assert not _core_takes(steps)


def test_the_check_and_the_core_have_the_same_actions() -> None:
    assert set(contract.STEPS) == set(core_policy.ACTIONS)
    for action, keys in contract.STEPS.items():
        assert set(keys) == set(core_policy.ACTIONS[action].arguments), action


def test_a_stored_step_has_its_defaults_filled_in() -> None:
    for steps in GOOD:
        filled = core_policy.plan(steps, channel=core_policy.MCP, unconfirmed=False).steps
        assert contract.step_problems(filled, stored=True) == []
    assert contract.step_problems([TEST], stored=True) != []


def test_the_other_keys_of_an_ask() -> None:
    for key in ("source", "expected_digest", "steps"):
        body = _ask([TEST])
        del body[key]
        assert contract.sent_problems(ASK, body) != [], key
    for key in ("channel", "asked_by", "needs_person", "performer", "unconfirmed"):
        assert contract.sent_problems(ASK, {**_ask([TEST]), key: 1}) != [], key
    for key, to in [
        ("source", "x"),
        ("source", None),
        ("expected_digest", None),
        ("expected_digest", ""),
        ("expected_digest", 1),
        ("steps", None),
    ]:
        assert contract.sent_problems(ASK, {**_ask([TEST]), key: to}) != [], (key, to)
    # A step about no source has none to name.
    none = {"source": None, "expected_digest": None, "steps": [_step("check_index")]}
    assert contract.sent_problems(ASK, none) == []
    large = _ask(
        [_step("edit", settings={"a": "x" * 262_144}, schedule=None, reconcile_schedule=None)]
    )
    assert contract.sent_problems(ASK, large) != []
    assert contract.sent_problems(ASK, None) != []


def test_what_is_sent_with_a_decision() -> None:
    good = {"shown_digest": DIGEST, "shown_state": "0" * 64, "asked_at": AT}
    assert contract.sent_problems(CONFIRM, good) == []
    assert contract.sent_problems(CONFIRM, {**good, "shown_digest": None}) == []
    assert contract.sent_problems(CONFIRM, {**good, "shown_state": None}) == []
    for body in (
        *({key: each for key, each in good.items() if key != left} for left in good),
        {**good, "shown_state": ""},
        {**good, "shown_state": "A" * 64},
        {**good, "asked_at": None},
        {**good, "asked_at": "yesterday"},
        {**good, "shown_digest": ""},
        {**good, "number": 42},
        {},
    ):
        assert contract.sent_problems(CONFIRM, body) != [], body
    for action in ("reject", "withdraw"):
        request = f"POST {ONE}/{action}"
        assert contract.sent_problems(request, {}) == []
        assert contract.sent_problems(request, good) != []
        assert contract.sent_problems(request, {"reason": "x"}) != []
        assert contract.sent_problems(request, None) != []
    for request in (LIST, GET):
        assert contract.sent_problems(request, None) == []
        assert contract.sent_problems(request, {}) != []
    assert contract.sent_problems("GET api/other", None) != []
    assert contract.problems("GET api/other", 200, {}) != []
