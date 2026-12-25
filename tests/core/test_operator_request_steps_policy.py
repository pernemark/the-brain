"""Whether a request may be carried out at all (M13-21 decision 1), without a database: also rows
that the table would refuse today. Synthetic data."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from brain.core.operator_request_steps_policy import refusal_of
from brain.core.operator_requests import Request
from tests.core.operator_request_support import ASKER, PERSON

NOW = datetime(2026, 1, 1, tzinfo=UTC)
CHECK, REBUILD = [{"action": "check_index"}], [{"action": "rebuild_index"}]


def request(**columns: Any) -> Request:
    values: dict[str, Any] = {
        **{"number": 1, "state": "running", "channel": "mcp", "asked_by": ASKER, "asked_at": NOW},
        **{"expires_at": NOW, "source_id": None, "settings_digest": None, "needs_person": False},
        **{"performer": "worker", "decided_by": None, "decided_at": None, "started_at": NOW},
        **{"lease_until": NOW, "finished_at": None, "failed_code": None, "result": None},
        "steps": CHECK,
        **columns,
    }
    values["actions"] = [step.get("action") for step in values["steps"]]
    return Request(**values)


@pytest.mark.parametrize("channel", ["mcp", "console"])
@pytest.mark.parametrize(
    ("steps", "stored", "decided", "refusal"),
    [
        (CHECK, False, None, None),
        # The row says that a person is needed, though the action does not: the stricter one counts.
        (CHECK, True, None, "not_confirmed"),
        (CHECK, True, PERSON, None),
        # And the other way round.
        (REBUILD, False, None, "not_confirmed"),
        (REBUILD, True, None, "not_confirmed"),
        (REBUILD, True, PERSON, None),
    ],
)
def test_who_has_to_have_confirmed_it(
    channel: str, steps: list[Any], stored: bool, decided: str | None, refusal: str | None
) -> None:
    made = request(steps=steps, needs_person=stored, decided_by=decided, channel=channel)
    assert refusal_of(made) == refusal


@pytest.mark.parametrize(
    "columns",
    [
        {"performer": "console"},
        {"source_id": UUID(int=1)},
        {"steps": [{"action": "reindex"}]},
        {"steps": [{"action": "unknown"}]},
        {"steps": [{}]},
        {"steps": []},
    ],
)
def test_what_does_not_fit_is_invalid_also_when_confirmed(columns: dict[str, Any]) -> None:
    for decided in (None, PERSON):
        assert refusal_of(request(**columns, decided_by=decided)) == "invalid"
