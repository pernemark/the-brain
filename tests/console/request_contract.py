"""The contract of the operator requests (``docs/work/M13-18.md``, "The contract") as a check.

``problems(request, status, body)`` gives what is wrong with an answer, in words, or an empty list;
``sent_problems(request, body)`` the same for what a client sends. ``request`` is the contract's own
line, such as ``POST api/requests/{number}/confirm``.

The tables of the contract are held here, and ``test_request_contract.py`` compares them with the
document. The check of a step is written from the table "Steps" and does not call
``brain.core.operator_request_policy``: two readings of one table find a mistake.

A key that the contract does not have is a problem too, at every depth, since the server must not
give one: it could be a setting where none belongs. An item that adds a key adds it here.
"""

from __future__ import annotations

import functools
import json
import math
import re
from collections.abc import Callable
from typing import Any

from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_names_policy import is_field, is_reserved
from tests.console import contract_check as console
from tests.console.contract_check import (
    CONSOLE,
    UUID,
    Check,
    _keys,
    _names,
    _one_of,
    _or_null,
    filled,
    flag,
    number,
    obj,
    text,
    time,
)

STATES = (
    "waiting",
    "queued",
    "running",
    "done",
    "failed",
    "rejected",
    "withdrawn",
    "expired",
    "lost",
)
# "202 RequestAnswer, state queued or already further"
CONFIRMED = ("queued", "running", "done", "failed", "expired", "lost")
CHANNELS = ("mcp", "console")
WHY_NOT = ("state", "asker_off", "removed", "unreadable", "changed", "invalid", "not_counted")
OUTCOMES = ("done", "failed", "not_started", "unknown")
SINCE = ("same", "changed", "unknown")
KINDS = ("added", "removed", "changed")
FAILED_CODES = (
    "changed",
    "removed",
    "not_ready",
    "credential_entry_off",
    "invalid",
    "test_failed",
    "changed_since",
    "busy",
    "gave_way",
    "not_allowed",
    "not_confirmed",
    "stopped",
    "unavailable",
    "error",
    "source_off",
    "incomplete",
    "no_window",
    "clocks_differ",
    "refused",
    "not_counted",
    "window_changed",
    "current_revision",
    "too_young",
    "list_changed",
    "index_behind",
    "too_many",
)
FIELDS = (
    "source",
    "expected_digest",
    "steps",
    "shown_digest",
    "shown_state",
    "asked_at",
    "state",
    "before",
    "limit",
)

ONE = "api/requests/{number}"
# The table of the requests: who may send it, how many bytes, and the status of the answer.
REQUESTS: dict[str, tuple[tuple[str, ...], int | None, int]] = {
    "POST api/requests": (("mcp",), 256 * 1024, 201),
    "GET api/requests": (("mcp", "console"), None, 200),
    f"GET {ONE}": (("mcp", "console"), None, 200),
    f"POST {ONE}/confirm": (("console",), 4 * 1024, 202),
    f"POST {ONE}/reject": (("console",), 4 * 1024, 200),
    f"POST {ONE}/withdraw": (("mcp",), 4 * 1024, 200),
}

# The table of the refusals, by what is being done.
NOT_FOUND = ("not_found",)
ASKING = ("changed", "removed", "credential_entry_off", "already_waiting", "too_many_requests")
CONFIRMING = (
    "asker_off",
    "not_counted",
    "changed",
    "removed",
    "not_ready",
    "credential_entry_off",
    "expired",
    "already_decided",
)
REJECTING = ("expired", "already_decided")
WITHDRAWING = (*REJECTING, "not_yours")
TOO_LARGE = ("too_large",)
INVALID = ("invalid",)


def _posted(conflicts: tuple[str, ...]) -> dict[int, tuple[str, ...]]:
    return {404: NOT_FOUND, 409: conflicts, 413: TOO_LARGE, 422: INVALID}


CODES: dict[str, dict[int, tuple[str, ...]]] = {
    "POST api/requests": _posted(ASKING),
    "GET api/requests": {422: INVALID},
    f"GET {ONE}": {404: NOT_FOUND, 422: INVALID},
    f"POST {ONE}/confirm": _posted(CONFIRMING),
    f"POST {ONE}/reject": _posted(REJECTING),
    f"POST {ONE}/withdraw": _posted(WITHDRAWING),
}

# The table "Steps": the keys of each action beside ``action``, with their bounds and defaults.
NO_DEFAULT: Any = object()
# key: lowest, highest, default, whether null is a value.
BOUNDS: dict[str, tuple[int, int, Any, bool]] = {
    "sample": (1, 20, 5, False),
    "timeout_seconds": (1, 900, 120, False),
    "lock_wait_seconds": (1, 86_400, 600, False),
    "grace_seconds": (0, 3_600, None, True),
}
MAX_NAMES = 64
MAX_EXTERNAL_ID = 2_048
MAX_STEPS = 4
# These go together in this order, each at most once; every other stands alone.
TOGETHER = ("credentials", "approve", "test", "enable")
_OPERATOR = re.compile(r"[a-z][a-z0-9-]{0,31}")


