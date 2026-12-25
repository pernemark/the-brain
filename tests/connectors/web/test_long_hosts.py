"""A long host name costs little, and every other host comes out as before (criteria 1 to 3 of
``docs/work/M12-90.md``). What reaches the ``idna`` codec is counted; nothing here is timed.
"""

from __future__ import annotations

import random
import unicodedata
from collections.abc import Iterable
from encodings import idna

import pytest

from brain.connectors.web.config_policy import WebConfigError
from brain.connectors.web.connector_config_policy import parse_web_config
from brain.connectors.web.host_policy import MAX_HOST_TEXT, normal_host
from brain.connectors.web.url_policy import Refused, normalise
from brain.core.connector_api import MAX_URL_BYTES

from .host_support import (
    DOTS,
    GROWING,
    REMOVED,
    SCRIPTS,
    WIDE,
    host_before,
    labels_of,
    made_up_host,
    nfkc,
    watched,
)

MOST = 57  # of the letters below that a label can hold
SHY = "\u00ad"
CJK = "\u6771"
FDFA = "\ufdfa"  # its NFKC form has 18 characters
APART = unicodedata.normalize("NFD", "\u1ec7")  # one letter in three characters

# --- the same hosts (criterion 1) ---


def test_made_up_hosts_come_out_as_before() -> None:
    rng = random.Random(20261225)
    total = good = 0
    kinds: dict[str, list[int]] = {}
    for _ in range(20_000):
        text = made_up_host(rng)
        found = normal_host(text)
        assert found == host_before(text), ascii(text)
        total += 1
        good += found is not None
        for kind in _kinds(text):
            kinds.setdefault(kind, [0, 0])[found is not None] += 1
    assert total >= 20_000
    assert good * 4 >= total
    # Each kind was tried, and refused as well as accepted where a host of it can be good.
    assert min(kinds.pop("empty label")) == 0
    assert set(kinds) == {
        "ascii", "removed", "apart", "growing", "right to left", "xn--", "final dot", "long label",
        "over 253", *(f"dot {ord(dot):x}" for dot in DOTS),
    }  # fmt: skip
    assert all(min(pair) >= 20 for pair in kinds.values()), kinds


def _kinds(text: str) -> Iterable[str]:
    labels = labels_of(text)
    if text.isascii():
        yield "ascii"
    if set(text) & set(REMOVED):
        yield "removed"
    if len(unicodedata.normalize("NFC", text)) < len(text):
        yield "apart"
    if set(text) & set(GROWING):
        yield "growing"
    if any(unicodedata.bidirectional(char) in ("R", "AL") for char in text):
        yield "right to left"
    if any(label.lower().startswith("xn--") for label in labels):
        yield "xn--"
    if len(text) > 1 and text[-1] in DOTS:
        yield "final dot"
    if "" in labels[:-1]:
        yield "empty label"
    if any(len(label) > 63 for label in labels):
        yield "long label"
    if len(text) > 253:
        yield "over 253"
    for dot in DOTS:
        if dot in text:
            yield f"dot {ord(dot):x}"


FULL = ".".join(["a" * 63, "b" * 63, "c" * 63, "d" * 61])  # 253 characters
WIDE_FULL = ".".join([WIDE[0] * 63, WIDE[1] * 63, WIDE[2] * 63, WIDE[3] * 61])  # and prepared
TABLE = [
    ("a" + SHY * 400 + "b.test", "ab.test"),
    (APART * 30 + ".test", "xn--" + ("\u1ec7" * 30).encode("punycode").decode() + ".test"),
    ((APART * 30 + ".") * 5 + "test", "ok"),
    (WIDE[0] * 59, "a" * 59),
    (WIDE[0] * 60, "a" * 60),
    (WIDE[0] * 63, "a" * 63),
    (WIDE[0] * 64, None),
    # Punycode needs a few characters for the first of these and one for each other.
    ("\u00e9" * MOST, "ok"),
    ("\u00e9" * (MOST + 1), None),
    *(("\u00e9" * count, None) for count in (59, 60, 63, 64)),
    *((WIDE[0] * 40 + dot + WIDE[1] * 40, "a" * 40 + "." + "b" * 40) for dot in DOTS[1:]),
    (FULL, FULL),
    (FULL + ".", FULL),
    (FULL + "d", None),
    (FULL + "d.", None),
    ("a" + SHY * 510 + "b", "ab"),
    ("a" * 512, None),
    ("a" * 513, None),
    (FULL + SHY * 259, FULL),
    *((WIDE_FULL + dot, FULL) for dot in ("", *DOTS)),
    *((WIDE_FULL + WIDE[3] + dot, None) for dot in ("", *DOTS)),
    (WIDE_FULL.replace(".", DOTS[1]) + DOTS[1], FULL),
    (CJK * 512, None),
    ((FDFA + ".") * 256, None),
    ("\u2024".join([WIDE[0] * 30] * 2), "a" * 30 + "." + "a" * 30),  # one label with a dot in it
    (SHY, None),
    (SHY + ".test", None),
]


