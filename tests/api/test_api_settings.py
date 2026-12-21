"""The API's settings (M12-10 criterion 2): defaults, bounds and refused booleans."""

from __future__ import annotations

from ipaddress import ip_network
from typing import Any

import pytest
from pydantic import ValidationError

from brain.config import Settings

# name, default, (just inside, just outside) at each bound
NUMBERS: list[tuple[str, Any, list[Any], list[Any]]] = [
    ("api_rate_limit_per_second", 20.0, [1e-9, 10_000], [0, -1, 10_000.001]),
    ("api_rate_limit_burst", 40, [1, 100_000], [0, 100_001]),
    ("api_auth_failure_per_second", 0.2, [1e-9, 100], [0, 100.001]),
    ("api_auth_failure_burst", 10, [1, 10_000], [0, 10_001]),
    ("api_rate_limit_clients", 10_000, [100, 1_000_000], [99, 1_000_001]),
    ("api_run_timeout_seconds", 10.0, [1, 300], [0.999, 300.001]),
]


@pytest.mark.parametrize(("name", "default", "inside", "outside"), NUMBERS, ids=lambda v: str(v))
def test_number_settings(name: str, default: Any, inside: list[Any], outside: list[Any]) -> None:
    assert getattr(Settings(), name) == default
    for value in inside:
        assert getattr(Settings.model_validate({name: value}), name) == value
    for value in [*outside, True, False]:
        with pytest.raises(ValidationError):
            Settings.model_validate({name: value})


def test_number_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_API_RATE_LIMIT_BURST", "12")
    monkeypatch.setenv("BRAIN_API_RUN_TIMEOUT_SECONDS", "2.5")
    monkeypatch.setenv("BRAIN_API_TRUSTED_PROXIES", '["192.0.2.0/24"]')
    settings = Settings()
    assert settings.api_rate_limit_burst == 12
    assert settings.api_run_timeout_seconds == 2.5
    assert settings.api_trusted_proxies == [ip_network("192.0.2.0/24")]


def test_trusted_proxies_default_and_widest() -> None:
    assert Settings().api_trusted_proxies == []
    accepted = ["10.0.0.0/8", "2001:db8::/32", "::ffff:10.0.0.0/104", "192.0.2.1", "2001:db8::1"]
    assert Settings.model_validate({"api_trusted_proxies": accepted}).api_trusted_proxies == [
        ip_network(value) for value in accepted
    ]


@pytest.mark.parametrize(
    "value",
    [
        "10.0.0.1/8",
        "proxy.invalid",
        "",
        " 10.0.0.0/8",
        "0.0.0.0/0",
        "0.0.0.0/1",
        "10.0.0.0/7",
        "::/0",
        "2001:db8::/31",
        "::ffff:0:0/96",
        "::ffff:10.0.0.0/103",
        "fe80::%1/128",
        True,
        8,
        None,
    ],
)
def test_trusted_proxies_refuse(value: Any) -> None:
    with pytest.raises(ValidationError) as raised:
        Settings.model_validate({"api_trusted_proxies": [value]})
    if isinstance(value, str) and value:
        assert value not in str(raised.value)


def test_trusted_proxies_hold_at_most_64() -> None:
    nets = [f"10.{i}.0.0/16" for i in range(64)]
    assert len(Settings.model_validate({"api_trusted_proxies": nets}).api_trusted_proxies) == 64
    with pytest.raises(ValidationError):
        Settings.model_validate({"api_trusted_proxies": [*nets, "10.64.0.0/16"]})
    with pytest.raises(ValidationError):
        Settings.model_validate({"api_trusted_proxies": "10.0.0.0/8"})
