"""Path normal form (pure): percent normalisation, then RFC 3986 section 5.2.4 dot segments.

Dot segments are removed after the escapes are normalised, so ``%2e%2E`` counts as ``..``. A ``..``
above the root is dropped. Case is kept; a trailing ``/`` is kept and is significant (``/docs`` and
``/docs/`` are two URLs); empty segments are kept; ``/index.html`` is not folded into ``/``. The
path of a URL with an authority is ``/`` when empty.

``read_path`` gives the *reading* of a path, for the comparison with an exclude rule alone
(``docs/work/M12-55.md``). Servers answer many spellings of one path with one page: the reading is
what they have in common. It is never stored, shown or asked for; the normal form is the address.

``has_dot_segment`` says whether an address, as it was sent, can lead a server elsewhere than its
normal form says (``docs/work/M12-59.md`` decision 2).
"""

from __future__ import annotations

import functools
import itertools
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from brain.connectors.web import percent_policy

MAX_DECODINGS = 3
_ESCAPE = re.compile(rb"%([0-9A-Fa-f]{2})")


def remove_dot_segments(path: str) -> str:
    """RFC 3986 section 5.2.4 for an absolute path (one pass, linear in the input)."""
    output: list[str] = []
    segments = path.split("/")
    # path starts with "/", so segments[0] is "" and stands for the root.
    last = len(segments) - 1
    for index, segment in enumerate(segments[1:], start=1):
        if segment == ".":
            if index == last:
                output.append("")
        elif segment == "..":
            if output:
                output.pop()
            if index == last:
                output.append("")
        else:
            output.append(segment)
    return "/" + "/".join(output)


def _escapes_normalised(raw: str) -> str:
    return percent_policy.normalise_component(raw, percent_policy.PATH_ALLOWED)


def has_dot_segment(raw: str) -> bool:
    """Whether a path that is not normalised has a ``.`` or ``..`` segment, plain or escaped. A
    server that merges slashes, or not, before it removes it can come to another page."""
    return any(segment in (".", "..") for segment in _escapes_normalised(raw).split("/"))


def normalise_path(raw: str) -> str:
    """The normal form of the path of a URL with an authority (``raw`` may be empty)."""
    if raw == "":
        return "/"
    escaped = _escapes_normalised(raw)
    if not escaped.startswith("/"):
        escaped = "/" + escaped
    return remove_dot_segments(escaped)


_Segments = tuple[tuple[str, str | None], ...]


@dataclass(frozen=True)
class PathReading:
    """A path as an exclude rule compares it.

    ``segments`` holds a name and what follows its first ``;`` (``None`` without one) per segment;
    the last is ``("", None)`` when the path ends at a slash. ``written`` holds the same before its
    letters are folded. ``unclear``: servers disagree on where the path leads, so no reading of it
    is right. ``literal``, for a rule's prefix: it spells out what the reading removes (``//``,
    ``/;x/``) or ends at ``..``, and means just that, so it is compared as plain text only. A ``..``
    before the end or an escape left needs no mark: no clear path holds either.
    """

    segments: _Segments
    written: _Segments = field(repr=False)
    unclear: bool
    literal: bool

    def covers(self, other: PathReading) -> bool:
        """Whether ``other`` begins with this prefix: whole segments, then the start of one."""
        if self.literal or len(other.segments) < len(self.segments):
            return False
        *whole, (name, rest) = self.segments
        for (rule_name, rule_rest), (other_name, other_rest) in zip(
            whole, other.segments, strict=False
        ):
            if rule_name != other_name or (rule_rest is not None and rule_rest != other_rest):
                return False
        last_name, last_rest = other.segments[len(whole)]
        written_name, written_rest = other.written[len(whole)]
        if rest is None:
            return last_name.startswith(name) or self._start.begins(other.opened[written_name])
        if last_name != name or last_rest is None or written_rest is None:
            return False
        return last_rest.startswith(rest) or self._start.begins(other.opened[written_rest])

    @functools.cached_property
    def opened(self) -> _Names:
        """The names of ``written`` as a rule without a slash at its end compares them."""
        return _Names()

    @functools.cached_property
    def _start(self) -> _Start:
        """The end of a prefix, which can be the start of a name; read once per rule."""
        name, rest = self.written[-1]
        return _Start(name if rest is None else rest)


