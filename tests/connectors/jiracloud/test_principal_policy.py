"""Jira Cloud principal ids and the instance key (M06-11 decision 2, criterion 5).

Synthetic: made-up ids, ``.test`` hosts.
"""

from __future__ import annotations

import random
import unicodedata

import pytest

from brain.connectors.jiracloud import (
    app_principal,
    authenticated_principal,
    group_principal,
    instance_key,
    user_principal,
)
from brain.core.connector_api import InvalidValue, parse_principal
from tests.connectors.jiracloud.builders import INSTANCE, decode

IDS = [
    "712020:aaaa-bbbb",
    "a,b",
    "100%",
    "a/b",
    "Ab",
    "aB",
    "nul\x00x",
    "lone\ud800x",
    "zero\u200bwidth",
    "nbsp\u00a0x",
    "\u0301leading-mark",
    unicodedata.normalize("NFD", "Åsa"),
    "%2F",
    "public",
    "line\nx",
]


@pytest.mark.parametrize("ident", IDS, ids=range(len(IDS)))
def test_round_trip(ident: str) -> None:
    for build, kind in (
        (user_principal, "user"),
        (group_principal, "group"),
        (app_principal, "app"),
    ):
        principal = build(INSTANCE, ident)
        assert principal is not None
        assert principal.value.startswith(f"jiracloud:{kind}/{INSTANCE}/")
        escaped = principal.value.split("/", 2)[2]
        assert "/" not in escaped
        assert decode(escaped) == ident
        assert parse_principal(principal.value) == principal


def test_injective_and_nothing_folded() -> None:
    rng = random.Random(611)
    alphabet = "aAbß%/,: \t\x00\u200b\u00a0\u0301eE\u00e9\ud800s"
    inputs = {"".join(rng.choice(alphabet) for _ in range(rng.randint(1, 6))) for _ in range(5000)}
    seen: dict[str, str] = {}
    for value in sorted(inputs):
        principal = group_principal(INSTANCE, value)
        assert principal is not None
        assert principal.value not in seen, (seen.get(principal.value), value)
        seen[principal.value] = value
    assert len(seen) == len(inputs)


def test_what_builds_nothing() -> None:
    for build in (user_principal, group_principal, app_principal):
        assert build(INSTANCE, "") is None
        assert build(INSTANCE, "unknown") is None
        assert build(INSTANCE, "x" * 300) is None
        assert build("", "x") is None
        assert build(INSTANCE, 1) is None  # type: ignore[arg-type]
    assert authenticated_principal("") is None


def test_instance_key() -> None:
    assert instance_key("https://Synthetic.Example.TEST/") == INSTANCE
    assert instance_key("https://synthetic.example.test:443") == INSTANCE
    assert instance_key("https://synthetic.example.test:8443") == f"{INSTANCE}:8443"
    assert instance_key("https://synthetic.example.test/a/b/") == f"{INSTANCE}%2Fa%2Fb"
    for url in (
        "",
        "synthetic.example.test",
        "ftp://synthetic.example.test",
        "https://user@synthetic.example.test",
        "https://synthetic.example.test?q",
        "https://synthetic.example.test#f",
        "https://syn thetic.example.test",
        "https://synthetic.example.test:0",
        "https://" + "a" * 130 + ".test",
    ):
        with pytest.raises(InvalidValue) as failure:
            instance_key(url)
        assert "example" not in str(failure.value)