@pytest.mark.parametrize(("text", "expected"), TABLE, ids=range(len(TABLE)))
def test_table(text: str, expected: str | None) -> None:
    assert len(text) <= 513
    found = normal_host(text)
    assert found == host_before(text)
    assert (found is not None) if expected == "ok" else (found == expected)


# --- what is refused now (criterion 2) ---

ONE_OVER = "a" + SHY * 511 + "b"


def test_over_512_characters_a_name_that_would_shrink_is_refused() -> None:
    assert len(ONE_OVER) == MAX_HOST_TEXT + 1 == 513
    assert host_before(ONE_OVER) == "ab"
    assert normal_host(ONE_OVER) is None
    assert normalise(f"https://{ONE_OVER}/") == Refused("host")
    assert normalise(f"https://{ONE_OVER[1:]}/") == normalise("https://b/")


@pytest.mark.parametrize("key", ["seeds", "include", "exclude", "sitemaps"])
@pytest.mark.parametrize("host", [ONE_OVER + ".test", CJK * 2700], ids=["513", "2700"])
def test_in_the_settings_it_is_an_invalid_entry(key: str, host: str) -> None:
    bad = {"url": f"https://{host}/"} if key in ("seeds", "sitemaps") else {"host": host}
    config: dict[str, object] = {"seeds": [{"url": "https://site.test/"}]}
    with watched() as asked, pytest.raises(WebConfigError) as caught:
        parse_web_config(config | {key: [bad]})
    assert str(caught.value) == f"web setting '{key}' entry 1 is invalid"
    assert host not in repr(caught.value)
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)
    assert all(text.isascii() for text in asked.everything)


# --- the bound is counted (criterion 3) ---


def a_label(decoded: str) -> str:
    return "xn--" + decoded.encode("punycode").decode("ascii")


def _prepared(label: str) -> int:
    """The length of the prepared form; what ``nameprep`` prohibits is no name at all."""
    return len(label if label.isascii() else idna.nameprep(label))


def _total(lengths: list[int]) -> int:
    """At least the length of the name's ASCII form, with one for the last label and for a dot."""
    return sum(length + 1 for length in lengths)


def _random_cjk(rng: random.Random, count: int) -> str:
    return "".join(chr(rng.randint(0x4E00, 0x9FA5)) for _ in range(count))


def _shapes() -> list[str]:
    rng = random.Random(90)
    hosts = [_random_cjk(rng, count) for count in (59, 253, 512, 513, 1300, 1536, 2700)]
    hosts += [
        ".".join(_random_cjk(rng, 63) for _ in range(8)),
        ".".join([FDFA * 12] * 28),
        ".".join([FDFA * 3] * 28),
        ".".join([CJK] * 256),
        ".".join([CJK] * 127) + ".",
        ".".join([FDFA] * 80),
        WIDE_FULL + ".",
        WIDE_FULL + WIDE[3],
        WIDE_FULL + "." + (WIDE[0] + ".") * 100,
        FDFA * 512,
        FDFA * 2700,
        "\u3300" * 300,
        SHY * 512,
        SHY * 4000,
        APART * 170,
        APART * 1300,
        "a" * 254,
        "a" * 255,
        "a" * 8000,
        ("a" * 63 + ".") * 120,
        "a" * 7900 + CJK,
        a_label(FDFA * 50),
        ".".join([a_label(FDFA * 50)] * 4),
        a_label("\u00df" * 45),  # its own NFKC form, but prepared it has 90 characters
        ".".join([a_label("\u00df" * 45), a_label("\u1f80" * 40)]),
        a_label("\u00fc" * 50) + ".test",
        a_label(CJK * 20) + "\u3002" + CJK * 20,
        "xn--" + "9" * 59,
    ]
    return hosts