def _storable(value: Any) -> bool:
    """JSON that UTF-8 and the database can hold: no NUL, no lone surrogate, no number that is not
    finite, in keys as well."""
    left = [value]
    while left:
        item = left.pop()
        if type(item) is dict:
            left.extend([*item.keys(), *item.values()])
        elif type(item) is list:
            left.extend(item)
        elif type(item) is str:
            if "\x00" in item or any("\ud800" <= each <= "\udfff" for each in item):
                return False
        elif type(item) is float:
            if not math.isfinite(item):
                return False
        elif not (item is None or type(item) in (bool, int)):
            return False
    return True


def _between(key: str) -> Callable[[Any], bool]:
    low, high, _, or_null = BOUNDS[key]
    return lambda value: (
        (or_null and value is None) or (type(value) is int and low <= value <= high)
    )


def _name_list(check: Callable[[Any], bool]) -> Callable[[Any], bool]:
    return lambda value: (
        type(value) is list
        and 1 <= len(value) <= MAX_NAMES
        and all(type(each) is str and check(each) for each in value)
        and len(set(value)) == len(value)
    )


def _is_reference(value: str) -> bool:
    if value.startswith("console:"):
        return is_field(value.removeprefix("console:"))
    return is_secret_name(value) and not is_reserved(value)


def _external_id(value: Any) -> bool:
    return type(value) is str and _storable(value) and 1 <= len(value.encode()) <= MAX_EXTERNAL_ID


def _schedule(value: Any) -> bool:
    return value is None or (type(value) is str and _storable(value))


def _numbers(*keys: str) -> dict[str, tuple[Callable[[Any], bool], Any]]:
    return {key: (_between(key), BOUNDS[key][2]) for key in keys}


def _is_flag(value: Any) -> bool:
    return type(value) is bool


def _is_operator(value: Any) -> bool:
    return type(value) is str and _OPERATOR.fullmatch(value) is not None


def _is_digest(value: Any) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _scope(value: Any) -> bool:
    return (
        type(value) is list
        and all(type(each) is str and each != "" and _storable(each) for each in value)
        and len(set(value)) == len(value)
    )


Arguments = dict[str, tuple[Callable[[Any], bool], Any]]
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _is_source(value: Any) -> bool:
    return type(value) is str and _UUID.fullmatch(value) is not None


def _is_revisions(value: Any) -> bool:
    return value is None or (
        type(value) is list
        and 1 <= len(value) <= 100
        and all(_is_source(each) for each in value)
        and len(set(value)) == len(value)
    )


_FLAG: tuple[Callable[[Any], bool], Any] = (_is_flag, NO_DEFAULT)
_COLLECTION: Arguments = {"collection": (_external_id, NO_DEFAULT)}
_NAME: Arguments = {"name": (_is_operator, NO_DEFAULT)}
# An identity's name has the form of an operator's; ``expected_digest``: of what it held.
_AS_READ: Arguments = {**_NAME, "expected_digest": (_is_digest, NO_DEFAULT)}
_ITEM: Arguments = {"source": (_is_source, NO_DEFAULT), "item": (_external_id, NO_DEFAULT)}
STEPS: dict[str, Arguments] = {
    "credentials": {"fields": (_name_list(is_field), NO_DEFAULT)},
    "approve": {"references": (_name_list(_is_reference), NO_DEFAULT)},
    "test": _numbers("sample", "timeout_seconds"),
    "enable": {},
    "edit": {
        "settings": (lambda value: type(value) is dict and _storable(value), NO_DEFAULT),
        "schedule": (_schedule, NO_DEFAULT),
        "reconcile_schedule": (_schedule, NO_DEFAULT),
    },
    "remove": {},
    "retire": _COLLECTION,
    "reinstate": _COLLECTION,
    "operator_add": _NAME,
    "operator_enable": _NAME,
    "operator_disable": _NAME,
    "identity_add": _NAME,
    "identity_enable": _AS_READ,
    "identity_set_sources": {**_AS_READ, "sources": (_scope, NO_DEFAULT)},
    "identity_set_principals": {**_AS_READ, "principals": (_scope, NO_DEFAULT)},
    "reindex": {},
    "check_index": {},
    "rebuild_index": _numbers("lock_wait_seconds", "grace_seconds"),
    "count_purge": {},
    "purge": {},
    "count_revisions": _ITEM,
    "remove_revisions": {
        **_ITEM,
        "revisions": (_is_revisions, NO_DEFAULT),
        "expected_digest": (_is_digest, NO_DEFAULT),
    },
    "check_content_store": {},
    "ensure_bucket": {},
    "repair_content_store": {"allow_missing": _FLAG, "allow_unknown": _FLAG},
}


