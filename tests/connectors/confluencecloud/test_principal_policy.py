"""Confluence Cloud principal ids and the instance key (M06-14 criteria 2 and 8).

Synthetic: invented group and account ids; hosts under ``example.test`` (RFC 6761).
"""

from __future__ import annotations

import random
import unicodedata

import pytest

from brain.connectors.confluencecloud import (
    group_principal,
    instance_key,
    licensed_principal,
    user_principal,
)
from brain.core.connector_api import InvalidValue, parse_principal
from tests.connectors.confluencecloud.builders import INSTANCE, decode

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
    prefix = f"confluencecloud:{kind}/{instance}/"
    assert principal_value.startswith(prefix)
    return principal_value.removeprefix(prefix)


@pytest.mark.parametrize("name", NAMES, ids=range(len(NAMES)))
def test_round_trip(name: str) -> None:
    group = group_principal(INSTANCE, name)
    assert group is not None
    escaped = _escaped(group.value, "group")
    assert "/" not in escaped
    assert decode(escaped) == name
    user = user_principal(INSTANCE, name)
    assert user is not None
    assert decode(_escaped(user.value, "user")) == name
    assert parse_principal(group.value) == group


def test_escape_forms() -> None:
    plain = group_principal(INSTANCE, "åsa")
    assert plain is not None
    assert plain.value == f"confluencecloud:group/{INSTANCE}/åsa"  # form A keeps NFC letters
    nfd = group_principal(INSTANCE, unicodedata.normalize("NFD", "å"))
    assert nfd is not None
    assert nfd.value == f"confluencecloud:group/{INSTANCE}/a%CC%8A"  # form B: ASCII only
    spaced = group_principal(INSTANCE, "a b%")
    assert spaced is not None
    assert spaced.value == f"confluencecloud:group/{INSTANCE}/a%20b%25"
    leading = group_principal(INSTANCE, "\u0301a")
    assert leading is not None
    assert leading.value == f"confluencecloud:group/{INSTANCE}/%CC%81a"  # a leading mark is escaped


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


def test_no_id_is_folded() -> None:
    for build, kind in ((group_principal, "group"), (user_principal, "user")):
        upper = build(INSTANCE, "Id-ABC")
        lower = build(INSTANCE, "id-abc")
        assert upper is not None
        assert lower is not None
        assert upper != lower
        assert decode(_escaped(upper.value, kind)) == "Id-ABC"


def test_a_colon_comes_back() -> None:
    principal = user_principal(INSTANCE, "712020:abc-def")
    assert principal is not None
    assert decode(_escaped(principal.value, "user")) == "712020:abc-def"


def test_licensed() -> None:
    principal = licensed_principal("site.example.test")
    assert principal is not None
    assert principal.value == "confluencecloud:licensed/site.example.test"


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
        ("https://wiki.example.test", "wiki.example.test"),
        ("https://wiki.example.test/", "wiki.example.test"),
        ("http://wiki.example.test", "wiki.example.test"),
        ("https://wiki.example.test:443/", "wiki.example.test"),
        ("http://wiki.example.test:80", "wiki.example.test"),
        ("https://wiki.example.test:8443", "wiki.example.test:8443"),
        ("https://wiki.example.test:08443", "wiki.example.test:8443"),
        ("http://wiki.example.test:443", "wiki.example.test:443"),
        ("https://WIKI.Example.TEST/Confluence/", "wiki.example.test%2FConfluence"),
        ("HTTPS://wiki.example.test/a/b", "wiki.example.test%2Fa%2Fb"),
        ("https://wiki.example.test/a,b/%41/å", "wiki.example.test%2Fa%2Cb%2F%2541%2F%C3%A5"),
    ],
)
def test_instance_key_forms(url: str, key: str) -> None:
    assert instance_key(url) == key


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@wiki.example.test",
        "https://user@wiki.example.test",
        "https://wiki.example.test/?q=1",
        "https://wiki.example.test/?",
        "https://wiki.example.test/#top",
        "https://wikí.example.test",
        "https://xn--wiki.example.test\u00a0",
        "ftp://wiki.example.test",
        "file:///etc/passwd",
        "wiki.example.test",
        "//wiki.example.test",
        "https://",
        "https://wiki.example.test:0",
        "https://wiki.example.test:65536",
        "https://wiki.example.test:12a",
        "https://wiki.example.test:",
        "https://wi\tki.example.test",
        "https://wiki.example.test/a b",
        "https://[::1]/",
        "https://wiki..example.test",
        "https://wiki.example.test/" + "p" * 110,
        5,
    ],
)
def test_instance_key_refusals(url: object) -> None:
    with pytest.raises(InvalidValue) as caught:
        instance_key(url)  # type: ignore[arg-type]
    message = str(caught.value)
    assert "example.test" not in message
    assert "secret" not in message
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_instance_key_length_bound() -> None:
    host = "wiki.example.test"
    path = "p" * (128 - len(host) - 3)
    assert len(instance_key(f"https://{host}/{path}")) == 128
    with pytest.raises(InvalidValue) as caught:
        instance_key(f"https://{host}/{path}p")
    assert "p" * 20 not in str(caught.value)


def test_two_instances_never_share_an_id() -> None:
    plain = instance_key("https://a.example.test")
    pathed = instance_key("https://a.example.test/x")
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
