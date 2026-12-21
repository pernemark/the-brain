"""The ``BRAIN_FETCH_*`` settings: bounds and start-up refusals (M04-1 criteria 5 and 11).

Every rejected value holds a canary; the error text never repeats it.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from brain.config import Settings
from tests.core.fetch_support import SOURCE, entry

CANARY = "LEAK-CANARY-SETTING"


def _refused(values: dict[str, Any]) -> str:
    with pytest.raises(ValidationError) as info:
        Settings.model_validate(values)
    text = str(info.value)
    assert CANARY not in text
    assert "169.254" not in text
    assert "10.9.8" not in text
    return text


def test_defaults() -> None:
    settings = Settings()
    assert settings.fetch_allow == []
    assert settings.fetch_ports == [80, 443]
    assert settings.fetch_connect_timeout_seconds == 10
    assert settings.fetch_read_timeout_seconds == 30
    assert settings.fetch_total_timeout_seconds == 120
    assert settings.fetch_dns_timeout_seconds == 5
    assert settings.fetch_max_redirects == 5
    assert settings.fetch_ca_file is None
    assert settings.fetch_user_agent == "brain/0.1.0"


@pytest.mark.parametrize(
    ("name", "good", "bad"),
    [
        ("fetch_connect_timeout_seconds", [0.1, 60], [0, -1, 60.01]),
        ("fetch_read_timeout_seconds", [0.1, 300], [0, 300.5]),
        ("fetch_total_timeout_seconds", [0.1, 900], [0, 901]),
        ("fetch_dns_timeout_seconds", [0.1, 30], [0, 31]),
        ("fetch_max_redirects", [0, 10], [-1, 11]),
    ],
)
def test_number_bounds(name: str, good: list[float], bad: list[float]) -> None:
    for value in good:
        assert getattr(Settings.model_validate({name: value}), name) == value
    for value in [*bad, True, False]:
        assert name in _refused({name: value})


def test_ports() -> None:
    assert Settings.model_validate({"fetch_ports": [1, 65535]}).fetch_ports == [1, 65535]
    for bad in ([0], [65536], [True], [], ["x"]):
        assert "fetch_ports" in _refused({"fetch_ports": bad})


def test_ports_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_FETCH_PORTS", "[80, 8443]")
    monkeypatch.setenv(
        "BRAIN_FETCH_ALLOW", json.dumps([entry("wiki.test", [8080], ["10.0.0.0/8"])])
    )
    settings = Settings()
    assert settings.fetch_ports == [80, 8443]
    assert settings.fetch_allow[0].host == "wiki.test"
    assert settings.fetch_allow[0].sources == [SOURCE]


def test_user_agent() -> None:
    assert Settings.model_validate({"fetch_user_agent": "a b/1"}).fetch_user_agent == "a b/1"
    for bad in ("", " lead", "x" * 201, f"{CANARY}\r\n", f"{CANARY}\u00e9", f"{CANARY}\x00"):
        assert "fetch_user_agent" in _refused({"fetch_user_agent": bad})


def _with(**changes: Any) -> dict[str, Any]:
    item = entry("wiki.test", [8080], ["10.0.0.0/8"]) | changes
    return {"fetch_allow": [entry("ok.test", [80], ["10.0.0.0/8"]), item]}


@pytest.mark.parametrize(
    "changes",
    [
        {"networks": ["0.0.0.0/0"]},
        {"networks": ["::/0"]},
        {"networks": ["169.254.0.0/16"]},
        {"networks": ["10.0.0.0/8", "169.254.169.254/32"]},
        {"networks": ["::ffff:169.254.0.0/112"]},
        {"networks": ["fe80::/10"]},
        {"networks": [f"10.9.8.0/24{CANARY}"]},
        {"networks": ["10.9.8.1/24"]},  # host bits set
        {"networks": []},
        {"host": f"*.{CANARY.lower()}.test"},
        {"host": f"{CANARY}.123"},
        {"host": "127.1"},
        {"host": ""},
        {"host": f"[fe80::1%{CANARY}]"},
        {"sources": [f"{CANARY}"]},
        {"sources": []},
        {"sources": "not-a-list"},
        {"ports": [0]},
        {"ports": [65536]},
        {"ports": []},
        {"ports": [True]},
        {"ports": ["80"]},
        {"plain_http_credentials": "yes"},
        {"unknown_key": CANARY},
    ],
)
def test_allow_list_start_up_refusals(changes: dict[str, Any]) -> None:
    text = _refused(_with(**changes))
    assert "fetch_allow.1" in text  # the setting and the entry's position


def test_allow_list_missing_keys_are_refused() -> None:
    for key in ("sources", "host", "ports", "networks"):
        item = entry("wiki.test", [8080], ["10.0.0.0/8"])
        del item[key]
        assert "fetch_allow.0" in _refused({"fetch_allow": [item]})


def test_allow_list_normalises_the_host() -> None:
    settings = Settings.model_validate(
        {
            "fetch_allow": [
                entry("Wiki.TEST", [80], ["10.0.0.0/8"]),
                entry("[::1]", [80], ["::1/128"]),
            ]
        }
    )
    assert [item.host for item in settings.fetch_allow] == ["wiki.test", "[::1]"]
