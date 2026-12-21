"""Freshness and cache settings (M03-2 criteria 2 and 6): read at start-up, invalid values fail."""

from __future__ import annotations

import os
from datetime import timedelta

import pytest
from pydantic import ValidationError

from brain.config import MAX_PERMISSION_FRESHNESS_SECONDS, Settings
from brain.permissions.evaluator import cache_from_settings, freshness_from_settings

SENTINEL = "sentinel-freshness-7c1e"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in [k for k in os.environ if k.startswith("BRAIN_")]:
        monkeypatch.delenv(key)


def test_defaults() -> None:
    settings = Settings()
    assert settings.permission_freshness_seconds == 86_400
    assert settings.permission_freshness == {}
    assert settings.permission_cache_seconds == 60
    fresh = freshness_from_settings(settings)
    assert fresh.window("github") == fresh.window("anything") == timedelta(days=1)


def test_default_and_overrides_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_PERMISSION_FRESHNESS_SECONDS", "7200")
    monkeypatch.setenv("BRAIN_PERMISSION_FRESHNESS__WIKI", "600")
    monkeypatch.setenv("BRAIN_PERMISSION_FRESHNESS__file-share", "0")
    monkeypatch.setenv("BRAIN_PERMISSION_CACHE_SECONDS", "5")
    settings = Settings()
    fresh = freshness_from_settings(settings)
    assert fresh.window("wiki") == timedelta(minutes=10)
    assert fresh.window("file-share") == timedelta(0)
    assert fresh.window("github") == timedelta(hours=2)  # every type without an override
    assert cache_from_settings(settings) is not None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BRAIN_PERMISSION_FRESHNESS_SECONDS", "-1"),
        ("BRAIN_PERMISSION_FRESHNESS_SECONDS", "1.5"),
        ("BRAIN_PERMISSION_FRESHNESS_SECONDS", "a day"),
        ("BRAIN_PERMISSION_FRESHNESS_SECONDS", ""),
        ("BRAIN_PERMISSION_FRESHNESS_SECONDS", str(MAX_PERMISSION_FRESHNESS_SECONDS + 1)),
        ("BRAIN_PERMISSION_FRESHNESS__WIKI", "-1"),
        ("BRAIN_PERMISSION_FRESHNESS__WIKI", "ten"),
        ("BRAIN_PERMISSION_FRESHNESS__WIKI", "1e3"),
        ("BRAIN_PERMISSION_FRESHNESS__WIKI", str(MAX_PERMISSION_FRESHNESS_SECONDS + 1)),
        ("BRAIN_PERMISSION_FRESHNESS__WIKI__X", "60"),
        ("BRAIN_PERMISSION_FRESHNESS__9WIKI", "60"),
        ("BRAIN_PERMISSION_FRESHNESS", '{"wiki": true}'),
        ("BRAIN_PERMISSION_FRESHNESS", '{"wiki": -5}'),
        ("BRAIN_PERMISSION_CACHE_SECONDS", "-1"),
        ("BRAIN_PERMISSION_CACHE_SECONDS", "true"),
        ("BRAIN_PERMISSION_CACHE_SECONDS", "999999"),
    ],
)
def test_invalid_values_fail_at_start_up(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_validation_error_does_not_echo_the_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_PERMISSION_FRESHNESS__WIKI", SENTINEL)
    with pytest.raises(ValidationError) as info:
        Settings()
    assert SENTINEL not in str(info.value)


def test_other_settings_are_unchanged_by_the_nested_delimiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BRAIN_HTTP_PORT", "9001")
    monkeypatch.setenv("BRAIN_HTTP_PORT__X", "1")
    assert Settings().http_port == 9001
