"""M12-59 criteria 2, 5 and 6: an exclude prefix whose last name can go on (all pure)."""

from __future__ import annotations

import random
import unicodedata
from collections import Counter

import pytest

from brain.connectors.web import path_policy
from brain.connectors.web.config_policy import parse_rules
from brain.connectors.web.url_policy import WebUrl, normalise

SITE = "https://site.test"
SPELLINGS = ("priv%C3%A9", "prive%CC%81", "PRIV%C3%89", "PRIVE%CC%81")


def check(path: str, prefix: str) -> str | None:
    address = normalise(SITE + path)
    assert isinstance(address, WebUrl), path
    return parse_rules([{"host": "site.test"}], [{"path_prefix": prefix}]).check(address)


@pytest.mark.parametrize("prefix", ["/prive", "/priv%C3%A9"])
@pytest.mark.parametrize("slashes", ["/", "//"])
@pytest.mark.parametrize("name", SPELLINGS)
def test_each_spelling_of_the_letter(prefix: str, slashes: str, name: str) -> None:
    for path in (f"{slashes}{name}/a", f"{slashes}{name}", f"{slashes}{name}e/a"):
        assert check(path, prefix) == "excluded", path


@pytest.mark.parametrize(
    ("prefix", "path", "expected"),
    [
        # Accents are sorted, one below the letter before one above it: the address does not begin
        # with the rule's text, composed or decomposed.
        ("/priv%C3%A9", "//prive%CC%A3%CC%81/a", "excluded"),
        ("/prive%CC%81", "//prive%CC%81%CC%A3/a", "excluded"),
        ("/%C3%A0", "//%C3%A0%CC%96/a", "excluded"),
        ("/priv%E1%BA%B9%CC%81", "//prive%CC%81%CC%A3/a", "excluded"),
        # Folding makes a letter of the iota below, so the accent stands behind another letter.
        ("/%E1%BE%80", "//%E1%BE%80%CC%82/a", "excluded"),
        # The accents of the rule are asked for, each as often as it stands there.
        ("/priv%C3%A9", "//prive%CC%A3/a", None),
        ("/priv%C3%A9", "//prive/a", None),
        ("/priv%C3%A9", "//prives%CC%81/a", None),
        ("/prive%CC%81%CC%81", "//priv%C3%A9/a", None),
        ("/prive%CC%81%CC%81", "//priv%C3%A9%CC%81/a", "excluded"),
        # The accents inside the rule's text are part of a whole letter.
        ("/pr%C3%ADve", "//pri%CC%81ve%CC%81/a", "excluded"),
        ("/prive", "//pr%C3%ADve/a", None),
        # Whole names stay whole, before the last one and with a slash at the end.
        ("/priv%C3%A9/", "/prive/a", None),
        ("/prive/", "/priv%C3%A9/a", None),
        ("/prive/", "//prive%CC%81/a", None),
        ("/prive/b", "//prive%CC%81/b", None),
        ("/priv%C3%A9/e", "//PRIVE%CC%81/e%CC%81", "excluded"),
        # Without case is more than in lower case.
        ("/stra%C3%9Fe/", "//STRASSE/a", "excluded"),
        ("/stra%C3%9Fe", "//STRASSE%CC%81/a", "excluded"),
        ("/stra%C3%9F", "//STRAS/a", None),
        # Folding takes this letter apart; a rule and an address that write it differently.
        ("/\u0390", "//\u03aa%CC%81/a", "excluded"),
        ("/\u0390", "//\u03aa%CC%81%CC%A3/a", "excluded"),
        ("/\u0390", "//\u03aa/a", None),
        # A Greek question mark becomes ";" only when it is composed or decomposed: it cuts nothing.
        ("/a;", "//a%CD%BEx/b", None),
        ("/a;x", "//a%CD%BEx/b", None),
        ("/a%CD%BE", "//a%CD%BEx/b", "excluded"),
        ("/a%CD%BE", "//a;x/b", None),
        # A Korean syllable covers those that add a final consonant to it.
        ("/\uac00", "//\uac01/a", "excluded"),
        ("/\uac01", "//\uac00/a", None),
        # What follows a ";" is compared in the same way when the rule has one.
        ("/docs;v=e", "//docs;V=%C3%A9/a", "excluded"),
        ("/docs;v=%C3%A9", "//docs;v=e%CC%A3%CC%81", "excluded"),
        ("/docs;v=%C3%A9", "//docs;v=e", None),
        ("/doce;v", "//doc%C3%A9;v/a", None),
        # Bytes that are not UTF-8 are no letters.
        ("/%E9", "//%E9%CC%81/a", "excluded"),
        ("/priv%E9", "//priv%C3%A9/a", None),
        # A full-width letter is another letter, although a server may not think so.
        ("/a", "//%EF%BD%81/x", None),
        # An accent alone.
        ("/%CC%81", "//%CC%A3%CC%81/a", "excluded"),
        ("/%CC%81", "//%CC%A3/a", None),
    ],
)
def test_a_further_accent(prefix: str, path: str, expected: str | None) -> None:
    assert check(path, prefix) == expected


