"""The sync engine's settings (M02-5 criterion 10): names, defaults, bounds."""

from __future__ import annotations

import os

import pytest
from pydantic import ValidationError

from brain.config import DEFAULT_MAX_ITEM_BYTES, Settings
from brain.core.connector_source import DEFAULT_MAX_ITEM_BYTES as CONNECTOR_DEFAULT


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in [k for k in os.environ if k.startswith("BRAIN_")]:
        monkeypatch.delenv(key)


def test_defaults() -> None:
    settings = Settings()
    assert settings.scheduler_tick_seconds == 15.0
    assert settings.sync_batch_size == 1000
    assert settings.max_item_bytes == DEFAULT_MAX_ITEM_BYTES == CONNECTOR_DEFAULT
    assert settings.worker_concurrency == 1


def test_the_settings_come_from_their_environment_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BRAIN_SCHEDULER_TICK_SECONDS", "5.5")
    monkeypatch.setenv("BRAIN_SYNC_BATCH_SIZE", "250")
    monkeypatch.setenv("BRAIN_MAX_ITEM_BYTES", "1048576")
    monkeypatch.setenv("BRAIN_WORKER_CONCURRENCY", "3")
    settings = Settings()
    assert settings.scheduler_tick_seconds == 5.5
    assert settings.sync_batch_size == 250
    assert settings.max_item_bytes == 1_048_576
    assert settings.worker_concurrency == 3


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BRAIN_SCHEDULER_TICK_SECONDS", "0"),
        ("BRAIN_SCHEDULER_TICK_SECONDS", "0.5"),
        ("BRAIN_SCHEDULER_TICK_SECONDS", "3601"),
        ("BRAIN_SCHEDULER_TICK_SECONDS", "nan"),
        ("BRAIN_SYNC_BATCH_SIZE", "0"),
        ("BRAIN_SYNC_BATCH_SIZE", "100001"),
        ("BRAIN_MAX_ITEM_BYTES", "0"),
        ("BRAIN_MAX_ITEM_BYTES", "-1"),
        ("BRAIN_MAX_ITEM_BYTES", str(4 * 1024**3 + 1)),
        ("BRAIN_WORKER_CONCURRENCY", "0"),
        ("BRAIN_WORKER_CONCURRENCY", "51"),
    ],
)
def test_invalid_values_fail_at_start_up(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as info:
        Settings()
    assert value not in str(info.value)  # hide_input_in_errors
