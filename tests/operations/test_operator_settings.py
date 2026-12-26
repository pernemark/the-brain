"""The operator settings (M12-1 criterion 1): defaults, bounds, refused booleans, distinct ports."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from brain.config import Settings

# name, default, values just inside each bound, values just outside
NUMBERS: list[tuple[str, int, list[int], list[int]]] = [
    ("operator_http_port", 8081, [1, 65535], [0, 65536]),
    ("operator_timeout_seconds", 10, [1, 120], [0, 121]),
    ("operator_run_window_seconds", 86_400, [3_600, 2_592_000], [3_599, 2_592_001]),
    ("operator_metrics_cache_seconds", 15, [0, 300], [-1, 301]),
]


@pytest.mark.parametrize(("name", "default", "inside", "outside"), NUMBERS, ids=lambda v: str(v))
def test_number_settings(name: str, default: int, inside: list[int], outside: list[int]) -> None:
    assert getattr(Settings(), name) == default
    for value in inside:
        assert getattr(Settings.model_validate({name: value}), name) == value
    for bad in [*outside, True, False]:
        with pytest.raises(ValidationError):
            Settings.model_validate({name: bad})


def test_host_default_and_non_empty() -> None:
    assert Settings().operator_http_host == "127.0.0.1"
    assert Settings(operator_http_host="0.0.0.0").operator_http_host == "0.0.0.0"
    with pytest.raises(ValidationError):
        Settings(operator_http_host="")


def test_identities_default_empty_and_at_most_32() -> None:
    assert Settings().operator_identities == []
    assert len(Settings(operator_identities=[f"s{i}" for i in range(32)]).operator_identities) == 32
    with pytest.raises(ValidationError):
        Settings(operator_identities=[f"s{i}" for i in range(33)])
    with pytest.raises(ValidationError):
        Settings.model_validate({"operator_identities": [1]})


def test_the_operator_port_must_differ_from_the_http_port() -> None:
    with pytest.raises(ValidationError):
        Settings(http_port=8081)
    with pytest.raises(ValidationError):
        Settings(http_port=9000, operator_http_port=9000)
    assert Settings(http_port=8081, operator_http_port=8082).operator_http_port == 8082


def test_the_port_of_the_mcp_server_is_unset_or_a_third_one() -> None:
    """M13-36."""
    assert Settings().operator_mcp_http_port is None
    for port in (1, 65535):
        assert Settings(operator_mcp_http_port=port).operator_mcp_http_port == port
    for bad in (0, 65536, True, False, "", "x"):
        with pytest.raises(ValidationError):
            Settings.model_validate({"operator_mcp_http_port": bad})
    for own in ("http_port", "operator_http_port"):
        with pytest.raises(ValidationError):
            Settings(operator_mcp_http_port=getattr(Settings(), own))
        with pytest.raises(ValidationError):
            Settings.model_validate({"operator_mcp_http_port": 9000, own: 9000})


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    env: dict[str, Any] = {
        "BRAIN_OPERATOR_HTTP_HOST": "127.0.0.3",
        "BRAIN_OPERATOR_HTTP_PORT": "9100",
        "BRAIN_OPERATOR_MCP_HTTP_PORT": "9200",
        "BRAIN_OPERATOR_IDENTITIES": '["ops-a", "ops-b"]',
        "BRAIN_OPERATOR_TIMEOUT_SECONDS": "5",
        "BRAIN_OPERATOR_RUN_WINDOW_SECONDS": "7200",
        "BRAIN_OPERATOR_METRICS_CACHE_SECONDS": "0",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    s = Settings()
    assert (s.operator_http_host, s.operator_http_port) == ("127.0.0.3", 9100)
    assert s.operator_mcp_http_port == 9200
    assert s.operator_identities == ["ops-a", "ops-b"]
    assert (s.operator_timeout_seconds, s.operator_run_window_seconds) == (5, 7200)
    assert s.operator_metrics_cache_seconds == 0
