"""The queue-maintenance settings and the pure cutoffs (M12-9 criterion 12). No database.

Mutation: a floor of 0 for the retention windows (the below-floor test turns red)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from brain.config import Settings
from brain.core.job_types import InvalidJob
from brain.core.maintenance_policy import UNOWNED_RUN_STALE_AFTER, Cutoffs, cutoffs

DAY = 86_400
NOW = datetime(2031, 6, 1, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in [k for k in os.environ if k.startswith("BRAIN_")]:
        monkeypatch.delenv(key)


def test_the_defaults() -> None:
    settings = Settings()
    assert settings.job_retention_succeeded_seconds == 7 * DAY
    assert settings.job_retention_dead_seconds == 30 * DAY
    assert settings.sync_run_stale_grace_seconds == 300
    assert settings.maintenance_interval_seconds == 300.0


BOUNDS = [
    ("job_retention_succeeded_seconds", DAY, 3650 * DAY),
    ("job_retention_dead_seconds", DAY, 3650 * DAY),
    ("sync_run_stale_grace_seconds", 0, DAY),
    ("maintenance_interval_seconds", 10, DAY),
]


@pytest.mark.parametrize(("name", "low", "high"), BOUNDS)
def test_each_bound_is_accepted_and_one_past_it_is_refused(name: str, low: int, high: int) -> None:
    """Mutation: a floor of 0 for the retention windows."""
    assert getattr(Settings.model_validate({name: low}), name) == low
    assert getattr(Settings.model_validate({name: high}), name) == high
    for outside in (low - 1, high + 1):
        with pytest.raises(ValidationError):
            Settings.model_validate({name: outside})


@pytest.mark.parametrize(("name", "_low", "_high"), BOUNDS)
@pytest.mark.parametrize("value", [True, "true"])
def test_a_boolean_is_refused(name: str, _low: int, _high: int, value: object) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({name: value})


def test_the_values_are_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_JOB_RETENTION_SUCCEEDED_SECONDS", str(2 * DAY))
    monkeypatch.setenv("BRAIN_JOB_RETENTION_DEAD_SECONDS", str(3 * DAY))
    monkeypatch.setenv("BRAIN_SYNC_RUN_STALE_GRACE_SECONDS", "60")
    monkeypatch.setenv("BRAIN_MAINTENANCE_INTERVAL_SECONDS", "12.5")
    settings = Settings()
    assert settings.job_retention_succeeded_seconds == 2 * DAY
    assert settings.job_retention_dead_seconds == 3 * DAY
    assert settings.sync_run_stale_grace_seconds == 60
    assert settings.maintenance_interval_seconds == 12.5


def test_the_cutoffs_are_the_clock_minus_each_window() -> None:
    settings = Settings.model_validate(
        {"job_retention_succeeded_seconds": 2 * DAY, "job_retention_dead_seconds": 5 * DAY}
    )
    assert cutoffs(NOW, settings) == Cutoffs(
        NOW - UNOWNED_RUN_STALE_AFTER, NOW - timedelta(days=2), NOW - timedelta(days=5)
    )


@pytest.mark.parametrize(
    "bad",
    [
        datetime(2031, 6, 1, 12),  # naive
        datetime(2031, 6, 1, 12, tzinfo=timezone(timedelta(hours=1))),  # another zone
        "2031-06-01T12:00:00Z",
        None,
    ],
)
def test_a_clock_that_is_not_exactly_a_utc_datetime_is_refused(bad: object) -> None:
    with pytest.raises(InvalidJob):
        cutoffs(bad, Settings())  # type: ignore[arg-type]
