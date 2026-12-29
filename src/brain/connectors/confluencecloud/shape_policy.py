"""The shared shape checks of the Confluence Cloud parsers (M06-14). Pure: no I/O.

Every parser takes the decoded JSON of one answer. A value that is not the ``dict`` or ``list`` the
documented shape has at that place raises :class:`PermissionUnknown` with fixed text: a missing
list is never read as an empty one.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.confluencecloud.access_model import unknown

_SHAPE = "a Confluence Cloud answer is not in the documented shape"


@dataclass(frozen=True, repr=False)
class Page[T]:
    """The entries of one answer of a list, and whether the list goes on."""

    entries: tuple[T, ...]
    more: bool

    def __repr__(self) -> str:
        return f"<Page {len(self.entries)} entries more={self.more}>"


def obj(value: object) -> dict[object, object]:
    if type(value) is not dict:
        raise unknown(_SHAPE)
    return value


def string(value: object) -> str:
    if type(value) is not str or not value:
        raise unknown(_SHAPE)
    return value


def optional_string(value: object) -> str | None:
    """``value`` when it is exactly a non-empty string, else None (the source says nothing)."""
    return value if type(value) is str and value else None


def strings(value: object) -> tuple[str, ...]:
    if type(value) is not list:
        raise unknown(_SHAPE)
    return tuple(string(item) for item in value)


def results(payload: object) -> tuple[list[dict[object, object]], dict[object, object]]:
    """The ``results`` objects of a list answer and its ``_links`` (empty when it has none)."""
    answer = obj(payload)
    found = answer.get("results")
    if type(found) is not list:
        raise unknown(_SHAPE)
    return [obj(entry) for entry in found], obj(answer.get("_links", {}))


def cursor_page(payload: object) -> tuple[list[dict[object, object]], bool]:
    """One answer of a cursor-paged list of the version 2 API: ``_links.next`` while more exist."""
    entries, links = results(payload)
    return entries, "next" in links