def _combination(actions: list[str]) -> bool:
    """Whether these actions, all of the table, go together in this order."""
    return len(actions) == 1 or actions == [each for each in TOGETHER if each in actions]


def _step_problems(step: Any, where: str, *, stored: bool) -> list[str]:
    """``stored``: a request that is held has its defaults filled in; an ask may leave them out."""
    action = step.get("action") if type(step) is dict else None
    if type(action) is not str or action not in STEPS:
        return [f"{where} has no action of the table"]
    keys = STEPS[action]
    found = [f"{where} has the unknown key {key}" for key in step if key not in (*keys, "action")]
    for key, (check, default) in keys.items():
        if key not in step:
            if stored or default is NO_DEFAULT:
                found.append(f"{where} has no key {key}")
        elif not check(step[key]):
            found.append(f"{where}.{key} is out of its bounds")
    return found


def step_problems(steps: Any, *, stored: bool = False) -> list[str]:
    """What is wrong with the steps of a request, by the table "Steps"."""
    if type(steps) is not list or not 1 <= len(steps) <= MAX_STEPS:
        return ["steps are not one to four steps"]
    found: list[str] = []
    for place, step in enumerate(steps):
        found += _step_problems(step, f"steps[{place}]", stored=stored)
    if not found and not _combination([step["action"] for step in steps]):
        found.append("steps do not go together in this order")
    return found


# --- What is sent ----------------------------------------------------------------------------


def _source_id(value: Any) -> str | None:
    ok = type(value) is str and UUID.fullmatch(value) is not None
    return None if ok else "is not a UUID"


ASK: dict[str, Check] = {
    "source": _or_null(_source_id),
    "expected_digest": _or_null(filled),
    "steps": console.array,
}
CONFIRM: dict[str, Check] = {
    "shown_digest": _or_null(filled),
    "shown_state": _or_null(console.state),
    "asked_at": time,
}


def sent_problems(request: str, body: Any) -> list[str]:
    """What is wrong with what is sent with ``request``; ``body`` is None for no body."""
    if request not in REQUESTS:
        return [f"{request} is not a request of the contract"]
    limit = REQUESTS[request][1]
    if limit is None:
        return [] if body is None else [f"{request} takes no body"]
    if not _storable(body):
        return ["the body is not JSON in UTF-8 that can be stored"]
    if len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()) > limit:
        return ["the body is too large"]
    if request == "POST api/requests":
        found = _keys(body, ASK, "body")
        if found:
            return found
        found = step_problems(body["steps"])
        if not found and body["steps"][0]["action"] in TOGETHER:
            found += [
                f"body.{key} is null for steps that are about a source"
                for key in ("source", "expected_digest")
                if body[key] is None
            ]
        return found
    return _keys(body, CONFIRM if request.endswith("/confirm") else {}, "body")


# --- What is answered ------------------------------------------------------------------------


def _request_number(value: Any) -> str | None:
    """``[1-9][0-9]{0,17}``."""
    return None if type(value) is int and 1 <= value < 10**18 else "is not the number of a request"


def _count(value: Any) -> str | None:
    return None if type(value) is int and value >= 0 else "is not a count"


def _list_of(check: Callable[[Any], bool], what: str) -> Check:
    return lambda value: (
        None if type(value) is list and all(check(each) for each in value) else f"is not {what}"
    )


LINE: dict[str, Check] = {
    "number": _request_number,
    "state": _one_of(STATES),
    "channel": _one_of(CHANNELS),
    "asked_by": filled,
    "asked_at": time,
    "expires_at": _or_null(time),
    "needs_person": flag,
    "decided_by": _or_null(filled),
    "decided_at": _or_null(time),
    "started_at": _or_null(time),
    "finished_at": _or_null(time),
    "source": _or_null(obj),
    "actions": _list_of(lambda each: type(each) is str, "a list of names"),
    "failed_code": _or_null(_one_of(FAILED_CODES)),
}
LINE_SOURCE: dict[str, Check] = {
    "id": _source_id,
    "name": filled,
    "connector_type": filled,
    "state": _one_of(console.STATES),
}
# The keys that a RequestDetail has beside those of a RequestLine.
DETAIL: dict[str, Check] = {
    "steps": console.array,
    "settings_digest": _or_null(filled),
    "source_state": _or_null(console.state),
    "confirmable": flag,
    "why_not": _or_null(_one_of(WHY_NOT)),
    "asker_off": flag,
    "credentials": console.array,
    "source_detail": _or_null(obj),
    "proposed": _or_null(obj),
    "result": _or_null(obj),
}
CREDENTIAL: dict[str, Check] = {
    "name": filled,
    "field": _or_null(filled),
    "stored": _or_null(flag),
    "stored_at": _or_null(time),
    "settings_since": _one_of(SINCE),
    "asked": flag,
}
STEP_RESULT: dict[str, Check] = {
    "action": filled,
    "outcome": _one_of(OUTCOMES),
    "code": _or_null(_one_of(FAILED_CODES)),
    "report": _or_null(obj),
}


