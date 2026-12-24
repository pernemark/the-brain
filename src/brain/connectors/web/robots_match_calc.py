"""One address against all patterns of a robots.txt at once (pure; ``docs/work/M12-77.md``).

``Patterns(patterns).longest(target)`` is the length of the longest pattern that matches ``target``,
or -1. A pattern is one of ``robots_policy``: it matches when it matches a prefix of the target,
``*`` stands for any sequence, and a final ``$`` anchors it to the end of the target. Its length is
that of its text, with every ``*`` and the ``$``.

There are two kinds, each prepared once:

- **A prefix:** no ``*``, or ``*`` only at its end (or right before a final ``$``). They are sorted,
  and each one knows the next shorter one that it begins with. Of all those that a target can begin
  with, the last one in the order that is not after the target is the longest or begins with it. A
  pattern with a final ``$`` and no ``*`` is looked up whole.
- **A wildcard pattern,** every other one. All of them are walked together, once over the target.
  A state is one bit: "this pattern has matched up to here". Every character of the target moves all
  the bits by one place, and keeps those whose pattern goes on with that character, and those that
  stand at a ``*``. The characters of the patterns are kept in the seven bits of their code, one
  integer for each, so that the memory does not grow with the alphabet.

So what one address costs depends on how many characters the wildcard patterns have
(``wildcard_characters``) and how long the target is, and not on which characters they are: no
regular expression and no backtracking.
"""

from __future__ import annotations

from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Iterable


def _parts(pattern: str) -> tuple[str, bool]:
    """The pattern without its final ``$``, and whether it had one."""
    return (pattern[:-1], True) if pattern.endswith("$") else (pattern, False)


def _is_wildcard(pattern: str) -> bool:
    return "*" in _parts(pattern)[0].rstrip("*")


def wildcard_characters(patterns: Iterable[str]) -> int:
    """The characters of the wildcard patterns, each pattern once, every one but the ``*``."""
    return sum(len(p) - p.count("*") for p in set(patterns) if _is_wildcard(p))


class _Prefixes:
    """The patterns that name the beginning of a target."""

    def __init__(self, longest: dict[str, int]) -> None:
        self._texts = sorted(longest)
        # For each text: the longest pattern among it and the texts it begins with, and the next
        # shorter one of those (-1: none).
        self._lengths = array("i")
        self._shorter = array("i")
        open_: list[int] = []
        for number, text in enumerate(self._texts):
            while open_ and not text.startswith(self._texts[open_[-1]]):
                open_.pop()
            shorter = open_[-1] if open_ else -1
            before = self._lengths[shorter] if open_ else -1
            self._lengths.append(max(longest[text], before))
            self._shorter.append(shorter)
            open_.append(number)

    def longest(self, target: str) -> int:
        number = bisect_right(self._texts, target) - 1
        while number >= 0 and not target.startswith(self._texts[number]):
            number = self._shorter[number]
        return self._lengths[number] if number >= 0 else -1


def _bits(places: Iterable[int], size: int) -> int:
    """One integer with the bit of every place set."""
    found = bytearray(size // 8 + 1)
    for place in places:
        found[place >> 3] |= 1 << (place & 7)
    return int.from_bytes(found, "little")


class _Wildcards:
    """The patterns with a ``*`` before their end, walked together.

    Each pattern has a place for its beginning and one for each of its characters, and a place is
    one bit of every integer here. The longest pattern comes first, so the lowest bit of those that
    matched is the answer. Which character stands at a place is kept as the bits of its number, one
    integer for each bit: seven integers, and not one for each of some eighty characters."""

    def __init__(self, patterns: set[str]) -> None:
        begins: list[int] = []
        stars: list[int] = []
        ends: list[int] = []
        anchored_ends: list[int] = []
        texts: list[str] = []
        self._end_places = array("i")
        self._lengths = array("i")
        size = 0
        for pattern in sorted(patterns, key=len, reverse=True):
            body, anchored = _parts(pattern)
            first, *others = body.split("*")
            begins.append(size)
            place = size + len(first)
            for piece in others:
                stars.append(place)
                place += len(piece)
            (anchored_ends if anchored else ends).append(place)
            self._end_places.append(place)
            self._lengths.append(len(pattern))
            texts += "*", first, *others  # the "*" is the beginning: no piece has one
            size = place + 1
        self._begins = _bits(begins, size)
        self._stars = _bits(stars, size)
        self._ends = _bits(ends, size)
        self._anchored_ends = _bits(anchored_ends, size)
        text = "".join(texts)
        characters = sorted(set(text) - {"*"})
        self._numbers = {char: number for number, char in enumerate(characters, 1)}
        numbers = {"*": 0} | self._numbers
        self._planes = [
            int(text[::-1].translate({ord(c): "01"[n >> bit & 1] for c, n in numbers.items()}), 2)
            for bit in range(len(characters).bit_length())
        ]

    def _places_of(self, char: str) -> int:
        """The places at which ``char`` stands."""
        number = self._numbers.get(char)
        if number is None:
            return 0
        found = -1
        for bit, plane in enumerate(self._planes):
            found &= plane if number >> bit & 1 else ~plane
        return found

    def longest(self, target: str) -> int:
        reached = self._begins
        matched = 0
        stars, ends = self._stars, self._ends
        places = {char: self._places_of(char) for char in set(target)}
        for char in target:
            reached = ((reached << 1) & places[char]) | (reached & stars)
            if not reached:
                break
            matched |= reached & ends
        matched |= reached & self._anchored_ends  # what is reached after the last character
        if not matched:
            return -1
        lowest = (matched & -matched).bit_length() - 1
        return self._lengths[bisect_left(self._end_places, lowest)]


class Patterns:
    """Patterns prepared for many targets (see the module docstring)."""

    def __init__(self, patterns: Iterable[str]) -> None:
        self._whole: dict[str, int] = {}
        prefixes: dict[str, int] = {}
        wildcards: set[str] = set()
        for pattern in patterns:
            body, anchored = _parts(pattern)
            text = body.rstrip("*")
            if "*" in text:
                wildcards.add(pattern)
            elif anchored and text == body:
                self._whole[text] = len(pattern)
            else:
                prefixes[text] = max(len(pattern), prefixes.get(text, -1))
        self._prefixes = _Prefixes(prefixes)
        self._wildcards = _Wildcards(wildcards) if wildcards else None

    def longest(self, target: str) -> int:
        """The length of the longest pattern that matches ``target``, or -1."""
        return max(
            self._whole.get(target, -1),
            self._prefixes.longest(target),
            -1 if self._wildcards is None else self._wildcards.longest(target),
        )
