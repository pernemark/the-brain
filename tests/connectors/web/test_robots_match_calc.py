"""All patterns of a robots.txt at once: the answers of the matcher before M12-77, at a bounded cost
(criteria 1 and 2 of ``docs/work/M12-77.md``). ``robots_reference`` holds that matcher.

A cost is a ratio of CPU seconds within one run, and never a limit in seconds. Synthetic rules only.
"""

from __future__ import annotations

import random
import statistics
import time
from collections.abc import Callable, Iterable

import pytest

from brain.connectors.web.robots_match_calc import Patterns, wildcard_characters
from brain.connectors.web.robots_policy import MAX_ROBOTS_WILDCARD_CHARS, Rules, parse
from brain.connectors.web.url_policy import MAX_URL_LENGTH, WebUrl

from .robots_reference import BOUND, LAST_OF_THE_TABLE, LONG, SHAPES, best, filled
from .site_support import SITE, url

# --- the same answer (criterion 1) ---


def target_of(address: WebUrl) -> str:
    return address.path if address.query is None else f"{address.path}?{address.query}"


def compare(rules: Rules, address: WebUrl) -> None:
    """The same length on both sides, and the same answer."""
    target = target_of(address)
    allow, disallow = best(rules.allow, target), best(rules.disallow, target)
    shown = (rules.allow, rules.disallow, target)
    assert Patterns(rules.allow).longest(target) == allow, shown
    assert Patterns(rules.disallow).longest(target) == disallow, shown
    assert rules.allows(address) == (allow >= disallow or address.path == "/robots.txt"), shown


PIECES = [
    "a",
    "b",
    "/",
    "*",
    "*",
    "**",
    "$",
    "?",
    "%62",
    "%2f",
    "%2F",
    "é",
    "%C3%A9",
    "=",
    "&",
    "ab",
]
ENDS = ["", "", "", "$", "*", "*$", "**", "$$", "*a$"]
PARTS = ["a", "b", "/", "$", "?", "%62", "%2f", "é", "%C3%A9", "=", "&", "*", "ab"]


def test_the_answers_are_those_of_the_reference() -> None:
    """24,000 pairs of a rule set and an address, over a small alphabet."""
    rng = random.Random(20261224)
    pairs = matched = refused = 0
    for _ in range(4000):
        lines = [
            f"{rng.choice(['Allow', 'Disallow'])}: {rng.choice('/*')}"
            + "".join(rng.choice(PIECES) for _ in range(rng.randint(0, 6)))
            + rng.choice(ENDS)
            for _ in range(rng.randint(1, 12))
        ]
        rules = parse("\n".join(["User-agent: *", *lines]).encode()).rules_for("brain")
        assert rules.allow or rules.disallow
        for _ in range(6):
            parts = "".join(rng.choice(PARTS) for _ in range(rng.randint(0, 9)))
            address = url(f"{SITE}/{parts}")
            compare(rules, address)
            pairs += 1
            matched += best(rules.allow + rules.disallow, target_of(address)) >= 0
            refused += not rules.allows(address)
    assert pairs >= 20_000
    assert pairs / 5 < matched < pairs  # neither side of the question is empty
    assert pairs / 10 < refused < matched


CASES = [
    # a final ``$`` that overlaps what a ``*`` has passed
    ("/a*a$", "/a", -1),
    ("/a*a$", "/aa", 5),
    ("/a*ba$", "/aba", 6),
    ("/ab*ba$", "/aba", -1),
    ("/*a*a$", "/a", -1),
    # ``*`` only before the ``$``: a prefix, with its whole length
    ("/a*$", "/abc", 4),
    ("/a**$", "/a", 5),
    ("/a$", "/a", 3),
    ("/a$", "/ab", -1),
    # a ``$`` elsewhere is a character
    ("/a$b", "/a$bc", 4),
    ("/a$b", "/a", -1),
    ("/a$*b", "/a", -1),
    ("/a$*b", "/a$xb", 5),
    ("/a*$$", "/ab$", 5),
    ("/a*$$", "/ab", -1),
    # one character longer, one shorter
    ("/a*bc", "/abc", 5),
    ("/a*bc", "/ab", -1),
    ("/ab", "/a", -1),
    ("*", "/", 1),
    ("*$", "/", 2),
    ("**/", "/", 3),
    # a ``*`` in an address is a character like any other
    ("/*b", "/*", -1),
    ("/a*b*", "/a*b", 5),
    ("*b", "**", -1),
]


@pytest.mark.parametrize(("pattern", "target", "length"), CASES)
def test_one_pattern(pattern: str, target: str, length: int) -> None:
    assert best([pattern], target) == length
    assert Patterns([pattern]).longest(target) == length


