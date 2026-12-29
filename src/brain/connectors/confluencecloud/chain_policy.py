"""What stands above a page: the parser of "Get all ancestors" and the joining of answers. Pure.

The vendor's REST API version 2 gives the ancestors of a page, folder, whiteboard or database top
first, ``id`` and ``type`` each, cut at a limit; the rest is read by asking again for the first
entry. The documentation gives no sign that an answer was not cut, and not every variant has a
``next`` link, so the list reaches the top only when the question for its first entry is answered
with nothing and no ``next`` link (M06-14 decision 6).
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.confluencecloud.access_check import MAX_ANCESTORS
from brain.connectors.confluencecloud.access_model import ANCESTOR_TYPES, unknown
from brain.connectors.confluencecloud.shape_policy import Page, cursor_page, string


@dataclass(frozen=True, repr=False)
class Above:
    id: str
    type: str

    def __repr__(self) -> str:
        return "<Above>"


@dataclass(frozen=True, repr=False)
class Chain:
    """What is known to stand above, top first, and whether that is all of it."""

    nodes: tuple[Above, ...] = ()
    reaches_top: bool = False

    def __repr__(self) -> str:
        return f"<Chain {len(self.nodes)} reaches_top={self.reaches_top}>"


def parse_ancestors(payload: object) -> Page[Above]:
    """One answer. An ``embed`` or a type that is not known cannot be read and raises."""
    entries, more = cursor_page(payload)
    found = []
    for entry in entries:
        kind = string(entry.get("type"))
        if kind not in ANCESTOR_TYPES:
            raise unknown("something above a Confluence item has a type that cannot be read")
        found.append(Above(string(entry.get("id")), kind))
    return Page(tuple(found), more)


def join_ancestors(chain: Chain, answer: Page[Above]) -> Chain:
    """``chain`` with the answer for its first node (for the item itself when it is empty) put
    above it. A node seen twice and more than 1000 nodes raise; so does an answer that holds
    nothing and says that more exists."""
    if chain.reaches_top:
        raise unknown("the list above a Confluence item is already complete")
    if not answer.entries:
        if answer.more:
            raise unknown("the list above a Confluence item does not go on")
        return Chain(chain.nodes, True)
    nodes = (*answer.entries, *chain.nodes)
    if len(nodes) > MAX_ANCESTORS:
        raise unknown("more than 1000 nodes stand above the item")
    if len({node.id for node in nodes}) != len(nodes):
        raise unknown("the list above a Confluence item runs in a loop")
    return Chain(nodes, False)
