"""Parsers of the restriction shapes of the Confluence Cloud REST API version 2 (M06-14). Pure.

From the vendor's public reference: "Get page restriction state" (``state``: ``OPEN``,
``EDIT_RESTRICTED`` or ``VIEW_RESTRICTED``, of the item itself only) and "Get page permissions"
(``operation`` ``read`` or ``update``, ``principal.principalType`` ``user`` or ``group`` with
``principalId``), and the same of blog posts, folders, whiteboards and databases. Neither holds
anything that is inherited.
"""

from __future__ import annotations

from brain.connectors.confluencecloud.access_model import (
    GROUP,
    RESTRICTION_STATES,
    USER,
    Holder,
    unknown,
)
from brain.connectors.confluencecloud.shape_policy import Page, cursor_page, obj, optional_string


def parse_restriction_state(payload: object) -> str:
    state = obj(payload).get("state")
    if type(state) is not str or state not in RESTRICTION_STATES:
        raise unknown("a Confluence restriction state is missing or unknown")
    return state


def parse_content_permissions(payload: object) -> Page[Holder]:
    """Whom the ``read`` entries name. ``update`` entries are left out; an operation that is
    neither raises; a principal of another type is kept as one that names nobody."""
    entries, more = cursor_page(payload)
    found = []
    for entry in entries:
        operation = entry.get("operation")
        if operation == "update":
            continue
        if operation != "read":
            raise unknown("a Confluence content permission has an unknown operation")
        principal = obj(entry.get("principal"))
        kind = principal.get("principalType")
        known = kind if type(kind) is str and kind in (USER, GROUP) else "other"
        found.append(Holder(known, optional_string(principal.get("principalId"))))
    return Page(tuple(found), more)
