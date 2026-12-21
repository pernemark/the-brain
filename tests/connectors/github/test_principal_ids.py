"""M05-1 criterion 2: principal shapes and the host check. Synthetic hosts and ids only."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from brain.connectors.github import (
    MESSAGES,
    instance_users_principal,
    org_members_principal,
    team_principal,
    user_principal,
)
from brain.core.connector_api import MAX_KEY_BYTES, PermissionUnknown, parse_principal, text_ok

MAX_ID = 2**63 - 1


class StrSubclass(str):
    pass


def builders(host: Any, ident: Any) -> list[Callable[[], str]]:
    return [
        lambda: user_principal(host, ident),
        lambda: team_principal(host, ident),
        lambda: org_members_principal(host, ident),
        lambda: instance_users_principal(host),
    ]


def test_shapes() -> None:
    assert user_principal("github.com", 7) == "github:user/github.com/7"
    assert team_principal("github.com", 42) == "github:team/github.com/42"
    assert org_members_principal("code.example.test", 500) == (
        "github:org-members/code.example.test/500"
    )
    assert instance_users_principal("code.example.test") == (
        "github:instance-users/code.example.test"
    )


LABEL_63 = "a" * 63
HOST_200 = ".".join([LABEL_63, LABEL_63, LABEL_63, "a" * 8])
HOST_201 = ".".join([LABEL_63, LABEL_63, LABEL_63, "a" * 9])

REFUSED_HOSTS: dict[str, Any] = {
    "upper": "GitHub.com",
    "upper-tld": "github.COM",
    "trailing-dot": "github.com.",
    "port": "github.com:443",
    "path": "github.com/x",
    "slash": "/",
    "comma": "github.com,x",
    "space": "github .com",
    "leading-space": " github.com",
    "nbsp": "github\u00a0com",
    "newline": "github.com\n",
    "tab": "github.com\t",
    "zero-width": "git\u200bhub.com",
    "nul": "github.com\x00",
    "public": "public",
    "single-label": "github",
    "empty": "",
    "empty-label": "github..com",
    "leading-dot": ".github.com",
    "label-starts-hyphen": "-github.com",
    "label-ends-hyphen": "github-.com",
    "label-64": "a" * 64 + ".example.test",
    "host-201": HOST_201,
    "u-label": "b\u00fccher.example.test",
    "fullwidth-letter": "\uff47ithub.com",
    "fullwidth-dot": "github\uff0ecom",
    "ideographic-dot": "github\u3002com",
    "cyrillic-o": "gith\u0443b.com",
    "underscore": "git_hub.com",
    "scheme": "https://github.com",
    "at": "user@github.com",
    "str-subclass": StrSubclass("github.com"),
    "bytes": b"github.com",
    "none": None,
    "int": 7,
}


@pytest.mark.parametrize("host", REFUSED_HOSTS.values(), ids=REFUSED_HOSTS.keys())
def test_refused_hosts(host: Any) -> None:
    for build in builders(host, 7):
        with pytest.raises(PermissionUnknown) as raised:
            build()
        assert type(raised.value) is PermissionUnknown
        assert str(raised.value) in MESSAGES


REFUSED_IDS: dict[str, Any] = {
    "true": True,
    "false": False,
    "float": 1.0,
    "str": "7",
    "fullwidth-digit": "\uff17",
    "zero": 0,
    "negative": -7,
    "too-large": MAX_ID + 1,
    "none": None,
    "list": [7],
}


@pytest.mark.parametrize("ident", REFUSED_IDS.values(), ids=REFUSED_IDS.keys())
def test_refused_ids(ident: Any) -> None:
    for build in builders("github.com", ident)[:3]:
        with pytest.raises(PermissionUnknown) as raised:
            build()
        assert str(raised.value) in MESSAGES


def test_bounds_accepted() -> None:
    assert len(HOST_200) == 200
    assert len(HOST_201) == 201
    for build in builders(HOST_200, MAX_ID):
        value = build()
        _, _, ident = value.partition("/")
        assert HOST_200 in value
        assert len(ident) <= 256
    assert user_principal(HOST_200, MAX_ID) == f"github:user/{HOST_200}/{MAX_ID}"
    assert user_principal("xn--bcher-kva.example.test", 1) == (
        "github:user/xn--bcher-kva.example.test/1"
    )
    assert user_principal("10.0.0.1", 1) == "github:user/10.0.0.1/1"


@pytest.mark.parametrize("host", ["github.com", "code.example.test", HOST_200])
@pytest.mark.parametrize("ident", [1, 7, 10**9, MAX_ID])
def test_every_result_parses_and_passes_text_ok(host: str, ident: int) -> None:
    for build in builders(host, ident):
        value = build()
        assert type(value) is str
        assert parse_principal(value).value == value
        assert text_ok(value, MAX_KEY_BYTES)
        assert parse_principal(value).namespace == "github"
