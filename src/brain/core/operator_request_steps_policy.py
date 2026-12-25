"""Whether a performer may do what a request says, and how its steps ended (``docs/work/M13-21.md``
decision 1; the outcomes and codes are those of "The contract" in ``docs/work/M13-18.md``). Pure; a
part of ``brain.core.operator_request_loop``.
"""

from __future__ import annotations

import re
from typing import Any, Final

from brain.core.operator_request_policy import ACTIONS, MCP, InvalidSteps, needs_person_again
from brain.core.operator_request_row import document_of
from brain.core.operator_requests import MAX_RESULT_BYTES, OperatorRequestError, Request

DONE: Final = "done"
FAILED: Final = "failed"
NOT_STARTED: Final = "not_started"
UNKNOWN: Final = "unknown"

INVALID: Final = "invalid"
NOT_CONFIRMED: Final = "not_confirmed"
NOT_ALLOWED: Final = "not_allowed"
UNAVAILABLE: Final = "unavailable"
STOPPED: Final = "stopped"
ERROR: Final = "error"

_CODE: Final = re.compile(r"[a-z_]{1,64}")

Report = dict[str, Any]


def is_code(code: object) -> bool:
    return type(code) is str and _CODE.fullmatch(code) is not None


def actions_of(request: Request) -> list[str]:
    """The actions of the steps; a step without one is left out."""
    found = [step.get("action") for step in request.steps if isinstance(step, dict)]
    return [action for action in found if type(action) is str]


def refusal_of(request: Request) -> str | None:
    """Why nothing of the request may be done, whoever acts."""
    try:
        # As if it had come over MCP, whatever the channel of the row is: nothing asks for a step
        # that a person confirms there over the other one, but the table would take such a row.
        person = needs_person_again(request.steps, channel=MCP, stored=request.needs_person)
    except InvalidSteps:
        return INVALID
    first = ACTIONS[request.steps[0]["action"]]
    if first.performer != request.performer or first.source != (request.source_id is not None):
        return INVALID
    if (person or request.needs_person) and request.decided_by is None:
        return NOT_CONFIRMED
    return None


class Steps:
    """What became of the steps. ``carry_out`` calls this as each one ends."""

    def __init__(self, request: Request) -> None:
        self._actions = actions_of(request)
        self.ended: list[dict[str, Any]] = []
        self.at_work = False  # a step may be

    def __repr__(self) -> str:
        return f"<Steps {len(self.ended)}>"

    def __call__(self, outcome: str, code: str | None = None, report: Report | None = None) -> None:
        """The next step ended: ``done``, ``failed`` or ``unknown``. The last two have a code, and
        no step follows them."""
        if (
            outcome not in (DONE, FAILED, UNKNOWN)
            or not (code is None if outcome == DONE else is_code(code))
            or len(self.ended) == len(self._actions)
            or not self.all_done
        ):
            raise OperatorRequestError("a step does not end like this")
        self._add(outcome, code, report)

    @property
    def all_done(self) -> bool:
        """None of those that ended was anything but ``done``."""
        return all(step["outcome"] == DONE for step in self.ended)

    @property
    def complete(self) -> bool:
        return self.all_done and len(self.ended) == len(self._actions)

    def _add(self, outcome: str, code: str | None, report: Report | None) -> None:
        action = self._actions[len(self.ended)]
        self.ended.append({"action": action, "outcome": outcome, "code": code, "report": report})

    def close(self, code: str | None, report: Report | None) -> None:
        """The request ended with ``code``: the step at work is ``unknown``, the others were not
        started."""
        if self.at_work and self.all_done and not self.complete:
            self._add(UNKNOWN, code, report)
        while len(self.ended) < len(self._actions):
            self._add(NOT_STARTED, None, None)


def stored_form(steps: Steps, code: str | None) -> tuple[str | None, Report]:
    """The code and the result as they can be stored. A result that is too long, or no JSON, is a
    mistake of the action."""
    if document_of(result := {"steps": steps.ended}, MAX_RESULT_BYTES) is not None:
        return code, result
    if any(step["report"] is not None for step in steps.ended):
        code = ERROR
        for step in steps.ended:
            step["report"] = None
        if document_of(result, MAX_RESULT_BYTES) is not None:
            return code, result
    return code, {"steps": []}  # an action that is longer than a result may be