def _shown_actions(steps: list[Any]) -> list[str]:
    """The names in ``actions``: a step without one is left out, and one that is no text stands as
    its text (``docs/work/M13-29.md``, amendment 3, point 3)."""
    found = [step.get("action") if type(step) is dict else None for step in steps]
    return [
        each if type(each) is str else json.dumps(each, separators=(", ", ": "))
        for each in found
        if each is not None
    ]


def _unknown_shape(detail: dict[str, Any]) -> list[str]:
    """What is wrong with "a stored request whose steps this version does not know": it is shown in
    every state, and nobody can confirm it."""
    found = []
    if not 1 <= len(detail["steps"]) <= MAX_STEPS:
        found.append("steps are not one to four steps")
    if detail["actions"] != _shown_actions(detail["steps"]):
        found.append("actions are not the names of the steps in order")
    if detail["confirmable"]:
        found.append("confirmable is true for steps that are not known")
    if detail["state"] == "waiting" and detail["why_not"] != _first_before_invalid(detail):
        found.append("why_not is not the first that fits steps that are not known")
    if detail["proposed"] is not None:
        found.append("proposed is given for steps that are not known")
    return found


def _first_before_invalid(detail: dict[str, Any]) -> str:
    """The ``why_not`` of a request that waits and whose steps are not known."""
    if detail["asker_off"]:
        return "asker_off"
    source, digest, shown = detail["source"], detail["settings_digest"], detail["source_detail"]
    if source is not None:
        if source["state"] == "removed":
            return "removed"
        if digest is not None and shown is None:
            return "unreadable"
        if digest is not None and shown.get("settings_digest") != digest:
            return "changed"
    return "invalid"


def _state_problems(line: dict[str, Any], where: str) -> list[str]:
    """Which keys are null in which state."""
    state, person = line["state"], line["needs_person"]
    found = []
    given: dict[str, bool] = {
        "expires_at": state in ("waiting", "queued"),
        "started_at": state in ("running", "done", "failed", "lost"),
        "finished_at": state in ("done", "failed"),
        "failed_code": state == "failed",
    }
    if state in ("waiting", "rejected", "withdrawn") and not person:
        found.append(f"{where}.needs_person is false for a request that {state} has waited")
    # Who confirmed or rejected. A request that expired had been confirmed or had not.
    decided = {"waiting": False, "withdrawn": False, "rejected": True}.get(state, person)
    if state == "expired" and person:
        decided = line["decided_by"] is not None
    given["decided_by"] = given["decided_at"] = decided
    found += [
        f"{where}.{key} is {'null' if wanted else 'given'} in the state {state}"
        for key, wanted in given.items()
        if (line[key] is None) == wanted
    ]
    return found


def _line(value: Any, where: str, checks: dict[str, Check]) -> list[str]:
    found = _keys(value, checks, where)
    if found:
        return found
    if value["source"] is not None:
        found += _keys(value["source"], LINE_SOURCE, f"{where}.source")
    return found + _state_problems(value, where)


def _line_actions(line: dict[str, Any], where: str) -> list[str]:
    """For a line alone: names of the table go together. A name that is not of the table is that
    of a stored request whose shape is not known."""
    actions = line["actions"]
    if actions and all(each in STEPS for each in actions) and not _combination(actions):
        return [f"{where}.actions do not go together in this order"]
    return []


def _message(value: Any, number_: int) -> list[str]:
    """One sentence for the state, with the number in it and no other value."""
    wrong = filled(value)
    if wrong is None and re.findall(r"\d+", value) != [str(number_)]:
        wrong = "does not have the number of the request and no other"
    return [] if wrong is None else [f"answer.message {wrong}"]


def _source_detail(value: dict[str, Any], now: str) -> list[str]:
    """The console's own check of a ``Detail``."""
    answer = {"now": now, "credential_entry": True, "source": value}
    return console.problems("GET api/sources/{id}", 200, answer)


def _credentials(detail: dict[str, Any], unknown_shape: bool) -> list[str]:
    credentials = detail["credentials"]
    found: list[str] = []
    fields = {
        field
        for step in detail["steps"]
        if not unknown_shape and step["action"] == "credentials"
        for field in step["fields"]
    }
    for place, each in enumerate(credentials):
        where = f"credentials[{place}]"
        wrong = _keys(each, CREDENTIAL, where)
        if wrong:
            return found + wrong
        name = each["name"]
        if CONSOLE.fullmatch(name):
            if each["field"] != name.removeprefix("console:") or each["stored"] is None:
                found.append(f"{where}: field and stored do not fit the name")
            if (each["stored_at"] is not None) != (each["stored"] is True):
                found.append(f"{where}.stored_at does not fit stored")
        elif not (is_secret_name(name) and not is_reserved(name)):
            found.append(f"{where}.name is none of a credential")
        elif any(each[key] is not None for key in ("field", "stored", "stored_at")):
            found.append(f"{where}: a file of the deployment has no field and nothing stored")
        if each["asked"] != (each["field"] is not None and each["field"] in fields):
            found.append(f"{where}.asked does not fit the steps")
    # By name, at most 64: the names of the settings, which are there when credentials are.
    settings = detail["source_detail"]["settings"]
    if [each["name"] for each in credentials] != sorted(_names(settings))[:MAX_NAMES]:
        found.append("credentials are not the names of the settings, by name")
    return found


