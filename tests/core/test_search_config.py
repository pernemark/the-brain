"""The connection settings of the search index (``docs/work/M08-11.md`` criterion 3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from brain.config import Settings

CANARY = "zz-canary-4410"  # synthetic; stands for a value the operator got wrong
HTTPS = "https://search.example.test:9200"
CA = Path("/etc/brain/ca.pem")


def test_defaults_have_no_credential() -> None:
    settings = Settings()
    assert settings.search_username is None
    assert settings.search_ca_file is None


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9200",
        "http://127.8.9.10",
        "http://[::1]:9200",
        "http://localhost:9200",
        "https://127.0.0.1:9200",
        "https://localhost",
        HTTPS,
    ],
)
def test_accepted_urls(url: str) -> None:
    assert Settings(search_url=url).search_url == url


@pytest.mark.parametrize("url", ["https://127.0.0.1:9200", "https://localhost:9200", HTTPS])
def test_a_credential_and_a_ca_file_over_https(url: str) -> None:
    made = Settings(search_url=url, search_username="u s~er", search_ca_file=CA)
    assert made.search_username == "u s~er"
    assert made.search_ca_file == CA


@pytest.mark.parametrize(
    "host",
    [
        CANARY,
        f"localhost.{CANARY}.test",
        "localhost.",
        f"127.0.0.1.{CANARY}.test",
        "127.1",
        "0.0.0.0",
        "192.0.2.7",
        "128.0.0.1",
        "[::]",
        "[::2]",
        "[::1%25eth0]",
        "[::ffff:127.0.0.1]",
        "[2001:db8::1]",
    ],
)
def test_http_outside_loopback_is_refused(host: str) -> None:
    text = _refusal(search_url=f"http://{host}:9200")
    assert "search_url must be https" in text
    assert host not in text


@pytest.mark.parametrize(
    "url",
    [
        f"http://127.0.0.1\\.{CANARY}",
        f"http://127.0.0.1\\@{CANARY}",
        f"https://{CANARY}\x7f",
        f"https://{CANARY}\n",
        f" https://{CANARY}",
        f"https://{CANARY}\u3002test",
        f"https://admin:{CANARY}@search.example.test",
    ],
)
def test_urls_that_parsers_may_read_differently_are_refused(url: str) -> None:
    assert "search_url must be an http or https base URL" in _refusal(search_url=url)


@pytest.mark.parametrize(
    ("values", "named"),
    [
        ({"search_url": "http://127.0.0.1", "search_username": CANARY}, "search_username needs"),
        ({"search_username": CANARY}, "search_username needs"),
        ({"search_url": "http://localhost", "search_ca_file": f"/{CANARY}"}, "search_ca_file need"),
        ({"search_url": HTTPS, "search_ca_file": CANARY}, "search_ca_file must"),
        ({"search_url": HTTPS, "search_username": ""}, "search_username must"),
        ({"search_url": HTTPS, "search_username": f"{CANARY}:x"}, "search_username must"),
        ({"search_url": HTTPS, "search_username": f"{CANARY}\n"}, "search_username must"),
        ({"search_url": HTTPS, "search_username": f"{CANARY}é"}, "search_username must"),
        ({"search_url": HTTPS, "search_username": CANARY * 10}, "search_username must"),
    ],
)
def test_refused_combinations_name_the_setting(values: dict[str, Any], named: str) -> None:
    assert named in _refusal(**values)


def test_no_setting_holds_a_password_or_turns_verification_off() -> None:
    """The search settings are exactly these; a new one is a reviewed change of this list."""
    assert {name for name in Settings.model_fields if name.startswith("search_")} == {
        "search_url",
        "search_index",
        "search_timeout_seconds",
        "search_index_replicas",
        "search_username",
        "search_ca_file",
    }


def test_repr_leaves_the_connection_names_out() -> None:
    made = Settings(
        search_url=HTTPS,
        search_username=CANARY,
        search_ca_file=Path(f"/{CANARY}"),
    )
    assert CANARY not in repr(made) + str(made)


def _refusal(**values: Any) -> str:
    with pytest.raises(ValidationError) as caught:
        Settings(**values)
    text = f"{caught.value} {caught.value!r}"
    assert CANARY not in text
    return text
