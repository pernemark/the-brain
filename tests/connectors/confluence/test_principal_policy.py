"""Confluence principal ids and the instance key (M06-1 criteria 9 and 10).

Synthetic: invented group names and user keys; hosts under ``example.org`` (RFC 2606).
"""

from __future__ import annotations

import random
import unicodedata

import pytest

from brain.connectors.confluence import (
    fold_group_name,
    group_principal,
    instance_key,
    user_principal,
)
from brain.core.connector_api import InvalidValue, parse_principal
from tests.connectors.confluence.builders import INSTANCE, decode

NAMES = [
    "dev team",
    "a,b",
    "100%",
    "a/b",
    "a:b",
    "nul\x00x",
    "lone\ud800x",
    "zero\u200bwidth",
    "cgj\u034fx",
    "hangul\u3164x",
    "nbsp\u00a0x",
    "\u0301leading-mark",
    unicodedata.normalize("NFD", "Åsa-gruppen"),
    unicodedata.normalize("NFC", "Åsa-gruppen-øæ"),
    "plain",
    "tab\tx",
    "line\nx",
    "%2F",
    "public",
    "e\u0301",
]


def _escaped(principal_value: str, kind: str, instance: str = INSTANCE) -> str:
    prefix = f"confluence:{kind}/{instance}/"
    assert principal_value.startswith(prefix)
    return principal_value.removeprefix(prefix)


@pytest.mark.parametrize("name", NAMES, ids=range(len(NAMES)))
def test_round_trip(name: str) -> None:
    folded = fold_group_name(name)
    group = group_principal(INSTANCE, folded)
    assert group is not None
    escaped = _escaped(group.value, "group")
    assert "/" not in escaped
    assert decode(escaped) == folded
    user = user_principal(INSTANCE, name)
    assert user is not None
    assert decode(_escaped(user.value, "user")) == name
    assert parse_principal(group.value) == group


def test_escape_forms() -> None:
    plain = group_principal(INSTANCE, "åsa")
    assert plain is not None
    assert plain.value == f"confluence:group/{INSTANCE}/åsa"  # form A keeps NFC letters
    nfd = group_principal(INSTANCE, unicodedata.normalize("NFD", "å"))
    assert nfd is not None
    assert nfd.value == f"confluence:group/{INSTANCE}/a%CC%8A"  # form B: ASCII only
    spaced = group_principal(INSTANCE, "a b%")
    assert spaced is not None
    assert spaced.value == f"confluence:group/{INSTANCE}/a%20b%25"
    leading = group_principal(INSTANCE, "\u0301a")
    assert leading is not None
    assert leading.value == f"confluence:group/{INSTANCE}/%CC%81a"  # a leading mark is escaped


def test_injective_on_a_generated_set() -> None:
    rng = random.Random(61)
    alphabet = "aAbß%/,: \t\x00\u200b\u034f\u3164\u00a0\u0301eE\u00e9\ud800s"
    inputs = {"".join(rng.choice(alphabet) for _ in range(rng.randint(1, 6))) for _ in range(5000)}
    seen: dict[str, str] = {}
    for value in sorted(inputs):
        principal = user_principal(INSTANCE, value)
        assert principal is not None
        assert principal.value not in seen, (seen.get(principal.value), value)
        seen[principal.value] = value
        assert decode(_escaped(principal.value, "user")) == value
    assert len(seen) == len(inputs)


def test_group_names_fold_case_but_not_casefold() -> None:
    assert group_principal(INSTANCE, fold_group_name("Dev")) == group_principal(
        INSTANCE, fold_group_name("dev")
    )
    eszett = group_principal(INSTANCE, fold_group_name("ß"))
    double = group_principal(INSTANCE, fold_group_name("SS"))
    assert eszett is not None
    assert double is not None
    assert eszett != double
    assert decode(_escaped(eszett.value, "group")) == "ß"


def test_user_keys_never_fold() -> None:
    upper = user_principal(INSTANCE, "Key-ABC")
    lower = user_principal(INSTANCE, "key-abc")
    assert upper is not None
    assert lower is not None
    assert upper != lower
    assert decode(_escaped(upper.value, "user")) == "Key-ABC"


def test_too_long_is_dropped() -> None:
    room = 256 - len(INSTANCE) - 1
    assert user_principal(INSTANCE, "k" * room) is not None
    assert user_principal(INSTANCE, "k" * (room + 1)) is None
    assert group_principal(INSTANCE, "%" * (room // 3)) is not None
    assert group_principal(INSTANCE, "%" * (room // 3 + 1)) is None
    assert user_principal(INSTANCE, "") is None
    assert group_principal(INSTANCE, "") is None


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://wiki.example.org", "wiki.example.org"),
        ("https://wiki.example.org/", "wiki.example.org"),
        ("http://wiki.example.org", "wiki.example.org"),
        ("https://wiki.example.org:443/", "wiki.example.org"),
        ("http://wiki.example.org:80", "wiki.example.org"),
        ("https://wiki.example.org:8443", "wiki.example.org:8443"),
        ("https://wiki.example.org:08443", "wiki.example.org:8443"),
        ("http://wiki.example.org:443", "wiki.example.org:443"),
        ("https://WIKI.Example.ORG/Confluence/", "wiki.example.org%2FConfluence"),
        ("HTTPS://wiki.example.org/a/b", "wiki.example.org%2Fa%2Fb"),
        ("https://wiki.example.org/a,b/%41/å", "wiki.example.org%2Fa%2Cb%2F%2541%2F%C3%A5"),
    ],
)
def test_instance_key_forms(url: str, key: str) -> None:
    assert instance_key(url) == key


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@wiki.example.org",
        "https://user@wiki.example.org",
        "https://wiki.example.org/?q=1",
        "https://wiki.example.org/?",
        "https://wiki.example.org/#top",
        "https://wikí.example.org",
        "https://xn--wiki.example.org\u00a0",
        "ftp://wiki.example.org",
        "file:///etc/passwd",
        "wiki.example.org",
        "//wiki.example.org",
        "https://",
        "https://wiki.example.org:0",
        "https://wiki.example.org:65536",
        "https://wiki.example.org:12a",
        "https://wiki.example.org:",
        "https://wi\tki.example.org",
        "https://wiki.example.org/a b",
        "https://[::1]/",
        "https://wiki..example.org",
        "https://wiki.example.org/" + "p" * 110,
        5,
    ],
)
def test_instance_key_refusals(url: object) -> None:
    with pytest.raises(InvalidValue) as caught:
        instance_key(url)  # type: ignore[arg-type]
    message = str(caught.value)
    assert "example.org" not in message
    assert "secret" not in message
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_instance_key_length_bound() -> None:
    host = "wiki.example.org"
    path = "p" * (128 - len(host) - 3)
    assert len(instance_key(f"https://{host}/{path}")) == 128
    with pytest.raises(InvalidValue) as caught:
        instance_key(f"https://{host}/{path}p")
    assert "p" * 20 not in str(caught.value)


def test_two_instances_never_share_an_id() -> None:
    plain = instance_key("https://a.example.org")
    pathed = instance_key("https://a.example.org/x")
    assert plain != pathed
    ids = set()
    for instance in (plain, pathed):
        for name in ("x", "y", "x/y", "x%2Fy"):
            for build in (group_principal, user_principal):
                principal = build(instance, name)
                assert principal is not None
                ids.add(principal.value)
    assert len(ids) == 16
    assert group_principal(plain, "x/y") != group_principal(pathed, "y")
