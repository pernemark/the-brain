"""Path normal form (pure): percent normalisation, then RFC 3986 section 5.2.4 dot segments.

Dot segments are removed after the escapes are normalised, so ``%2e%2E`` counts as ``..``. A ``..``
above the root is dropped. Case is kept; a trailing ``/`` is kept and is significant (``/docs`` and
``/docs/`` are two URLs); empty segments are kept; ``/index.html`` is not folded into ``/``. The
path of a URL with an authority is ``/`` when empty.

``read_path`` gives the *reading* of a path, for the comparison with an exclude rule alone
(``docs/work/M12-55.md``). Servers answer many spellings of one path with one page: the reading is
what they have in common. It is never stored, shown or asked for; the normal form is the address.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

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


def normalise_path(raw: str) -> str:
    """The normal form of the path of a URL with an authority (``raw`` may be empty)."""
    if raw == "":
        return "/"
    escaped = percent_policy.normalise_component(raw, percent_policy.PATH_ALLOWED)
    if not escaped.startswith("/"):
        escaped = "/" + escaped
    return remove_dot_segments(escaped)


@dataclass(frozen=True)
class PathReading:
    """A path as an exclude rule compares it.

    ``segments`` holds a name and what follows its first ``;`` (``None`` without one) per segment;
    the last is ``("", None)`` when the path ends at a slash. ``unclear``: servers disagree on where
    the path leads, so no reading of it is right. ``literal``, for a rule's prefix: it spells out
    what the reading removes (``//``, ``/;x/``) and means just that, so it is compared as plain
    text only. A prefix with a ``..`` or an escape left needs no mark: no clear path holds either.
    """

    segments: tuple[tuple[str, str | None], ...]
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
        if rest is None:
            return last_name.startswith(name)
        return last_name == name and last_rest is not None and last_rest.startswith(rest)


def _decode(parts: list[bytes]) -> list[bytes]:
    """One decoding of every escape. A part never gains a ``/`` that splits it here."""
    return [_ESCAPE.sub(lambda found: bytes((int(found[1], 16),)), part) for part in parts]


def _escaped(parts: list[bytes]) -> bool:
    return any(_ESCAPE.search(part) for part in parts)


def _fold(text: str) -> str:
    """Letters without case, composed. Composed again: folding can take a letter apart."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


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
    kept = [
        (_fold(name), None if rest is None else _fold(rest))
        for name, rest in pieces
        if name not in ("", ".")
    ]
    if pieces[-1][0] in ("", "."):
        kept.append(("", None))
    return PathReading(
        tuple(kept),
        unclear=_escaped(raw) or climbs or hidden_slash,
        literal=any(name == "" for name, _ in pieces[:-1])
        or any(name in ("", ".") and rest is not None for name, rest in pieces),
    )
