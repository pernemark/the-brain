"""The matcher of robots.txt patterns as it was before M12-77, kept as the reference of its tests.

It tries every pattern by itself, cut at its ``*``. ``best`` is what one side of the rules (all
``allow``, or all ``disallow``) answered with: the length of the longest pattern that matches.
``filled`` and ``SHAPES`` make rule sets of the shapes that ``docs/work/M12-77.md`` measured.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

BOUND = 32 * 1024  # decision 4: the characters of the wildcard patterns, every one but the ``*``


def matches(pattern: str, target: str) -> bool:
    anchored = pattern.endswith("$")
    pieces = (pattern[:-1] if anchored else pattern).split("*")
    first, last = pieces[0], pieces[-1]
    if not target.startswith(first):
        return False
    if len(pieces) == 1:
        return target == first if anchored else True
    position = len(first)
    for piece in pieces[1:-1]:
        found = target.find(piece, position)
        if found < 0:
            return False
        position = found + len(piece)
    if anchored:
        return target.endswith(last) and len(target) - len(last) >= position
    return last == "" or target.find(last, position) >= 0


def best(patterns: Iterable[str], target: str) -> int:
    return max((len(p) for p in patterns if matches(p, target)), default=-1)


def filled(pattern: Callable[[int], str], characters: int = BOUND) -> list[str]:
    """``pattern(0)``, ``pattern(1)`` and so on, as many as have ``characters`` without ``*``."""
    found: list[str] = []
    room = characters
    while (room := room - len((one := pattern(len(found))).replace("*", ""))) >= 0:
        found.append(one)
    return found


_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~!&'()+,;=:@/?%"


def _two(number: int) -> str:
    """Two characters, so that there are as many patterns as the bound lets through."""
    size = len(_ALPHABET)
    one, other = _ALPHABET[number % size], _ALPHABET[number // size % size]
    return ("*{}{}", "*{}*{}", "*{}{}*")[number // size**2].format(one, other)


def _varied(number: int) -> str:
    size = len(_ALPHABET)
    return "/*" + "a*".join(_ALPHABET[number // size**n % size] for n in range(3))


# The shapes of the table that hold a ``*``, each rule another one.
TABLE: dict[str, Callable[[int], str]] = {
    "/*b": lambda n: f"/*b{n:04d}",
    "/*aaaaaab": lambda n: f"/*aaaaaab{n:04d}",
    "/*, 500 a, b, 500 a": lambda n: f"/*{'a' * 500}b{'a' * 500}{n:02d}",
    "/*aaaabaaaa": lambda n: f"/*aaaabaaaa{n:04d}",
}
# The dearest of some twenty more that were tried on the matcher of M12-77.
DEAREST: dict[str, Callable[[int], str]] = {
    "two characters": _two,
    "every character": _varied,
    "a star before every character": lambda n: "/" + "*a" * 20 + f"{n:04d}",
}
SHAPES = TABLE | DEAREST
LONG = "/" + "a" * 2029  # with ``https://site.test`` 2,047 characters
LAST_OF_THE_TABLE = ["/*aaaabaaaa"] * 20_000  # 440 kB with ``Disallow: `` before each