def _change(value: Any, where: str) -> list[str]:
    checks: dict[str, Check] = {
        "where": lambda each: None if type(each) is str and len(each) <= 512 else "is too long",
        "kind": _one_of(KINDS),
        "before": lambda _: None,
        "after": lambda _: None,
    }
    return _keys(value, checks, where)


def _proposed(value: dict[str, Any]) -> list[str]:
    """What an ``edit`` proposes. ``review`` is that of a source's ``Detail``."""
    checks: dict[str, Check] = {
        "settings": obj,
        "schedule": _or_null(text),
        "reconcile_schedule": _or_null(text),
        "review": obj,
        "changes": console.array,
        "changes_more": _count,
    }
    found = _keys(value, checks, "proposed")
    if found:
        return found
    if len(value["changes"]) > 200:
        found.append("proposed.changes are more than 200")
    for place, change in enumerate(value["changes"]):
        found += _change(change, f"proposed.changes[{place}]")
    names = sorted(_names(value["settings"]))
    return found + [f"proposed.{each}" for each in console.review_problems(value["review"], names)]


COLLECTION_ACTIONS = ("retire", "reinstate")
OPERATOR_ACTIONS = ("operator_add", "operator_enable", "operator_disable")


def _collection_proposed(value: dict[str, Any]) -> list[str]:
    checks: dict[str, Check] = {"collection": _or_null(obj), "window_seconds": _or_null(_count)}
    found = _keys(value, checks, "proposed")
    if found or value["collection"] is None:
        return found
    of: dict[str, Check] = {
        "external_id": filled,
        "name": text,
        "state": _one_of(("live", "retired")),
        "retired_since": _or_null(time),
        "items": _count,
    }
    collection = value["collection"]
    found = _keys(collection, of, "proposed.collection")
    if not found and (collection["state"] == "retired") == (collection["retired_since"] is None):
        found.append("proposed.collection.retired_since does not fit the state")
    return found


def _operator_proposed(value: dict[str, Any]) -> list[str]:
    found = _keys(value, {"identity": obj}, "proposed")
    of: dict[str, Check] = {
        "name": filled,
        "state": _one_of(("enabled", "disabled", "absent")),
        "principals": _count,
        "sources": _count,
        "listed": flag,
    }
    return found or _keys(value["identity"], of, "proposed.identity")


READER_ACTIONS = (
    *("identity_add", "identity_enable", "identity_set_sources", "identity_set_principals"),
)
READER_REFUSALS = (
    *("unknown", "operator", "exists", "changed", "removed", "no_source", "invalid"),
)


def _texts(value: Any) -> str | None:
    ok = type(value) is list and all(type(each) is str for each in value)
    return None if ok else "is not a list of texts"


def _reading_proposed(value: dict[str, Any]) -> list[str]:
    found = _keys(value, {"reading": obj}, "proposed")
    if found:
        return found
    reading = value["reading"]
    of: dict[str, Check] = {
        "name": filled,
        "state": _one_of(("enabled", "disabled", "absent")),
        "current": flag,
        "principals": _or_null(_texts),
        "principal_count": _count,
        "sources": console.array,
        "adds": obj,
        "takes": obj,
    }
    found = _keys(reading, of, "proposed.reading")
    if found:
        return found
    source: dict[str, Check] = {"name": text, "state": _one_of(("on", "off", "removed"))}
    for place, each in enumerate(reading["sources"]):
        found += _keys(each, source, f"proposed.reading.sources[{place}]")
    for side in ("adds", "takes"):
        of_side: dict[str, Check] = {"sources": _texts, "principals": _or_null(_texts)}
        found += _keys(reading[side], of_side, f"proposed.reading.{side}")
    return found


def _class_name(value: Any) -> str | None:
    return None if type(value) is str and value.isidentifier() else "is not a class name"


# The reports of M13-21 and M13-22, by key; a mapping stands for an object with these keys.
_CHECKED_COUNTS = ("objects", "rows", "adopted", "lost_results", "lost_sources", "lost_unused",
                   "foreign")  # fmt: skip
_CHECKED: dict[str, Any] = {
    "counts": dict.fromkeys(_CHECKED_COUNTS, _count),
    "refused": _list_of(
        lambda each: each in ("too_many_missing", "too_many_unknown"), "a list of refusals"
    ),
}
_DUE = ("removed", "retired", "deleted")
_TOTALS = ("indexes", *_DUE, "collections", "relationships", "repositories", "waiting", "mirrors",
           "records", "blobs")  # fmt: skip
