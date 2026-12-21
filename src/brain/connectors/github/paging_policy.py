"""Pagination rules of the GitHub REST client (``docs/work/M05-2.md`` decision 6). Pure: no I/O.

A listing is complete only when every page was read. The client follows only a ``Link`` target
whose relation is ``next``. :func:`next_link` reads every ``Link`` header value of a page:

- each value is a comma-separated list of ``<target>; param; ...`` entries;
- an entry or parameter that does not parse makes the page's links unreadable;
- so does an entry with more than one ``rel`` parameter (in any letter case): which one counts
  is not settled, and a later ``rel="prev"`` must not hide an earlier ``rel="next"``;
- so do two different ``next`` targets.

A page whose links are unreadable, or that has no ``next`` while the layer dropped a response
header (``dropped_headers > 0``, which could have been a ``Link``), is not read as the last page:
:func:`page_end` says ``incomplete``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

MAX_PAGES = 1001
PER_PAGE = 100

_NAME = r"[A-Za-z0-9*_.-]+"
_VALUE = r'(?:"[^"]*"|[^\s",;<>]+)'
_ENTRY = re.compile(rf"<([^<>]*)>((?:[ \t]*;[ \t]*{_NAME}[ \t]*=[ \t]*{_VALUE})*)")
_PARAM = re.compile(rf"[ \t]*;[ \t]*({_NAME})[ \t]*=[ \t]*({_VALUE})")
_SEPARATOR = re.compile(r"[ \t]*,[ \t]*")
# Parameter names and relation types are case-insensitive (RFC 8288); nothing is folded here.
_REL = re.compile(r"[Rr][Ee][Ll]")
_NEXT = re.compile(r"[Nn][Ee][Xx][Tt]")

End = Literal["next", "last", "incomplete"]


@dataclass(frozen=True)
class Links:
    """The ``next`` target of a page (None when there is none) and whether every ``Link`` value
    parsed."""

    next: str | None
    readable: bool


def _entries(value: str) -> list[tuple[str, str]] | None:
    """``(target, relations)`` of each entry of one ``Link`` value, or None when unreadable."""
    found: list[tuple[str, str]] = []
    position = 0
    text = value.strip(" \t")
    while position < len(text):
        entry = _ENTRY.match(text, position)
        if entry is None:
            return None
        rels = [raw for name, raw in _PARAM.findall(entry.group(2)) if _REL.fullmatch(name)]
        if len(rels) > 1:
            return None
        relations = "".join(rels)
        relations = relations[1:-1] if relations.startswith('"') else relations
        found.append((entry.group(1), relations))
        position = entry.end()
        if position == len(text):
            break
        separator = _SEPARATOR.match(text, position)
        if separator is None:
            return None
        position = separator.end()
        if position == len(text):
            return None
    return found


def next_link(values: tuple[str, ...]) -> Links:
    """The ``next`` target of all ``Link`` header values of one page (module docstring)."""
    targets: set[str] = set()
    for value in values:
        entries = _entries(value)
        if entries is None:
            return Links(None, False)
        for target, relations in entries:
            if any(_NEXT.fullmatch(relation) for relation in relations.split(" ")):
                targets.add(target)
    if len(targets) > 1:
        return Links(None, False)
    return Links(targets.pop() if targets else None, True)


def page_end(links: Links, dropped_headers: int) -> End:
    """``next`` to follow ``links.next``; ``last`` when this page ends a complete listing;
    ``incomplete`` when the links are unreadable, or a header was dropped and no next is seen."""
    if not links.readable:
        return "incomplete"
    if links.next is not None:
        return "next"
    return "last" if dropped_headers == 0 else "incomplete"