def test_a_prefix_that_ends_at_two_dots_is_plain_text() -> None:
    """Criterion 6 and decision 3."""
    for prefix in ("/x/%252e%252e", "/x/.%252E"):
        assert check("/x/%252e%252e/a", prefix) == "excluded"
        assert check("/x/..foo", prefix) is None
        assert check("//x/..foo", prefix) is None
        assert check("/x/a", prefix) is None
    assert check("//x/...", "/x/%252e%252e%252e") == "excluded"


# Criterion 5. Fixed seed; names of one letter and what it carries, in every order.
LETTERS = ["a", "e", "A", "\u00e9", "\u00e0", "\u1ea1", "\u1f00", "\u1f80", "\u0390", "o", "\u01a1"]
ACCENTS = ["\u0301", "\u0300", "\u0302", "\u0308", "\u0316", "\u0323", "\u0327", "\u0345"]


def composed(name: str) -> str:
    """How a name was compared up to this item; written apart from the code under test."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def folded(name: str) -> str:
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def starts(prefix: str, address: str) -> bool:
    """The other comparison of decision 1, apart from the code too."""
    marks = "".join(ACCENTS) + "\u0313\u031b"
    letters = folded(prefix).rstrip(marks)
    if not folded(address).startswith(letters):
        return False
    wanted = folded(prefix)[len(letters) :]
    behind = folded(address)[len(letters) :]
    carried = behind[: len(behind) - len(behind.lstrip(marks))]
    return all(carried.count(accent) >= wanted.count(accent) for accent in wanted)


def test_nothing_that_was_excluded_comes_in() -> None:
    rng = random.Random(1259)
    seen: Counter[str] = Counter()

    def name() -> str:
        return rng.choice(LETTERS) + "".join(rng.choices(ACCENTS, k=rng.randint(0, 3)))

    for _ in range(15_000):
        prefix, address = name(), rng.choice(["", "b"]) + name()
        if rng.random() < 0.7:  # the same letter, with others beside its accents
            more = [*prefix[1:], *rng.choices(ACCENTS, k=rng.randint(0, 2))]
            rng.shuffle(more)
            address = prefix[0] + "".join(more)
        slashes = rng.choice(["/", "//"])
        before = composed(address).startswith(composed(prefix))
        if slashes == "/":
            before = before or address.startswith(prefix)
        now = before or starts(prefix, address)
        assert (check(f"{slashes}{address}/x", f"/{prefix}") == "excluded") == now, (
            ascii(prefix),
            ascii(address),
        )
        seen["excluded before"] += before
        seen["excluded now only"] += now and not before
        seen["in scope"] += not now
        seen["composed only"] += before and not starts(prefix, address)
    assert len(seen) == 4
    assert min(seen.values()) > 100, seen


def test_an_address_is_taken_apart_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """For 200 rules without a slash at the end; each rule once as well."""
    calls: Counter[str] = Counter()
    real = path_policy._decomposed

    def counted(text: str) -> str:
        calls[text] += 1
        return real(text)

    monkeypatch.setattr(path_policy, "_decomposed", counted)
    rules = [{"path_prefix": f"/r{number}"} for number in range(200)]
    scope = parse_rules([{"host": "site.test"}], rules)
    for path in ("/a/b", "/c/b"):
        address = normalise(SITE + path)
        assert isinstance(address, WebUrl)
        assert scope.check(address) is None
    assert set(calls.values()) == {1}
    assert len(calls) == 202


def test_a_dot_segment_plain_or_escaped() -> None:
    for path in ("/a/../b", "/a//%2e%2E/b", "/a/.%2e", "/%2e", "/a/./b", "/..", "/a/%2e/"):
        assert path_policy.has_dot_segment(path), path
    for path in ("", "/", "/a//b", "/a.b/", "/.../a", "/a/%2e%2e%2e", "/a/..;x", "/..%2Fa", "/.a"):
        assert not path_policy.has_dot_segment(path), path