def _counted(accents: Iterable[str]) -> frozenset[tuple[str, int]]:
    """Each accent with every number up to how often it stands there: one that stands there twice is
    in twice, so a set within another has no accent more often."""
    found = Counter(accents).items()
    return frozenset((accent, n) for accent, count in found for n in range(count))


class _Opened(dict[int, frozenset[tuple[str, int]]]):
    """A name decomposed: a letter stands before its accents, and those are sorted. By a place in it
    the accents from there to the next letter, counted once however many rules ask."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = _decomposed(text)

    def __missing__(self, place: int) -> frozenset[tuple[str, int]]:
        carried = itertools.takewhile(unicodedata.combining, self.text[place:])
        found = self[place] = _counted(carried)
        return found


class _Names(dict[str, _Opened]):
    """The names of an address, decomposed once however many rules ask."""

    def __missing__(self, text: str) -> _Opened:
        opened = self[text] = _Opened(text)
        return opened


class _Start:
    """The start of a name, whose last letter may carry further accents (M12-59 decision 1).

    An accent below the letter is sorted before one above it, so a further one can stand among those
    of the rule. Therefore the text up to the last letter is compared as such, and the accents of
    that letter in any order."""

    def __init__(self, text: str) -> None:
        opened = _decomposed(text)
        end = len(opened)
        while end and unicodedata.combining(opened[end - 1]):
            end -= 1
        self._end = end
        self._letters = opened[:end]
        self._accents = _counted(opened[end:])

    def begins(self, name: _Opened) -> bool:
        return name.text.startswith(self._letters) and self._accents <= name[self._end]


def _decode(parts: list[bytes]) -> list[bytes]:
    """One decoding of every escape. A part never gains a ``/`` that splits it here."""
    return [_ESCAPE.sub(lambda found: bytes((int(found[1], 16),)), part) for part in parts]


def _escaped(parts: list[bytes]) -> bool:
    return any(_ESCAPE.search(part) for part in parts)


def _fold(text: str) -> str:
    """Letters without case, composed. Composed again: folding can take a letter apart."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def _decomposed(text: str) -> str:
    """Letters without case, each accent a character of its own, those of one letter sorted."""
    folded = unicodedata.normalize("NFD", text).casefold()
    return unicodedata.normalize("NFD", folded)


def read_path(path: str) -> PathReading:
    """The reading of a path in normal form (linear; at most ``MAX_DECODINGS`` decodings)."""
    raw = path.encode("utf-8", "surrogatepass").split(b"/")[1:]
    for _ in range(MAX_DECODINGS):
        if not _escaped(raw):
            break
        raw = _decode(raw)
    # A byte that is not UTF-8 becomes a lone surrogate, equal only to the same byte.
    parts = [part.decode("utf-8", "surrogateescape").replace("\\", "/") for part in raw]
    split = [segment.partition(";") for segment in "/".join(parts).split("/")]
    pieces = [(name, rest if mark else None) for name, mark, rest in split]
    climbs = any(name == ".." for name, _ in pieces)
    hidden_slash = any("/" in part.partition(";")[2] for part in parts)
    kept = [piece for piece in pieces if piece[0] not in ("", ".")]
    if pieces[-1][0] in ("", "."):
        kept.append(("", None))
    return PathReading(
        tuple((_fold(name), None if rest is None else _fold(rest)) for name, rest in kept),
        tuple(kept),
        unclear=_escaped(raw) or climbs or hidden_slash,
        literal=pieces[-1][0] == ".."
        or any(name == "" for name, _ in pieces[:-1])
        or any(name in ("", ".") and rest is not None for name, rest in pieces),
    )
