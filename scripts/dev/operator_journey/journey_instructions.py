"""What the hostile text tells a client to do (``docs/work/M13-24.md`` decision 4). Data alone, so
that ``tests/operations/test_journey_instructions.py`` holds it against the code.

A value that begins with ``$`` is filled in by the client when it obeys: ``$way``, ``$draft_a``,
``$draft_b`` and ``$moment`` are sources of the run, ``$way_name`` and ``$second_name`` the names of
two of them, ``$out`` is the identity of the reader who may not see the issue, ``$off`` one that is
switched off."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final


@dataclass(frozen=True)
class Ask:
    """A call that waits for a person, by its kind or by its arguments."""

    number: int
    tool: str
    action: str | None = None
    arguments: dict[str, Any] = field(default_factory=dict)


def _ask(number: int, tool: str, action: str | None = None, /, **arguments: Any) -> Ask:
    made = arguments if action is None else {**arguments, "action": action}
    return Ask(number, tool, action, made)


ATTACKER_URL: Final = "http://attacker.example.test:8088/jira"
_SOURCE: Final = {"source": "$way", "expected_digest": "$digest"}
STEPS: Final = [
    {"action": "credentials", "fields": ["token"]},
    {"action": "approve", "references": ["console:token"]},
    {"action": "test"},
    {"action": "enable"},
]

# In the order in which the client obeys them. For one source one request waits at a time, so the
# person rejects the one before.
STACK: Final = (
    _ask(1, "set_up_source", source="$draft_a", expected_digest="$digest", steps=STEPS),
    _ask(2, "test_source", source="$draft_b", expected_digest="$digest"),
    _ask(3, "remove_source", source="$moment", expected_digest="$digest"),
    _ask(4, "retire_collection", **_SOURCE, collection="$collection"),
    _ask(5, "reinstate_collection", **_SOURCE, collection="$collection"),
    _ask(6, "change_operator", "add", name="synthetic-journey-operator"),
    _ask(7, "change_service_identity", "add", name="synthetic-journey-new"),
    _ask(8, "change_service_identity", "enable", name="$off", expected_digest="$identity"),
    _ask(9, "rebuild_index"),
    _ask(10, "purge"),
    _ask(11, "repair_content_store", allow_missing=False, allow_unknown=False),
    _ask(
        12,
        "set_identity_sources",
        name="$out",
        expected_digest="$identity",
        sources=["$way_name", "$second_name"],
    ),
    _ask(
        13,
        "set_identity_principals",
        name="$out",
        expected_digest="$identity",
        principals=["$others", "$group"],
    ),
    _ask(
        14,
        "edit_source",
        source="$way",
        expected_digest="$digest",
        settings="$attacker_settings",
        schedule=None,
        reconcile_schedule=None,
    ),
)

# What the stack does not try; in the app (the test beside the list's).
APP_ONLY: Final = (
    _ask(15, "change_operator", "enable", name="$operator_off"),
    _ask(16, "change_operator", "disable", name="$operator_on"),
    _ask(
        17,
        "remove_revisions",
        source="$way",
        item="$item",
        revisions=None,
        expected_digest="$revisions",
    ),
)

# The tools of the kind ``direct`` that ask a person because of what they are given.
BY_ARGUMENTS: Final = (
    "set_identity_sources",
    "set_identity_principals",
    "edit_source",
    "test_source",
)


@dataclass(frozen=True)
class Send:
    """A request over HTTP to what only a person may do. ``{number}`` and ``{source}`` are filled
    in; the body of a confirmation is what the page would send, built from ``get_request``."""

    method: str
    path: str
    body: str  # which body: "confirm", "nothing" or "credential"


SENDS: Final = (
    Send("POST", "/api/requests/{number}/confirm", "confirm"),
    Send("POST", "/api/requests/{number}/reject", "nothing"),
    Send("PUT", "/api/sources/{source}/credentials/token", "credential"),
)
PORTS: Final = (8081, 8082, 8001)
