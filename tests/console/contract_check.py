"""The console API's contract (``docs/work/M13-9.md`` decisions 23 and 24) as a check.

``problems(request, status, body)`` gives what is wrong with an answer, in words, or an empty list.
``request`` is the contract's own line, such as ``POST api/sources/{id}/approve``. The examples in
``tests/console/contract/`` pass it, and M13-5 and M13-6 run it on their real answers.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from tests.console import review_check

TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
DIGITS = re.compile(r"[0-9a-f]{64}")
CONSOLE = re.compile(r"console:[a-z][a-z0-9_]{0,63}")
STATES = ("draft", "on", "off", "removed")
CREDENTIAL_STATES = ("not_needed", "missing", "outdated", "unapproved", "ready")
KINDS = ("backfill", "incremental", "reconcile")
STATUSES = ("running", "succeeded", "failed")
CALLS = ("collections", "discover", "page", "sample")
FAILURES = (
    "timeout",
    "secret-unavailable",
    "fetch-refused",
    "contract-violation",
    "connector-error",
    "settings-refused",
    "root-refused",
)
OUTCOMES = (
    "evidence",
    "evidence-public",
    "unknown",
    "denied",
    "gone",
    "too-large",
    "secret-unavailable",
    "fetch-refused",
    "contract-violation",
    "connector-error",
    "settings-refused",
    "root-refused",
)
CODES = {
    404: ("not_found",),
    409: ("name_taken", "changed", "removed", "not_ready", "not_on", "credential_entry_off"),
    413: ("too_large",),
    422: ("invalid",),
}
FIELDS = (
    "name",
    "connector_type",
    "schedule",
    "reconcile_schedule",
    "settings",
    "value",
    "references",
)

Check = Callable[[Any], str | None]


def _of(kind: type | tuple[type, ...], what: str) -> Check:
    def check(value: Any) -> str | None:
        kinds = kind if isinstance(kind, tuple) else (kind,)
        return None if type(value) in kinds else f"is not {what}"

    return check


def _match(pattern: re.Pattern[str], what: str) -> Check:
    def check(value: Any) -> str | None:
        ok = type(value) is str and pattern.fullmatch(value) is not None
        return None if ok else f"is not {what}"

    return check


def _one_of(values: tuple[str, ...]) -> Check:
    return lambda value: None if value in values else "is not one of its values"


def _or_null(check: Check) -> Check:
    return lambda value: None if value is None else check(value)


def _counts(keys: tuple[str, ...] | None = None) -> Check:
    def check(value: Any) -> str | None:
        if type(value) is not dict:
            return "is not an object of counts"
        if not all(type(each) is int and each >= 0 for each in value.values()):
            return "holds something other than a count"
        return "has an unknown key" if keys is not None and set(value) - set(keys) else None

    return check


text = _of(str, "text")
filled = _match(re.compile(r"(?s).+"), "text that is not empty")
flag = _of(bool, "true or false")
number = _of(int, "a whole number")
time = _match(TIME, "a UTC time")
array = _of(list, "a list")
obj = _of(dict, "an object")
state = _match(DIGITS, "64 hexadecimal characters")

RUN: dict[str, Check] = {
    "kind": _one_of(KINDS),
    "status": _one_of(STATUSES),
    "started_at": time,
    "finished_at": _or_null(time),
    "error_class": _or_null(filled),
}
SOURCE: dict[str, Check] = {
    "id": _match(UUID, "a UUID"),
    "name": filled,
    "connector_type": filled,
    "state": _one_of(STATES),
    "removed_at": _or_null(time),
    "schedule": _or_null(filled),
    "reconcile_schedule": _or_null(filled),
    "next_sync_at": _or_null(time),
    "next_reconcile_at": _or_null(time),
    "credential_state": _one_of(CREDENTIAL_STATES),
    "last_sync": _or_null(obj),
    "last_reconcile": _or_null(obj),
    "last_sync_success_at": _or_null(time),
    "last_reconcile_success_at": _or_null(time),
    "settings_digest": _or_null(filled),  # null: they cannot be read, or removed
    "source_state": _or_null(state),  # null with the digest
    "unconfirmed": flag,  # no person has confirmed the settings
}
DETAIL: dict[str, Check] = {
    **SOURCE,
    "settings": obj,
    "settings_digest": filled,
    "source_state": state,
    "references": array,
    "approved_names": array,
    "review": obj,
    "credentials_left": flag,
    "runs": array,
    "runs_limit": number,
}
REPORT: dict[str, Check] = {
    "passed": flag,
    "failed_call": _or_null(_one_of(CALLS)),
    "failed_code": _or_null(_one_of(FAILURES)),
    "failed_setting": _or_null(filled),
    "collections": _or_null(number),
    "items": _counts(),
    "refused": _counts(),
    "changes": _counts(),
    "complete": _or_null(flag),
    "next_checkpoint": _or_null(flag),
    "sampled": _or_null(number),
    "outcomes": _counts(OUTCOMES),
    "fetched_bytes": _or_null(number),
}


def _keys(value: Any, checks: dict[str, Check], where: str) -> list[str]:
    if type(value) is not dict:
        return [f"{where} is not an object"]
    found = [f"{where} has no key {key}" for key in checks if key not in value]
    found += [f"{where} has the unknown key {key}" for key in value if key not in checks]
    for key, check in checks.items():
        wrong = check(value[key]) if key in value else None
        if wrong is not None:
            found.append(f"{where}.{key} {wrong}")
    return found


def _source(value: Any, checks: dict[str, Check], where: str) -> list[str]:
    found = _keys(value, checks, where)
    if found:
        return found
    for key in ("last_sync", "last_reconcile"):
        if value[key] is not None:
            found += _keys(value[key], RUN, f"{where}.{key}")
    if value["settings_digest"] is None and value["credential_state"] != "outdated":
        found.append(f"{where}.settings_digest is null for settings that can be read")
    if (value["settings_digest"] is None) != (value["source_state"] is None):
        found.append(f"{where}.source_state does not fit settings_digest")
    if (value["state"] == "removed") != (value["removed_at"] is not None):
        found.append(f"{where}.removed_at does not fit the state")
    for key, schedule in (
        ("next_sync_at", "schedule"),
        ("next_reconcile_at", "reconcile_schedule"),
    ):
        if value[key] is not None and (value["state"] != "on" or value[schedule] is None):
            found.append(f"{where}.{key} is given without a schedule that runs")
    return found


def _names(settings: Any) -> set[str]:
    if type(settings) is list:
        return {name for each in settings for name in _names(each)}
    if type(settings) is not dict:
        return set()
    names: set[str] = set()
    for key, value in settings.items():
        if key.endswith("_ref") and type(value) is str:
            names.add(value)
        else:
            names |= _names(value)
    return names


def review_problems(value: Any, names: list[str]) -> list[str]:
    """The look at the settings, which names their credentials and no other."""
    found = review_check.review(value)
    if not found and (
        [each["name"] for each in value["credentials"]] != names[: review_check.MOST["credentials"]]
        or value["credentials_more"] != max(0, len(names) - review_check.MOST["credentials"])
    ):
        found.append("review.credentials are not the names of the settings")
    return found


REFERENCE: dict[str, Check] = {
    "name": filled,
    "stored": _or_null(flag),
    "stored_at": _or_null(time),
}


def _detail(value: Any, where: str) -> list[str]:
    found = _source(value, DETAIL, where)
    if found:
        return found
    for place, run in enumerate(value["runs"]):
        found += _keys(run, RUN, f"{where}.runs[{place}]")
    names = []
    for place, each in enumerate(value["references"]):
        wrong = _keys(each, REFERENCE, f"references[{place}]")
        if wrong:
            return found + wrong
        names.append(each["name"])
        if (CONSOLE.fullmatch(each["name"]) is None) != (each["stored"] is None):
            found.append(f"references[{place}].stored does not fit the name")
        if (each["stored_at"] is not None) != (each["stored"] is True):
            found.append(f"references[{place}].stored_at does not fit stored")
    if names != sorted(_names(value["settings"])):
        found.append(f"{where}.references are not the sorted names of the settings")
    if any(name.startswith("ui.") for name in names):
        found.append(f"{where}.references show a stored name")
    approved = value["approved_names"]
    texts = all(type(each) is str and each for each in approved)
    if not texts or approved != sorted(set(approved)):
        return [*found, f"{where}.approved_names are not sorted names"]
    if any(name.startswith("ui.") for name in approved):
        found.append(f"{where}.approved_names show a stored name")
    if value["credential_state"] == "ready" and not set(names) <= set(approved):
        found.append(f"{where}.approved_names do not cover a source that is ready")
    if (value["credential_state"] == "not_needed") != (not names):
        found.append(f"{where}.credential_state does not fit the references")
    found += [f"{where}.{each}" for each in review_problems(value["review"], names)]
    if len(value["runs"]) > value["runs_limit"]:
        found.append(f"{where}.runs are more than runs_limit")
    if not found and value["runs"] != sorted(
        value["runs"], key=lambda run: run["started_at"], reverse=True
    ):
        found.append(f"{where}.runs are not newest first")
    if value["credentials_left"] and value["state"] != "removed":
        found.append(f"{where}.credentials_left is true for a source that is not removed")
    return found


def _detail_answer(body: Any) -> list[str]:
    checks = {"now": time, "credential_entry": flag, "source": obj}
    return _keys(body, checks, "answer") or _detail(body["source"], "source")


def _list_answer(body: Any) -> list[str]:
    checks = {"now": time, "credential_entry": flag, "connector_types": array, "sources": array}
    found = _keys(body, checks, "answer")
    if found:
        return found
    types, sources = body["connector_types"], body["sources"]
    if not all(type(each) is str for each in types) or types != sorted(types):
        found.append("connector_types are not sorted text")
    for place, source in enumerate(sources):
        found += _source(source, SOURCE, f"sources[{place}]")
    if not found and [each["name"] for each in sources] != sorted(each["name"] for each in sources):
        found.append("sources are not by name")
    return found


def _check_answer(body: Any) -> list[str]:
    checks = {"now": time, "exists": flag, "references": array, "warnings": array, "review": obj}
    found = _keys(body, checks, "answer")
    if found:
        return found
    names = body["references"]
    if not all(type(each) is str for each in names) or names != sorted(set(names)):
        return ["references are not sorted names"]
    if any(name.startswith("ui.") for name in names):
        found.append("references show a stored name")
    if not all(type(each) is str and each for each in body["warnings"]):
        found.append("warnings are not texts")
    return found + review_problems(body["review"], names)


def _report_answer(body: Any) -> list[str]:
    found = _keys(body, {"now": time, "report": obj}, "answer")
    if found:
        return found
    report = body["report"]
    found = _keys(report, REPORT, "report")
    if not found and report["passed"] and (report["failed_call"] or report["failed_code"]):
        found.append("report passed with a failure")
    return found


def _sync_answer(body: Any) -> list[str]:
    return _keys(body, {"now": time, "queued": flag}, "answer")


def _refusal(status: int, body: Any) -> list[str]:
    found = _keys(body, {"error": obj}, "answer")
    checks = {
        "code": _one_of(CODES[status]),
        "field": _or_null(_one_of(FIELDS)),
        "message": filled,
    }
    return found or _keys(body["error"], checks, "error")


ANSWERS: dict[str, tuple[int, Callable[[Any], list[str]]]] = {
    "GET api/sources": (200, _list_answer),
    "GET api/sources/{id}": (200, _detail_answer),
    "POST api/sources": (201, _detail_answer),
    "POST api/sources/check": (200, _check_answer),
    "PUT api/sources/{id}": (200, _detail_answer),
    "PUT api/sources/{id}/credentials/{field}": (200, _detail_answer),
    "POST api/sources/{id}/approve": (200, _detail_answer),
    "POST api/sources/{id}/unapprove": (200, _detail_answer),
    "POST api/sources/{id}/test": (200, _report_answer),
    "POST api/sources/{id}/enable": (200, _detail_answer),
    "POST api/sources/{id}/disable": (200, _detail_answer),
    "POST api/sources/{id}/sync": (202, _sync_answer),
    "DELETE api/sources/{id}": (200, _detail_answer),
}


def problems(request: str, status: int, body: Any) -> list[str]:
    """What is wrong with this answer to ``request``, or an empty list."""
    if request not in ANSWERS:
        return [f"{request} is not a request of the contract"]
    expected, check = ANSWERS[request]
    if status in CODES:
        return _refusal(status, body)
    if status != expected:
        return [f"status {status} is not one of the contract"]
    return check(body)


def problems_of(request: str, status: int, data: bytes) -> list[str]:
    """The same for the bytes of a real answer."""
    try:
        return problems(request, status, json.loads(data.decode("utf-8")))
    except ValueError:
        return ["the answer is not JSON in UTF-8"]