def test_the_longest_of_several() -> None:
    """The length counts, with every ``*`` and the ``$``, and not how much of the address fits."""
    assert Patterns(["/a****", "/ab"]).longest("/ab") == 6
    assert Patterns(["/a", "/a*", "/ab", "/abc"]).longest("/abd") == 3
    assert Patterns(["/abc$", "/a*c"]).longest("/abc") == 5
    # a pattern begins where the address begins, and not where another one has ended
    assert Patterns(["/a*bc$", "/x*y"]).longest("/abc//xy") == -1
    assert Patterns(["/abc$", "/a*c$", "/a**c"]).longest("/abc") == 5
    assert Patterns(["/x*b", "/*b", "/***b"]).longest("/ab") == 5
    assert Patterns([]).longest("/a") == -1


def test_equal_lengths_allow() -> None:
    for allow, disallow in (("/a*b", "/*ab"), ("/ab*", "/a*b"), ("/ab$", "/ab*"), ("/ab", "/a*")):
        assert Rules((allow,), (disallow,)).allows(url(f"{SITE}/ab")), (allow, disallow)
        assert not Rules((allow,), (disallow + "*",)).allows(url(f"{SITE}/ab"))


@pytest.mark.parametrize("name", SHAPES)
def test_the_costly_shapes_at_the_bound(name: str) -> None:
    patterns = filled(SHAPES[name])
    assert BOUND - 1100 < wildcard_characters(patterns) <= BOUND == MAX_ROBOTS_WILDCARD_CHARS
    rng = random.Random(name)
    room = MAX_URL_LENGTH - len(SITE) - 1
    targets = [LONG, "/" + "aaaabaaaa0001" * (room // 13), "/" + "a" * 700 + "b" + "a" * 520]
    targets += ["/" + "".join(rng.choice("ab0:/") for _ in range(room)) for _ in range(3)]
    pattern = patterns[len(patterns) // 2]
    targets.append("/" + pattern.replace("*", "xyz").strip("/")[: room - 1])
    rules = Rules(tuple(patterns[::2]), tuple(patterns[1::2]))
    for target in targets:
        compare(rules, url(SITE + target))


# --- the cost (criterion 2) ---


def seconds(call: Callable[[], object]) -> float:
    """The CPU seconds of this thread."""
    before = time.thread_time()
    call()
    return time.thread_time() - before


def cost(call: Callable[[], object], repeats: int = 7) -> float:
    return statistics.median(seconds(call) for _ in range(repeats))


def in_turns(
    one: Callable[[], object], other: Callable[[], object], turns: int = 7
) -> tuple[float, float]:
    """The cost of ``one``, and how often that of ``other`` goes into it: the median of the pairs.

    For a limit near the real ratio. A shared machine is slow for several calls on end, and that can
    be all those of one side when one side is measured after the other."""
    pairs = [(seconds(one), seconds(other)) for _ in range(turns)]
    return statistics.median(a for a, _ in pairs), statistics.median(a / b for a, b in pairs)


def prepared(patterns: Iterable[str]) -> Patterns:
    made = Patterns(patterns)
    made.longest("/")
    return made


def test_one_address_costs_the_same_whatever_the_rules_are() -> None:
    dearest = cost(lambda: best(LAST_OF_THE_TABLE, LONG), 3)
    for name, shape in SHAPES.items():
        whole, half = prepared(filled(shape)), prepared(filled(shape, BOUND // 2))
        at_bound, growth = in_turns(
            lambda whole=whole: whole.longest(LONG),  # type: ignore[misc]
            lambda half=half: half.longest(LONG),  # type: ignore[misc]
        )
        assert at_bound <= dearest / 5, name
        assert growth <= 3, name


def _nested(number: int) -> str:
    """2,000 lengths, each beginning with the shorter ones, and eighteen thousand others."""
    return "/" + "a" * (number % 2000) + (f"b{number}" if number >= 2000 else "")


PREFIXES: dict[str, Callable[[int], str]] = {
    "one length": lambda n: f"/private{n:05d}",
    "2,000 lengths": _nested,
    "2,000 lengths with a star": lambda n: _nested(n) + "*",
}


@pytest.mark.parametrize("name", PREFIXES)
def test_20_000_prefixes_are_looked_up(name: str) -> None:
    patterns = [PREFIXES[name](n) for n in range(20_000)]
    assert wildcard_characters(patterns) == 0
    made = prepared(patterns)
    for target in (LONG, "/" + "a" * 1999 + "0", "/private19999x"):
        assert made.longest(target) == best(patterns, target)
        looked_up = cost(lambda target=target: made.longest(target))  # type: ignore[misc]
        assert looked_up <= cost(lambda target=target: best(patterns, target), 3) / 2  # type: ignore[misc]


def test_what_counts_for_the_bound() -> None:
    assert wildcard_characters(["/a*b", "/a*b", "/a*b$", "/**b*"]) == 3 + 4 + 2
    assert (
        wildcard_characters(["/a", "/a*", "/a**", "/a*$", "/a$", "*", "*$", "/a$b", "/a$b*"]) == 0
    )
    assert wildcard_characters(["/a$*b"]) == 4
