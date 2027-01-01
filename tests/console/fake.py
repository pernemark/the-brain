"""A small in-memory console API that keeps to the contract of ``docs/work/M13-9.md``.

It holds sources, digests, stored fields and approvals, so that the page's sequences can be tested
against answers that follow from its own requests. All names and hosts are synthetic. It never keeps
a credential's value.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from brain.core.secret_binding_policy import Binding
from brain.operations.credential_review_policy import credentials
from brain.operations.settings_review_policy import access, addresses
from tests.console.stub import Answer, Request, refusal

NOW = "2026-12-22T14:39:00Z"
STORED = "2026-12-22T14:35:00.250000Z"  # what a test puts there
TYPES = ["confluence", "confluencecloud", "files", "github", "jira", "jiracloud", "web"]
PASSED = {
    "passed": True,
    "failed_call": None,
    "failed_code": None,
    "failed_setting": None,
    "collections": 12,
    "items": {"available": 40, "skipped": 2},
    "refused": {},
    "changes": {"added": 40},
    "complete": True,
    "next_checkpoint": True,
    "sampled": 5,
    "outcomes": {"evidence": 4, "evidence-public": 1},
    "fetched_bytes": 48213,
}
FAILED = {
    "passed": False,
    "failed_call": "collections",
    "failed_code": "secret-unavailable",
    "failed_setting": None,
    "collections": None,
    "items": {},
    "refused": {},
    "changes": {},
    "complete": None,
    "next_checkpoint": None,
    "sampled": None,
    "outcomes": {},
    "fetched_bytes": None,
}
TOKEN_SETTINGS = {
    "base_url": "https://wiki.example.org",
    "token_ref": "console:token",
    "spaces": [{"key": "ENG"}],
}


def run(
    kind: str = "incremental",
    status: str = "succeeded",
    started: str = "2026-12-22T14:30:00Z",
    finished: str | None = "2026-12-22T14:30:41Z",
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "status": status,
        "started_at": started,
        "finished_at": finished,
        "error_class": error,
    }


def references(settings: Any) -> list[str]:
    names: set[str] = set()
    if isinstance(settings, dict):
        for key, value in settings.items():
            if key.endswith("_ref") and isinstance(value, str):
                names.add(value)
            else:
                names.update(references(value))
    elif isinstance(settings, list):
        for value in settings:
            names.update(references(value))
    return sorted(names)


@dataclass
class Row:
    """One source as the server keeps it."""

    name: str
    connector_type: str = "confluence"
    settings: dict[str, Any] = field(default_factory=dict)
    state: str = "on"
    schedule: str | None = "0 * * * *"
    reconcile_schedule: str | None = "0 2 * * *"
    removed_at: str | None = None
    stored: set[str] = field(default_factory=set)
    times: dict[str, str] = field(default_factory=dict)  # of those that a request stored
    approved: tuple[str, frozenset[str]] | None = None
    runs: list[dict[str, Any]] = field(default_factory=list)
    credentials_left: bool = False
    unconfirmed: bool = False
    shown: dict[str, Any] = field(default_factory=dict)  # replaces keys of every answer
    version: int = 0  # as `updated_at`: another one after each change
    stores: int = 0  # another time after each value that is stored
    approvals: int = 0  # as `bound_at`: another one after each approval
    id: str = field(default_factory=lambda: str(uuid.uuid4()))

    @property
    def digest(self) -> str:
        text = json.dumps(
            [self.connector_type, self.settings, self.schedule, self.reconcile_schedule],
            sort_keys=True,
        )
        return hashlib.sha256(text.encode()).hexdigest()

    @property
    def source_state(self) -> str:
        """Another text after each change, also one that was undone, for another approval of the
        settings as they are, and for another value of a credential. What a test changes in the row
        counts as a change too."""
        approval = None
        if self.approved is not None and self.approved[0] == self.digest:
            approval = [self.approvals, *sorted(self.approved[1])]
        stored = [[name, self.stored_at(name)] for name in sorted(self.stored)]
        text = json.dumps([self.id, self.version, self.digest, self.state, approval, stored])
        return hashlib.sha256(text.encode()).hexdigest()

    def stored_at(self, name: str) -> str | None:
        """Since when the credential is stored; null for one that is not, and for a file."""
        entered = name.startswith("console:") and name in self.stored
        return self.times.get(name, STORED) if entered else None

    def store(self, name: str) -> None:
        """Another value for the credential, whoever stores it."""
        self.stores += 1
        self.stored.add(name)
        self.times[name] = f"2026-12-22T14:38:{self.stores:02}.000001Z"

    def away_and_back(self, stored: bool = True) -> None:
        """Somebody changes the settings, stores the credential for them, and puts them back."""
        self.version += 1
        self.approved = None if stored else self.approved

    def approve(self) -> Row:
        """Store every ``console:`` field and approve every reference, as set-up."""
        names = references(self.settings)
        self.stored = {name for name in names if name.startswith("console:")}
        self.approved = (self.digest, frozenset(names))
        return self

    def credential_state(self, entry: bool) -> str:
        names = references(self.settings)
        if not names:
            return "not_needed"
        entered = {name for name in names if name.startswith("console:")}
        if entered and (not entry or not entered <= self.stored):
            return "missing"
        if self.approved is None:
            return "unapproved"
        if self.approved[0] != self.digest:
            return "outdated"
        return "ready" if self.approved[1] >= set(names) else "unapproved"

    def _newest_first(self) -> list[dict[str, Any]]:
        return sorted(self.runs, key=lambda each: str(each["started_at"]), reverse=True)

    def source(self, entry: bool = True) -> dict[str, Any]:
        runs = self._newest_first()
        syncs = [each for each in runs if each["kind"] != "reconcile"]
        reconciles = [each for each in runs if each["kind"] == "reconcile"]

        def success(runs: list[dict[str, Any]]) -> Any:
            return next((r["finished_at"] for r in runs if r["status"] == "succeeded"), None)

        on = self.state == "on"
        value = {
            "id": self.id,
            "name": self.name,
            "connector_type": self.connector_type,
            "state": self.state,
            "removed_at": self.removed_at,
            "schedule": self.schedule,
            "reconcile_schedule": self.reconcile_schedule,
            "next_sync_at": "2026-12-22T14:51:00Z" if on and self.schedule else None,
            "next_reconcile_at": "2026-12-23T02:00:00Z" if on and self.reconcile_schedule else None,
            "credential_state": self.credential_state(entry),
            "last_sync": syncs[0] if syncs else None,
            "last_reconcile": reconciles[0] if reconciles else None,
            "last_sync_success_at": success(syncs),
            "last_reconcile_success_at": success(reconciles),
            "settings_digest": self.digest,
            "source_state": self.source_state,
            "unconfirmed": self.unconfirmed,
        }
        return value | {key: each for key, each in self.shown.items() if key in value}

    def review(self) -> dict[str, Any]:
        """As the server's, by its own rules, with no other source that uses a credential; or what
        the test put into ``shown``."""
        if "review" in self.shown:
            given: dict[str, Any] = self.shown["review"]
            return given
        found = addresses(self.connector_type, self.settings)
        own = self.approved and Binding(uuid.UUID(self.id), self.approved[1], self.approved[0])
        names = references(self.settings)
        return {
            "addresses": [each.as_dict() for each in found],
            "more": 0,
            "access": access(self.connector_type, self.settings),
            **credentials(names, own or None, self.digest, {}, found, whole=True),
        }

    def detail(self, entry: bool = True) -> dict[str, Any]:
        value = {
            **self.source(entry),
            "settings": self.settings,
            "approved_names": [] if self.approved is None else sorted(self.approved[1]),
            "references": [
                {
                    "name": name,
                    "stored": name in self.stored if name.startswith("console:") else None,
                    "stored_at": self.stored_at(name),
                }
                for name in references(self.settings)
            ],
            "review": self.review(),
            "credentials_left": self.credentials_left,
            "runs": self._newest_first(),
            "runs_limit": 50,
        }
        return value | self.shown


def usual_rows() -> list[Row]:
    """Five sources like the approved mock-up's: one per connector type and credential state."""
    reconciled = run("reconcile", started="2026-12-22T02:00:00Z", finished="2026-12-22T02:06:12Z")
    files = {"backend": "local", "root": "/srv/share", "base_url": "https://files.example.org/"}
    stale = Row(
        "eng-wiki",
        settings=copy.deepcopy(TOKEN_SETTINGS),
        state="off",
        runs=[run(started="2026-12-19T14:00:00Z", finished="2026-12-19T14:01:00Z"), reconciled],
    ).approve()
    stale.settings["spaces"] = [{"key": "ENG"}, {"key": "OPS"}]
    denied = run(status="failed", finished="2026-12-22T14:30:02Z", error="PermissionError")
    share = Row(
        "team-share",
        "files",
        {**files, "mount_ref": "share_mount"},
        schedule="*/30 * * * *",
        runs=[
            denied,
            denied | {"started_at": "2026-12-22T14:00:00Z", "finished_at": "2026-12-22T14:00:02Z"},
            run(started="2026-12-22T10:30:00Z", finished="2026-12-22T10:30:41Z"),
            reconciled,
        ],
    ).approve()
    return [
        Row(
            "docs-site",
            "web",
            {"seeds": [{"url": "https://docs.example.org/"}]},
            runs=[run(started="2026-12-22T14:16:00Z", finished="2026-12-22T14:17:00Z"), reconciled],
        ),
        stale,
        Row(
            "issue-tracker",
            "jira",
            {"base_url": "https://issues.example.org", "token_ref": "console:token"},
            state="draft",
            reconcile_schedule=None,
        ),
        Row(
            "platform-repos",
            "github",
            {"api_url": "https://github.example.org/api/v3", "token_ref": "console:token"},
            schedule="*/15 * * * *",
            runs=[run(started="2026-12-22T14:32:00Z", finished="2026-12-22T14:33:00Z"), reconciled],
        ).approve(),
        share,
    ]