def check_bound(text: str) -> int:
    with watched() as asked:
        found = normal_host(text)
    assert all(len(each) <= MAX_HOST_TEXT for each in asked.everything), ascii(text[:80])
    # A name in ASCII has no other form: the codec only measures its labels, whatever they are.
    for each in asked.encoded:
        if not each.isascii():
            lengths = [_prepared(label) for label in labels_of(each)]
            assert max(lengths) <= 63, ascii(each)
            assert _total(lengths) <= 255, ascii(each)
    assert all(_prepared(label) <= 63 for label in asked.codec)
    # The bound's own calls for the text: its labels, once each.
    assert sum(map(len, asked.bound)) <= len(text)
    assert sum(len(nfkc(label)) for label in asked.bound) <= 1536
    # None is prepared after the one that makes the name too long.
    assert _total([_prepared(label) for label in asked.bound[:-1]]) <= 255, ascii(text[:80])
    # Then those for the decoded form of an ``xn--`` label, which has 59 characters at most.
    decoded = asked.bound_later + asked.encoded[1:]
    assert all(len(each) <= 59 and nfkc(each) == each for each in decoded), ascii(text[:80])
    assert sum(map(len, asked.bound_later)) <= 253
    if found is not None:
        assert asked.encoded[0] == text
    return asked.characters


@pytest.mark.parametrize("text", _shapes(), ids=range(len(_shapes())))
def test_what_the_codec_is_given_has_a_bound(text: str) -> None:
    assert len(text.encode()) <= MAX_URL_BYTES
    check_bound(text)


def test_what_the_codec_is_given_has_a_bound_for_made_up_hosts() -> None:
    rng = random.Random(3)
    longest = 0
    for _ in range(3000):
        text = made_up_host(rng, MAX_URL_BYTES)
        if rng.random() < 0.3:
            piece = rng.choice((rng.choice(rng.choice(SCRIPTS)), rng.choice(REMOVED + GROWING)))
            text += piece * rng.choice((64, 300, 600, 1400, 2500))
        while len(text.encode()) > MAX_URL_BYTES:
            text = text[: len(text) // 2]
        check_bound(text)
        longest = max(longest, len(text))
    assert longest > 2000


def test_the_watch_sees_the_way_of_before() -> None:
    with watched() as asked:
        host_before(CJK * 300 + ".test")
        host_before(a_label(FDFA * 50))
    assert asked.encoded == [CJK * 300 + ".test", a_label(FDFA * 50), FDFA * 50]
    assert asked.codec == [CJK * 300, FDFA * 50]
    assert (asked.bound, asked.bound_later) == ([], [])


@pytest.mark.parametrize(
    "text", [CJK * 2700, FDFA * 512, "a" * 255], ids=["long", "grows", "ascii"]
)
def test_text_over_a_bound_reaches_neither(text: str) -> None:
    with watched() as asked:
        assert normal_host(text) is None
    assert asked.everything == []


def test_a_decoded_label_that_is_not_in_its_nfkc_form_reaches_neither() -> None:
    text = a_label(FDFA * 50)
    assert len(text) == 57
    with watched() as asked:
        assert normal_host(text) is None
    assert asked.everything == [text]


def test_a_name_that_is_too_long_reaches_nothing_after_the_label_that_shows_it() -> None:
    with watched() as asked:
        assert normal_host(".".join([FDFA] * 80)) is None
    assert (asked.encoded, asked.codec) == ([], [])
    assert asked.bound == [FDFA] * 14  # each has 18 characters: 13 of them are 247 with the dots


def test_twice_as_many_links_ask_for_twice_as_much() -> None:
    def asked_by(texts: list[str]) -> int:
        with watched() as asked:
            for text in texts:
                normalise(f"https://{text}/")
        return asked.characters

    links = _shapes()
    once = asked_by(links)
    assert asked_by(links * 2) == 2 * once > 0
    assert once <= 5 * MAX_HOST_TEXT * len(links)