_STOPPED: dict[str, Check] = {
    "step": filled,
    "state": _one_of(("busy", "failed")),
    "error_type": _class_name,
    "source_id": _or_null(filled),
}
_INDEX_STATES = ("ok", "no_index", "stale", "pending", "count")
JOB_REPORTS: dict[str, dict[str, Any]] = {
    "reindex": {"job_id": filled},
    "check_index": {
        "state": _one_of(_INDEX_STATES),
        "index": _or_null(filled),
        "documents": _count,
        "indexed": _count,
        "pending": _count,
    },
    "rebuild_index": {
        "index": filled,
        **dict.fromkeys(("replaced", "sources", "items", "documents", "catch_up_failed"), _count),
    },
    "count_purge": {"window_seconds": _count, "due": dict.fromkeys(_DUE, _count)},
    "purge": {
        "window_seconds": _count,
        "totals": dict.fromkeys(_TOTALS, _count),
        "stopped": console.array,
        "stopped_more": _count,
    },
    "check_content_store": _CHECKED,
    "ensure_bucket": {},
    "repair_content_store": _CHECKED,
    "count_revisions": {
        "source": filled,
        "item": filled,
        "revisions": console.array,
        "more": _count,
        "digest": filled,
    },
    "remove_revisions": {
        "source": filled,
        "item": filled,
        "removed": console.array,
        "unfinished": console.array,
        "held_elsewhere": _count,
        "waits_until": _or_null(time),
        "waits_for": _or_null(filled),
    },
}


def _object_problems(value: Any, checks: dict[str, Any], where: str) -> list[str]:
    plain = {key: obj if isinstance(of, dict) else of for key, of in checks.items()}
    found = _keys(value, plain, where)
    if not found:
        for key, of in checks.items():
            if isinstance(of, dict):
                found += _object_problems(value[key], of, f"{where}.{key}")
    return found


def job_report_problems(action: str, report: Any) -> list[str]:
    """What is wrong with the report of a step of this action that was carried out."""
    found = _object_problems(report, JOB_REPORTS[action], "report")
    if not found and action == "purge":
        for place, each in enumerate(report["stopped"]):
            found += _keys(each, _STOPPED, f"report.stopped[{place}]")
    return found


def _job_proposed(action: str, value: dict[str, Any]) -> list[str]:
    """What is proposed for a purge or a repair: the console's window, and the last count or
    check that is done (``docs/work/M13-33.md`` decision 3)."""
    key, of = (
        ("last_count", "count_purge")
        if action == "purge"
        else ("last_check", "check_content_store")
    )
    checks: dict[str, Check] = {key: _or_null(obj)}
    if action == "purge":
        checks["window_seconds"] = _or_null(_count)
    found = _keys(value, checks, "proposed")
    if found or value[key] is None:
        return found
    found = _keys(value[key], {"finished_at": time, "report": obj}, f"proposed.{key}")
    return found or job_report_problems(of, value[key]["report"])


def _anything(value: Any) -> str | None:
    return None


def _revisions_proposed(value: dict[str, Any]) -> list[str]:
    """What is proposed for a removal of earlier revisions (``docs/work/M12-111.md`` decision 5):
    the name of the source, what the step asks for, and the last count of the item."""
    checks: dict[str, Check] = {
        "source_name": _or_null(filled),
        "revisions": obj,
        "last_count": _or_null(obj),
    }
    found = _keys(value, checks, "proposed")
    if found:
        return found
    of: dict[str, Check] = dict.fromkeys(
        ("source", "item", "revisions", "expected_digest"), _anything
    )
    found = _keys(value["revisions"], of, "proposed.revisions")
    if found or value["last_count"] is None:
        return found
    found = _keys(value["last_count"], {"finished_at": time, "report": obj}, "proposed.last_count")
    return found or job_report_problems("count_revisions", value["last_count"]["report"])


def _proposal(detail: dict[str, Any]) -> list[str]:
    """``proposed``, of the form of the one action of a request that has it; and nothing is
    confirmable that is not there whole (``docs/work/M13-25.md`` decisions 3 and 4)."""
    actions, value = detail["actions"], detail["proposed"]
    action = actions[0] if len(actions) == 1 else None
    forms: dict[str, Callable[[dict[str, Any]], list[str]]] = {
        "edit": _proposed,
        **dict.fromkeys(COLLECTION_ACTIONS, _collection_proposed),
        **dict.fromkeys(OPERATOR_ACTIONS, _operator_proposed),
        **dict.fromkeys(READER_ACTIONS, _reading_proposed),
        **{
            each: functools.partial(_job_proposed, each)
            for each in ("purge", "repair_content_store")
        },
        "remove_revisions": _revisions_proposed,
    }
    if action not in forms:
        return [] if value is None else ["proposed is given for a request that has no form"]
    found = [] if value is None else forms[action](value)
    if found or not detail["confirmable"]:
        return found
    reading = None if value is None else value.get("reading")
    if (
        value is None
        or value.get("changes_more", 0) > 0
        or value.get("collection", ()) is None
        or (reading is not None and not reading["current"])
        or (action in ("purge", "remove_revisions") and value["last_count"] is None)
    ):
        found.append("confirmable is true for a request that is not shown whole")
    return found


