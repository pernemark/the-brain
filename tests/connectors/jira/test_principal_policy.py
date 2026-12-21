"""Jira principal ids and the instance key (M06-5 criterion 10).

Synthetic: invented group names, user keys and application keys; hosts under ``example.test``
(RFC 2606).
"""

from __future__ import annotations

import random
import unicodedata

import pytest
from tests.connectors.jira.builders import INSTANCE, decode

from brain.connectors.jira import (
    app_principal,
    authenticated_principal,
    fold_group_name,
    group_principal,
    instance_key,
    user_principal,
)
from brain.core.connector_api import InvalidValue, parse_principal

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
    prefix = f"jira:{kind}/{instance}/"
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
    application = app_principal(INSTANCE, name)
    assert application is not None
    assert decode(_escaped(application.value, "app")) == name
    assert parse_principal(group.value) == group


def test_escape_forms() -> None:
    plain = group_principal(INSTANCE, "åsa")
    assert plain is not None
    assert plain.value == f"jira:group/{INSTANCE}/åsa"  # form A keeps NFC letters
    nfd = group_principal(INSTANCE, unicodedata.normalize("NFD", "å"))
    assert nfd is not None
    assert nfd.value == f"jira:group/{INSTANCE}/a%CC%8A"  # form B: ASCII only
    spaced = group_principal(INSTANCE, "a b%")
    assert spaced is not None
    assert spaced.value == f"jira:group/{INSTANCE}/a%20b%25"


def test_injective_on_a_generated_set() -> None:
    rng = random.Random(65)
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


def test_user_keys_and_app_keys_never_fold() -> None:
    for build, kind in ((user_principal, "user"), (app_principal, "app")):
        upper = build(INSTANCE, "Key-ABC")
        lower = build(INSTANCE, "key-abc")
        assert upper is not None
        assert lower is not None
        assert upper != lower
        assert decode(_escaped(upper.value, kind)) == "Key-ABC"


def test_the_four_kinds() -> None:
    assert user_principal(INSTANCE, "JIRAUSER10001") == parse_principal(
        f"jira:user/{INSTANCE}/JIRAUSER10001"
    )
    assert group_principal(INSTANCE, "dev") == parse_principal(f"jira:group/{INSTANCE}/dev")
    assert app_principal(INSTANCE, "jira-software") == parse_principal(
        f"jira:app/{INSTANCE}/jira-software"
    )
    assert authenticated_principal(INSTANCE) == parse_principal(f"jira:authenticated/{INSTANCE}")
    assert authenticated_principal("") is None
    assert authenticated_principal("a" * 257) is None


def test_too_long_is_dropped() -> None:
    room = 256 - len(INSTANCE) - 1
    assert user_principal(INSTANCE, "k" * room) is not None
    assert user_principal(INSTANCE, "k" * (room + 1)) is None
    assert group_principal(INSTANCE, "%" * (room // 3)) is not None
    assert group_principal(INSTANCE, "%" * (room // 3 + 1)) is None
    assert app_principal(INSTANCE, "k" * (room + 1)) is None
    assert user_principal(INSTANCE, "") is None
    assert group_principal(INSTANCE, "") is None
    assert app_principal(INSTANCE, "") is None


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://jira.example.test", "jira.example.test"),
        ("https://jira.example.test/", "jira.example.test"),
        ("http://jira.example.test", "jira.example.test"),
        ("https://jira.example.test:443/", "jira.example.test"),
        ("http://jira.example.test:80", "jira.example.test"),
        ("https://jira.example.test:8443", "jira.example.test:8443"),
        ("https://jira.example.test:08443", "jira.example.test:8443"),
        ("http://jira.example.test:443", "jira.example.test:443"),
        ("https://JIRA.Example.TEST/Jira/", "jira.example.test%2FJira"),
        ("HTTPS://jira.example.test/a/b", "jira.example.test%2Fa%2Fb"),
        ("https://jira.example.test/a,b/%41/å", "jira.example.test%2Fa%2Cb%2F%2541%2F%C3%A5"),
    ],
)
def test_instance_key_forms(url: str, key: str) -> None:
    assert instance_key(url) == key


@pytest.mark.parametrize(
    "url",
    [
        "https://jira.example.test/secret-path?x",
        "https://user:secret@jira.example.test",
        "https://user@jira.example.test",
        "https://jira.example.test/?q=1",
        "https://jira.example.test/?",
        "https://jira.example.test/#top",
        "https://jirá.example.test",
        "https://xn--jira.example.test\u00a0",
        "ftp://jira.example.test",
        "file:///etc/passwd",
        "jira.example.test",
        "//jira.example.test",
        "https://",
        "https://jira.example.test:0",
        "https://jira.example.test:65536",
        "https://jira.example.test:12a",
        "https://jira.example.test:",
        "https://ji\tra.example.test",
        "https://jira.example.test/a b",
        "https://[::1]/",
        "https://jira..example.test",
        "https://jira.example.test/" + "p" * 110,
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
    host = "jira.example.test"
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
            for build in (group_principal, user_principal, app_principal):
                principal = build(instance, name)
                assert principal is not None
                ids.add(principal.value)
    assert len(ids) == 24
    assert authenticated_principal(plain) != authenticated_principal(pathed)
    assert group_principal(plain, "x/y") != group_principal(pathed, "y")
