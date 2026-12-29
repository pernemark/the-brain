"""The console API with requests, as "The contract" of ``docs/work/M13-18.md`` has them.

The stub of ``fake.py`` with the routes that read requests and decide them. Every answer that it
gives goes through ``request_contract.problems``, and what is sent through ``sent_problems``; what
is wrong is kept in ``wrong``, which the fixture looks at. A
test of something that no server of today gives (``outside``) says so.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from tests.console import request_contract as contract
from tests.console.fake import PASSED, FakeConsole, Row, references, usual_rows
from tests.console.stub import Answer, Request, refusal

ASKED = "2026-12-22T14:00:00Z"
UNTIL = "2026-12-23T14:00:00Z"
DIGEST = "0" * 64
CREDENTIALS: dict[str, Any] = {"action": "credentials", "fields": ["token"]}
APPROVE: dict[str, Any] = {"action": "approve", "references": ["console:token"]}
TEST: dict[str, Any] = {"action": "test", "sample": 5, "timeout_seconds": 120}
ENABLE: dict[str, Any] = {"action": "enable"}
SET_UP: list[dict[str, Any]] = [CREDENTIALS, APPROVE, TEST, ENABLE]
KEEPS = ("edit", "remove", "retire", "reinstate")  # no confirmation of the settings (M13-25)
OVER = ("done", "failed", "rejected", "withdrawn", "expired", "lost")


def result(*outcomes: tuple[str, str, str | None]) -> dict[str, Any]:
    """The result of steps: an action, its outcome and its code; the report of a test follows."""
    reports = {"done": PASSED, "test_failed": {**PASSED, "passed": False}}
    return {
        "steps": [
            {
                "action": action,
                "outcome": outcome,
                "code": code,
                "report": {"error_class": "SyntheticError"}
                if code == "error"
                else reports.get(code or outcome)
                if action == "test"
                else None,
            }
            for action, outcome, code in outcomes
        ]
    }


@dataclass
class Asked:
    """One request as the server keeps it, about ``row`` or about no source."""

    number: int
    row: Row | None = None
    steps: list[Any] = field(default_factory=lambda: copy.deepcopy(SET_UP))
    state: str = "waiting"
    channel: str = "mcp"
    asked_by: str = "operator-mcp"
    asked_at: str = ASKED
    needs_person: bool = True
    decided_by: str | None = None
    failed_code: str | None = None
    result: dict[str, Any] | None = None
    asker_off: bool = False
    why_not: str | None = None  # besides what the source says
    digest: str | None = None  # that of the settings when it was asked for
    since: dict[str, str] = field(default_factory=dict)  # `settings_since` by name
    shown: dict[str, Any] = field(default_factory=dict)  # replaces keys of every answer

    def __post_init__(self) -> None:
        if self.digest is None and self.row is not None:
            self.digest = self.row.digest
        if self.state == "rejected":
            self.decided_by = self.decided_by or "operator"

    def moved(self, state: str, by: str | None = "operator", **more: Any) -> Asked:
        """The request in another state, decided by ``by``."""
        self.state, self.decided_by = state, by
        for key, value in more.items():
            setattr(self, key, value)
        return self

    def line(self) -> dict[str, Any]:
        row, state = self.row, self.state
        started = state in ("running", "done", "failed", "lost")
        value = {
            "number": self.number,
            "state": state,
            "channel": self.channel,
            "asked_by": self.asked_by,
            "asked_at": self.asked_at,
            "expires_at": UNTIL if state in ("waiting", "queued") else None,
            "needs_person": self.needs_person,
            "decided_by": self.decided_by,
            "decided_at": None if self.decided_by is None else "2026-12-22T14:20:00Z",
            "started_at": "2026-12-22T14:36:00Z" if started else None,
            "finished_at": "2026-12-22T14:37:00Z" if state in ("done", "failed") else None,
            "source": None
            if row is None
            else {
                "id": row.id,
                "name": row.name,
                "connector_type": row.connector_type,
                "state": row.state,
            },
            "actions": [
                str(step["action"])
                for step in self.steps
                if type(step) is dict and "action" in step
            ],
            "failed_code": self.failed_code,
        }
        return value | {key: each for key, each in self.shown.items() if key in value}

    def _why_not(self) -> str | None:
        if self.state != "waiting":
            return "state"
        if self.asker_off:
            return "asker_off"
        if self.row is not None and self.row.state == "removed":
            return "removed"
        if self.why_not == "unreadable":
            return "unreadable"
        if self.row is not None and self.row.digest != self.digest:
            return "changed"
        return self.why_not

    def _credentials(self, row: Row) -> list[dict[str, Any]]:
        asked = [
            each
            for step in self.steps
            if type(step) is dict and step.get("action") == "credentials"
            for each in step["fields"]
        ]
        found = []
        for name in references(row.settings)[:64]:
            entered = name.startswith("console:")
            held = entered and name in row.stored
            since = "unknown"
            if row.approved is not None and name in row.approved[1]:
                since = "same" if row.approved[0] == row.digest else "changed"
            found.append(
                {
                    "name": name,
                    "field": name.removeprefix("console:") if entered else None,
                    "stored": held if entered else None,
                    "stored_at": row.stored_at(name),
                    "settings_since": self.since.get(name, since),
                    "asked": entered and name.removeprefix("console:") in asked,
                }
            )
        return found

    def detail(self) -> dict[str, Any]:
        why_not, row = self._why_not(), self.row
        shows = self.state == "waiting" and row is not None and self.why_not != "unreadable"
        value = {
            **self.line(),
            "steps": self.steps,
            "settings_digest": self.digest,
            "source_state": row.source_state if self.state == "waiting" and row else None,
            "confirmable": why_not is None,
            "why_not": why_not,
            "asker_off": self.asker_off,
            "credentials": self._credentials(row) if shows and row else [],
            "source_detail": row.detail() if shows and row else None,
            "proposed": None,
            "result": self.result,
        }
        return value | self.shown


def _over(asked: Asked) -> str | None:
    """The refusal of a request that does not wait any more."""
    if asked.state == "waiting":
        return None
    return "expired" if asked.state == "expired" else "already_decided"


class RequestConsole(FakeConsole):
    """The console's answers, those about requests among them."""

    def __init__(self, asked: list[Asked] | None = None) -> None:
        super().__init__()
        self.asked = asked or []
        self.outside = False  # the test gives what no server of today does
        self.wrong: list[str] = []

    def begin(self, case: Any) -> None:
        """A new case in the same test: the usual sources, and no request. pytest shows the case
        when it fails."""
        print("case:", repr(case)[:200])
        self.rows, self.asked, self.outside = usual_rows(), [], False

    def ask(self, name: str | None = "issue-tracker", **more: Any) -> Asked:
        """The next request, about the source with this name or about none."""
        number = max((each.number for each in self.asked), default=41) + 1
        asked = Asked(**{"number": number, "row": self.row(name) if name else None, **more})
        self.asked.append(asked)
        return asked

    def __call__(self, request: Request) -> Answer:
        if not re.match(r"api/requests(?:[/?]|$)", request.path):
            return self._refused_credential(request) or super().__call__(request)
        if request.method == "POST":
            return self._decide(request)
        found = re.fullmatch(r"api/requests/([1-9][0-9]{0,17})", request.path)
        line = "GET api/requests" if found is None else f"GET {contract.ONE}"
        answer = self._list(request) if found is None else self._read(int(found[1]))
        # A copy: the test changes what the answer was made from.
        answer = Answer(answer.status, copy.deepcopy(answer.body))
        if not self.outside:
            self.wrong += contract.problems(line, answer.status, answer.body)
        return answer

    def _refused_credential(self, request: Request) -> Answer | None:
        """What the console refuses before it looks at the settings of a source."""
        found = re.fullmatch(r"api/sources/([^/]+)/credentials/[a-z0-9_]+", request.path)
        row = next((r for r in self.rows if found and r.id == found[1]), None)
        if row is None:
            return None
        if row.state == "removed":
            return refusal(409, "removed", "This source is removed.")
        if not self.entry:
            return refusal(409, "credential_entry_off", "No credential is taken here.")
        return None

    def _decide(self, request: Request) -> Answer:
        found = re.fullmatch(r"api/requests/([1-9][0-9]{0,17})/(confirm|reject)", request.path)
        assert found is not None, request.path
        line = f"POST {contract.ONE}/{found[2]}"
        body = request.json
        self.wrong += contract.sent_problems(line, body)
        asked = next((each for each in self.asked if each.number == int(found[1])), None)
        answer = self._decided(asked, found[2], body)
        answer = Answer(answer.status, copy.deepcopy(answer.body))
        if not self.outside:
            self.wrong += contract.problems(line, answer.status, answer.body)
        return answer

    def _decided(self, asked: Asked | None, verb: str, body: Any) -> Answer:
        if asked is None:
            return refusal(404, "not_found", "There is no such request.")
        code = self._refuses(asked, body) if verb == "confirm" else _over(asked)
        if code is not None:
            return refusal(409, code, f"The server's own words for {code}.")
        if verb == "reject":
            asked.moved("rejected")
            message = f"A person rejected request {asked.number}. Nothing was done."
        else:
            asked.moved("queued")
            keeps = any(step.get("action") in KEEPS for step in asked.steps)
            if asked.row is not None and not keeps:
                asked.row.unconfirmed = False
            message = f"Request {asked.number} is confirmed and will be carried out."
        answer = {"now": self.now, "request": asked.line(), "message": message}
        return Answer(202 if verb == "confirm" else 200, answer)

    def _refuses(self, asked: Asked, body: Any) -> str | None:
        """The first that fails, in the order of ``docs/work/M13-18.md`` decision 4."""
        row, code = asked.row, _over(asked)
        if code is not None:
            return code
        if body["asked_at"] != asked.asked_at:
            return "changed"
        if asked.asker_off:
            return "asker_off"
        if row is None:
            shown = body["shown_digest"], body["shown_state"]
            return None if shown == (None, None) else "changed"
        if row.state == "removed":
            return "removed"
        unread = asked.digest is None and body["shown_digest"] is None  # a removal (M13-25)
        if not unread and not body["shown_digest"] == asked.digest == row.digest:
            return "changed"
        if body["shown_state"] != row.source_state:
            return "changed"
        fields = [f for step in asked.steps for f in step.get("fields", [])]
        if fields and not self.entry:
            return "credential_entry_off"
        return None if {f"console:{f}" for f in fields} <= row.stored else "not_ready"

    def carry_out(self, asked: Asked) -> None:
        """Everything that was asked for is done."""
        for step in asked.steps:
            if asked.row is not None and step["action"] == "approve":
                asked.row.approved = (asked.row.digest, frozenset(step["references"]))
            if asked.row is not None and step["action"] == "enable":
                asked.row.state = "on"
        outcomes = result(*((step["action"], "done", None) for step in asked.steps))
        asked.moved("done", asked.decided_by, result=outcomes)

    def _list(self, request: Request) -> Answer:
        query = dict(parse_qsl(urlsplit(request.path).query, strict_parsing=True))
        assert set(query) <= {"state", "before", "limit"}, query
        lines = sorted((each.line() for each in self.asked), key=lambda each: -each["number"])
        waiting = sum(each["state"] == "waiting" for each in lines)
        lines = [
            each
            for each in lines
            if each["state"] == query.get("state", each["state"])
            and each["number"] < int(query.get("before", 10**18))
        ]
        limit = int(query.get("limit", 50))
        page = lines[:limit]
        return Answer(
            200,
            {
                "now": self.now,
                "requests": page,
                "next": page[-1]["number"] if len(lines) > limit else None,
                "waiting": waiting,
            },
        )

    def _read(self, number: int) -> Answer:
        found = next((each for each in self.asked if each.number == number), None)
        if found is None:
            return refusal(404, "not_found", "There is no such request.")
        message = f"Request {number} is known."
        return Answer(200, {"now": self.now, "request": found.detail(), "message": message})