def _report(action: str, result: dict[str, Any], now: str) -> list[str]:
    report, outcome, code = result["report"], result["outcome"], result["code"]
    if code == "error":
        return _keys(report, {"error_class": _class_name}, "report")
    if action in (*COLLECTION_ACTIONS, *OPERATOR_ACTIONS, *READER_ACTIONS, "remove", "edit"):
        return _changed_report(action, report, outcome)
    if action in JOB_REPORTS:
        return [] if report is None else job_report_problems(action, report)
    if action != "test" or outcome == "not_started":
        return [] if report is None else [f"report is given for {action}, {outcome}"]
    if report is None:
        ended = outcome == "done" or code == "test_failed"
        return ["report of a test that ended is null"] if ended else []
    if type(report) is dict:  # one stored before the field was there is shown as before
        report = {"failed_setting": None, **report}
    return console.problems("POST api/sources/{id}/test", 200, {"now": now, "report": report})


def _changed_report(action: str, report: Any, outcome: str) -> list[str]:
    """The reports of the steps of M13-25."""
    if report is None:
        done = outcome == "done" and action not in ("remove", "edit")
        return [f"report of {action} that is done is null"] if done else []
    if action in COLLECTION_ACTIONS and outcome == "done":
        checks: dict[str, Check] = {"changed": flag, "retired_since": _or_null(time)}
    elif action in OPERATOR_ACTIONS and outcome == "done":
        checks = {"changed": flag, "state": _one_of(("enabled", "disabled"))}
    elif action in OPERATOR_ACTIONS and outcome == "failed":
        checks = {"refused": _one_of(("not_listed", "unknown", "disabled", "not_empty"))}
    elif action in READER_ACTIONS and outcome == "done":
        checks = {"changed": flag, "state": _one_of(("enabled", "disabled"))}
    elif action in READER_ACTIONS and outcome == "failed":
        checks = {"refused": _one_of(READER_REFUSALS)}
    elif action == "remove" and outcome == "done":
        checks = {"credentials_left": flag}
    else:
        return [f"report is given for {action}, {outcome}"]
    return _keys(report, checks, "report")


def _result(detail: dict[str, Any], now: str, unknown_shape: bool) -> list[str]:
    result, state = detail["result"], detail["state"]
    if (result is None) == (state in ("done", "failed")):
        return [f"result is {'null' if result is None else 'given'} in the state {state}"]
    if result is None:
        return []
    found = _keys(result, {"steps": console.array}, "result")
    if found or (unknown_shape and detail["failed_code"] != "invalid"):
        return found  # as it is stored: a newer version carried it out
    for place, each in enumerate(result["steps"]):
        where = f"result.steps[{place}]"
        wrong = _keys(each, STEP_RESULT, where)
        if not wrong:
            if (each["code"] is None) == (each["outcome"] in ("failed", "unknown")):
                wrong = [f"{where}.code does not fit the outcome"]
            else:
                wrong = [f"{where}.{p}" for p in _report(each["action"], each, now)]
        found += wrong
    if found:
        return found
    # One for each step; of an unknown shape, one for each step whose action is a text.
    actions = [
        step["action"]
        for step in detail["steps"]
        if type(step) is dict and type(step.get("action")) is str
    ]
    if [each["action"] for each in result["steps"]] != actions:
        found.append("result.steps are not the steps of the request")
    if state == "done" and any(each["outcome"] != "done" for each in result["steps"]):
        found.append("result.steps of a request that is done are not all done")
    if unknown_shape and any(each["report"] is not None for each in result["steps"]):
        found.append("result.steps of a request of an unknown shape have a report")
    return found


def _confirmable(detail: dict[str, Any]) -> list[str]:
    confirmable, why_not, state = detail["confirmable"], detail["why_not"], detail["state"]
    found = []
    if confirmable == (why_not is not None):
        found.append("why_not does not fit confirmable")
    if confirmable and state != "waiting":
        found.append("confirmable is true for a request that does not wait")
    if not confirmable and (why_not == "state") == (state == "waiting"):
        found.append("why_not is state for a request that waits, or another for one that does not")
    if state == "waiting" and detail["asker_off"] != (why_not == "asker_off"):
        found.append("asker_off and why_not do not go together for a request that waits")
    return found