# The requests with ``shown_state``, and that for a credential (``docs/work/M13-40.md`` decision 3).
STATED = ("", "approve", "enable")


class FakeConsole:
    """Answers the contract's routes from ``rows``."""

    def __init__(self, rows: list[Row] | None = None, entry: bool = True) -> None:
        self.rows = usual_rows() if rows is None else rows
        self.entry = entry
        self.now = NOW
        self.report: dict[str, Any] = PASSED
        self.checks_digest = True
        self.states: list[str] = []  # of the source, before each request that has to say it

    def row(self, name: str) -> Row:
        return next(row for row in self.rows if row.name == name)

    def _detail(self, row: Row, status: int = 200) -> Answer:
        return Answer(
            status,
            {"now": self.now, "credential_entry": self.entry, "source": row.detail(self.entry)},
        )

    def __call__(self, request: Request) -> Answer:
        body = json.loads(request.body) if request.body else {}
        if request.path == "api/sources":
            if request.method == "POST":
                return self._create(body)
            rows = sorted(self.rows, key=lambda row: row.name)
            return Answer(
                200,
                {
                    "now": self.now,
                    "credential_entry": self.entry,
                    "connector_types": TYPES,
                    "sources": [row.source(self.entry) for row in rows],
                },
            )
        if request.line == "POST api/sources/check":
            return self._check(body)
        found = re.fullmatch(r"api/sources/([0-9a-f-]{36})(?:/(.+))?", request.path)
        row = next((r for r in self.rows if found and r.id == found[1]), None)
        if found is None or row is None:
            return refusal(404, "not_found", "There is no such source.")
        return self._one(request.method, row, found[2] or "", body)

    def _check(self, body: dict[str, Any]) -> Answer:
        held = next((row for row in self.rows if row.name == body["name"]), None)
        if held and (held.state == "removed" or held.connector_type != body["connector_type"]):
            return refusal(409, "name_taken", "This name is taken.")
        row = Row(**body, state="draft")
        if held is not None:
            row.id, row.approved, row.shown = held.id, held.approved, held.shown
        answer = {
            "now": self.now,
            "exists": held is not None,
            "references": references(row.settings),
            "warnings": [],
            "review": row.review(),
        }
        return Answer(200, answer)

    def _create(self, body: dict[str, Any]) -> Answer:
        if any(row.name == body["name"] for row in self.rows):
            return refusal(409, "name_taken", "This name is taken.")
        row = Row(**body, state="draft")
        self.rows.append(row)
        return self._detail(row, 201)

    def _one(self, method: str, row: Row, action: str, body: dict[str, Any]) -> Answer:
        if method == "GET":
            return self._detail(row)
        if method == "DELETE":
            row.state, row.removed_at, row.approved = "removed", self.now, None
            row.stored = set()
            return self._detail(row)
        shown = body.pop("unconfirmed_shown", False) if "expected_digest" in body else False
        states = action in STATED or action.startswith("credentials/")
        state = body.pop("shown_state", "") if states else ""
        if states:
            self.states.append(row.source_state)
        if type(state) is not str:
            return refusal(422, "invalid", "`shown_state` must be text")
        if type(shown) is not bool:
            return refusal(422, "invalid", "`unconfirmed_shown` must be true or false")
        keys = {"test": {"expected_digest"}, "enable": {"expected_digest"}}
        if action in ("test", "enable", "disable", "sync") and set(body) != keys.get(action, set()):
            return refusal(422, "invalid", "The request does not have exactly the keys.")
        if action == "sync":
            return Answer(202, {"now": self.now, "queued": True})
        if action == "disable":
            row.version += row.state == "on"
            row.state = "off"
            return self._detail(row)
        if self.checks_digest and body["expected_digest"] != row.digest:
            return refusal(409, "changed", "The settings were changed since they were read.")
        if self.checks_digest and states and state != row.source_state:
            return refusal(409, "changed", "The settings were changed since they were read.")
        if row.unconfirmed and not shown:
            return refusal(409, "changed", "The settings were changed since they were read.")
        row.unconfirmed = False
        if action == "test":
            return Answer(200, {"now": self.now, "report": self.report})
        if action == "enable":
            row.version += row.state != "on"
            row.state = "on"
            return self._detail(row)
        if action == "approve":
            row.approved = (row.digest, frozenset(body["references"]))
            row.approvals += 1
        elif action.startswith("credentials/"):
            row.store(f"console:{action.removeprefix('credentials/')}")
        else:
            row.version += 1
            row.settings = body["settings"]
            row.schedule, row.reconcile_schedule = body["schedule"], body["reconcile_schedule"]
        return self._detail(row)
