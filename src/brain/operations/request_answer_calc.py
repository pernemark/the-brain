"""The JSON of the requests of an operator (``docs/work/M13-18.md``, "The contract"). Pure, no I/O.

A request whose steps this version does not know, put there by a newer one, is shown in every
state: its steps as they are stored, and nothing here fails because of it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, Final
from uuid import UUID

from brain.core.catalog.source_overview import state_of
from brain.core.operator_request_policy import MCP, InvalidSteps, needs_person_again
from brain.core.operator_requests import Request, RequestLine
from brain.core.secret_binding_policy import Binding, config_digest
from brain.core.source_secret_names_policy import is_field
from brain.operations.console_answer_calc import Directory, SourceFacts, detail_answer, shown_time
from brain.operations.console_settings_policy import (
    CONSOLE_PREFIX,
    settings_digest,
    shown_name,
    source_state,
)
from brain.operations.request_shown_policy import (
    PURGE,
    REBUILD,
    REMOVE_REVISIONS,
    WITH_FORM,
    whole,
)

WAITING: Final = "waiting"
QUEUED: Final = "queued"
MAX_CREDENTIALS: Final = 64

CONFIRMABLE: Final = frozenset(
    {"credentials", "approve", "test", "enable", "remove", REBUILD, *WITH_FORM}
)
"""The actions that a person can confirm in this version. The item that brings another one adds it
here; until then a request with it is ``invalid`` to confirm (``docs/work/M13-29.md``)."""

_MESSAGES: Final[Mapping[str, str]] = MappingProxyType(
    {
        WAITING: "Request {} waits for a person, who finds it under Requests in the console.",
        "running": "Request {} is being carried out.",
        "done": "Request {} is done.",
        "failed": "Request {} failed. Its failed_code says why.",
        "rejected": "A person rejected request {}. Nothing was done.",
        "withdrawn": "Request {} was withdrawn. Nothing was done.",
        "expired": "Request {} is too old. Nothing was done.",
        "lost": "Whatever carried out request {} has stopped. Nobody knows what was done.",
    }
)
_CONFIRMED: Final = "Request {} is confirmed and will be carried out."
_QUEUED: Final = "Request {} is in the queue and will be carried out."


@dataclass(frozen=True, repr=False)
class LineSource:
    """The source of a request as it is now, without its settings."""

    id: UUID
    name: str
    connector_type: str
    enabled: bool
    removed_at: datetime | None
    has_run: bool
    updated_at: datetime

    def __repr__(self) -> str:
        return f"<LineSource {self.id}>"

    def as_json(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "name": self.name,
            "connector_type": self.connector_type,
            "state": state_of(self.enabled, self.removed_at, self.has_run),
        }


@dataclass(frozen=True, repr=False)
class Found:
    """One request as a snapshot has it. ``facts`` and ``binding`` are those of its source while it
    waits; ``facts`` is None then when the settings cannot be read. ``approved_at``, of
    ``source_state``, is that of its approval in both cases. ``reader`` is who looks, and
    ``proposed`` what ``request_proposed`` worked out; ``counted``, whether the count in it lets a
    purge be confirmed."""

    request: Request
    source: LineSource | None
    asker_off: bool
    facts: SourceFacts | None = None
    binding: Binding | None = None
    approved_at: datetime | None = None
    reader: str | None = None
    proposed: dict[str, Any] | None = None
    counted: bool = False

    def __repr__(self) -> str:
        return f"<Found {self.request.number}>"

    @property
    def waits_for(self) -> UUID | None:
        """The source that a waiting request is about: its state and what is stored are shown."""
        waits = self.request.state == WAITING and self.source is not None
        return self.request.source_id if waits else None


def _time(moment: datetime | None) -> str | None:
    return None if moment is None else shown_time(moment)


def message_of(line: RequestLine) -> str:
    """One sentence for the state, with the number and no other value."""
    if line.state == QUEUED:
        return (_CONFIRMED if line.decided_by else _QUEUED).format(line.number)
    return _MESSAGES[line.state].format(line.number)


def line_json(line: RequestLine, source: LineSource | None) -> dict[str, Any]:
    until = {WAITING: line.expires_at, QUEUED: line.queued_until}.get(line.state)
    return {
        "number": line.number,
        "state": line.state,
        "channel": line.channel,
        "asked_by": line.asked_by,
        "asked_at": shown_time(line.asked_at),
        "expires_at": _time(until),
        "needs_person": line.needs_person,
        "decided_by": line.decided_by,
        "decided_at": _time(line.decided_at),
        "started_at": _time(line.started_at),
        "finished_at": _time(line.finished_at),
        "source": None if source is None else source.as_json(),
        # A stored step without an action has none to show.
        "actions": [action for action in line.actions if action is not None],
        "failed_code": line.failed_code,
    }


def request_answer(line: RequestLine, source: LineSource | None, now: datetime) -> dict[str, Any]:
    """``RequestAnswer``."""
    return {
        "now": shown_time(now),
        "request": line_json(line, source),
        "message": message_of(line),
    }


def list_answer(
    lines: Sequence[RequestLine],
    sources: Mapping[UUID, LineSource],
    now: datetime,
    *,
    more: bool,
    waiting: int,
) -> dict[str, Any]:
    """``ListAnswer``. ``more``: there are requests behind the last of ``lines``."""
    return {
        "now": shown_time(now),
        "requests": [
            line_json(line, None if line.source_id is None else sources[line.source_id])
            for line in lines
        ],
        "next": lines[-1].number if more else None,
        "waiting": waiting,
    }


def _known(request: Request) -> bool:
    """Whether a person can confirm these steps in this version."""
    try:
        needs_person_again(request.steps, channel=MCP, stored=request.needs_person)
    except InvalidSteps:
        return False
    return all(step["action"] in CONFIRMABLE for step in request.steps)


def why_not(found: Found, digest: str | None) -> str | None:
    """Why nobody can confirm the request, the first that fits; None when a person can. ``digest``
    is that of the settings that its source has now, None when they cannot be read. A confirmation
    is refused by the same looks (``brain.operations.request_decisions``)."""
    request, source = found.request, found.source
    if request.state != WAITING:
        return "state"
    if found.asker_off:
        return "asker_off"
    if source is not None and source.removed_at is not None:
        return "removed"
    if source is not None and digest != request.settings_digest:
        return "unreadable" if digest is None else "changed"
    if not (_known(request) and whole(request.steps, found.proposed, found.reader)):
        return "invalid"
    if not found.counted and any(s["action"] in (PURGE, REMOVE_REVISIONS) for s in request.steps):
        return "not_counted"
    return None


def _asked_fields(steps: Iterable[object]) -> set[str]:
    """The fields of credentials that the steps ask for; none for steps that are not known."""
    asked: set[str] = set()
    for step in steps:
        if isinstance(step, dict) and step.get("action") == "credentials":
            asked.update(step["fields"])
    return asked


def _since(name: str, facts: SourceFacts, binding: Binding | None) -> str:
    """What the approval says of the shown ``name``."""
    source_id = facts.overview.id
    if binding is None or name not in {shown_name(each, source_id) for each in binding.names}:
        return "unknown"
    now = config_digest(facts.overview.connector_type, facts.config)
    return "same" if binding.config_digest == now else "changed"


def _credentials(found: Found, facts: SourceFacts, directory: Directory) -> list[dict[str, Any]]:
    """One for each name in the settings, by name."""
    source_id = facts.overview.id
    stored = directory.stored_at(source_id)
    asked = _asked_fields(found.request.steps) if _known(found.request) else set()
    names = sorted({shown_name(each, source_id) for each in facts.overview.secret_names})
    shown = []
    for name in names[:MAX_CREDENTIALS]:
        entered = name.removeprefix(CONSOLE_PREFIX)
        field = entered if entered != name and is_field(entered) else None
        shown.append(
            {
                "name": name,
                "field": field,
                "stored": None if field is None else field in stored,
                "stored_at": None if field is None else stored.get(field),
                "settings_since": _since(name, facts, found.binding),
                "asked": field in asked,
            }
        )
    return shown


def digest_of(found: Found) -> str | None:
    """The digest of the settings that the source of a waiting request has now; None when there is
    no source or when they cannot be read."""
    if found.facts is None:
        return None
    source = found.facts.overview
    return settings_digest(
        source.connector_type, found.facts.config, source.schedule, source.reconcile_schedule
    )


def state_shown(found: Found, directory: Directory) -> str | None:
    """``source_state`` of ``RequestDetail``."""
    source_id, source = found.waits_for, found.source
    if source_id is None or source is None:
        return None
    stored = directory.times(source_id)
    return source_state(source_id, source.updated_at, found.approved_at, stored)


def detail_json(found: Found, now: datetime, directory: Directory) -> dict[str, Any]:
    """``RequestDetail``."""
    request, facts = found.request, found.facts
    detail = None if facts is None else detail_answer(facts, now, directory)["source"]
    reason = why_not(found, digest_of(found))
    return {
        **line_json(request, found.source),
        "steps": request.steps,
        "settings_digest": request.settings_digest,
        "source_state": state_shown(found, directory),
        "confirmable": reason is None,
        "why_not": reason,
        "asker_off": found.asker_off,
        "credentials": [] if facts is None else _credentials(found, facts, directory),
        "source_detail": detail,
        "proposed": found.proposed,
        "result": request.result,
    }


def one_answer(found: Found, now: datetime, directory: Directory) -> dict[str, Any]:
    return {
        "now": shown_time(now),
        "request": detail_json(found, now, directory),
        "message": message_of(found.request),
    }