def _waiting_source(detail: dict[str, Any], now: str, unknown_shape: bool) -> list[str]:
    """``source_detail`` and ``credentials``: while the request waits, and about its source."""
    shown, source, found = detail["source_detail"], detail["source"], []
    if (detail["source_state"] is not None) != (
        detail["state"] == "waiting" and source is not None
    ):
        found.append("source_state is not that of a request about a source that waits")
    if detail["state"] != "waiting" or source is None:
        if shown is not None:
            found.append("source_detail is given for a request that has none to show")
        if detail["credentials"]:
            found.append("credentials are given for a request that has none to show")
        return found
    digest = detail["settings_digest"]
    if shown is None:
        if detail["credentials"]:
            found.append("credentials are given for a source that cannot be read")
        if detail["confirmable"] and digest is not None:
            found.append("confirmable is true for a source that cannot be read")
        return found
    found += _source_detail(shown, now)
    if found:
        return found
    if shown["source_state"] != detail["source_state"]:
        found.append("source_detail is of another state of the source")
    if any(shown[key] != source[key] for key in LINE_SOURCE):
        found.append("source_detail is not of the source of the request")
    if detail["confirmable"] and digest is not None and shown["settings_digest"] != digest:
        found.append("confirmable is true for other settings than those of the request")
    return found + _credentials(detail, unknown_shape)


def _detail(value: Any, now: str) -> list[str]:
    found = _line(value, "request", {**LINE, **DETAIL})
    if found:
        return found
    unknown = bool(step_problems(value["steps"], stored=True))
    if unknown:
        found += _unknown_shape(value)
    elif value["actions"] != [step["action"] for step in value["steps"]]:
        found.append("actions are not the names of the steps in order")
    found += _confirmable(value)
    found += _waiting_source(value, now, unknown) + _result(value, now, unknown)
    if not unknown:
        found += _proposal(value)
    return found


def _request_answer(body: Any, request: str) -> list[str]:
    found = _keys(body, {"now": time, "request": obj, "message": text}, "answer")
    if found:
        return found
    line = body["request"]
    found = _line(line, "request", LINE)
    if found:
        return found
    found = _line_actions(line, "request") + _message(body["message"], line["number"])
    state = line["state"]
    if request.endswith("/confirm") and (state not in CONFIRMED or line["decided_by"] is None):
        found.append("the request that was confirmed is not queued or further")
    for action, after in (("/reject", "rejected"), ("/withdraw", "withdrawn")):
        if request.endswith(action) and state != after:
            found.append(f"the state after {action[1:]} is not {after}")
    return found


def _detail_answer(body: Any) -> list[str]:
    found = _keys(body, {"now": time, "request": obj, "message": text}, "answer")
    if found:
        return found
    found = _detail(body["request"], body["now"])
    return found or _message(body["message"], body["request"]["number"])


def _list_answer(body: Any) -> list[str]:
    checks: dict[str, Check] = {
        "now": time,
        "requests": console.array,
        "next": _or_null(_request_number),
        "waiting": _count,
    }
    found = _keys(body, checks, "answer")
    if found:
        return found
    lines = body["requests"]
    for place, line in enumerate(lines):
        where = f"requests[{place}]"
        wrong = _line(line, where, LINE)
        found += wrong or _line_actions(line, where)
    if found:
        return found
    numbers = [line["number"] for line in lines]
    if numbers != sorted(set(numbers), reverse=True):
        found.append("requests are not newest first")
    if len(lines) > 100:
        found.append("requests are more than the highest limit")
    if body["next"] is not None and (not numbers or body["next"] != numbers[-1]):
        found.append("next is not the number that the following page is before")
    if body["waiting"] < sum(line["state"] == "waiting" for line in lines):
        found.append("waiting counts fewer than are shown")
    return found


def _refusal(request: str, status: int, body: Any) -> list[str]:
    found = _keys(body, {"error": obj}, "answer")
    if found:
        return found
    checks: dict[str, Check] = {
        "code": _one_of(CODES[request][status]),
        "field": _or_null(_one_of(FIELDS)),
        "message": filled,
    }
    asking = request == "POST api/requests"
    if asking:
        checks["number"] = _or_null(_request_number)
        checks["retry_after"] = _or_null(number)
    error = body["error"]
    found = _keys(error, checks, "error")
    if found or not asking:
        return found
    if (error["number"] is None) == (error["code"] == "already_waiting"):
        found.append("error.number is given for already_waiting and no other code")
    if error["retry_after"] is not None and (
        error["code"] != "too_many_requests" or error["retry_after"] < 0
    ):
        found.append("error.retry_after does not fit the code")
    return found


def problems(request: str, status: int, body: Any) -> list[str]:
    """What is wrong with this answer to ``request``, or an empty list."""
    if request not in REQUESTS:
        return [f"{request} is not a request of the contract"]
    if status in CODES[request]:
        return _refusal(request, status, body)
    if status != REQUESTS[request][2]:
        return [f"status {status} is not one of the contract"]
    if request == "GET api/requests":
        return _list_answer(body)
    if request == f"GET {ONE}":
        return _detail_answer(body)
    return _request_answer(body, request)
