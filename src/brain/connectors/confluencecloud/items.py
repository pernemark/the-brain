"""Confluence Cloud answers as items (M06-15 decisions 5 and 6). Pure: no I/O.

An entry (a page or blog post of version 2, a search result of version 1, an attachment) is one
of:

- **left out** (None): another space, a status that is not ``current``, or, for an attachment, a
  holder that is not a ``current`` page or blog post that was found;
- :class:`Skip`: its id or version does not match (``discover`` records it ``skipped`` with the
  reason code; ``changes`` leaves it out). A malformed id is never sent: the entry carries a
  digest of it;
- :class:`Built`: the item as the connector sends it.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.confluencecloud.items_policy import (
    HOLDER_TYPES,
    TYPES,
    change_key,
    clean_title,
    collection_id,
    external_id,
    invalid_ref,
    item_path,
    number,
    revision,
    version_number,
)

INVALID_ID = "invalid_id"
INVALID_VERSION = "invalid_version"


@dataclass(frozen=True, repr=False)
class Built:
    """One item as the connector sends it; ``holder`` is the source id of what holds an
    attachment."""

    kind: str
    external_id: str
    space_key: str
    path: str
    title: str
    version: int
    holder: str | None = None

    @property
    def collection_id(self) -> str:
        return collection_id(self.space_key)

    @property
    def revision(self) -> str:
        return revision(self.version)

    @property
    def change_key(self) -> str:
        return change_key(self.external_id, self.version)

    def __repr__(self) -> str:
        return f"<Built {self.kind}>"


@dataclass(frozen=True, repr=False)
class Skip:
    """An entry that is never sent: its id, path and reason code."""

    external_id: str
    path: str
    reason: str
    collection_id: str

    def __repr__(self) -> str:
        return f"<Skip {self.reason}>"


def as_dict(value: object) -> dict[str, object]:
    return value if type(value) is dict else {}


def _built(
    kind: str,
    body: dict[str, object],
    space: str,
    holder: tuple[str, str] | None,
) -> Built | Skip:
    """``holder``: the source id and title of an attachment's page or blog post."""
    ident = external_id(kind, body.get("id"))
    if ident is None:
        ext, path = invalid_ref(space, kind, repr(body.get("id")))
        return Skip(ext, path, INVALID_ID, collection_id(space))
    version = version_number(body.get("version"))
    if version is None:
        path = item_path(space, (ident,), ident)
        return Skip(ident, path, INVALID_VERSION, collection_id(space))
    title = clean_title(body.get("title"))
    names = (title,) if holder is None else (holder[1], title)
    path = item_path(space, names, ident)
    return Built(kind, ident, space, path, title, version, None if holder is None else holder[0])


def content_item(
    kind: str, body: dict[str, object], space: str, space_id: str
) -> Built | Skip | None:
    """A page or blog post of version 2 that was asked for in the space ``space_id``."""
    if body.get("status") != "current" or body.get("spaceId") != space_id:
        return None
    return _built(kind, body, space, None)


def attachment_holder(body: dict[str, object]) -> tuple[str, str] | None:
    """(kind, id) of what holds an attachment of version 2: exactly one of ``pageId`` and
    ``blogPostId``."""
    page, blog = number(body.get("pageId")), number(body.get("blogPostId"))
    if (page is None) == (blog is None):
        return None
    return ("page", page) if page is not None else ("blogpost", str(blog))


def attachment_item(
    body: dict[str, object], space: str, holder: str | None, holders: dict[str, str]
) -> Built | Skip | None:
    """An attachment held by ``holder`` (a source id); ``holders`` gives the title of every page
    and blog post that was found."""
    if body.get("status") != "current" or holder is None or holder not in holders:
        return None
    return _built("attachment", body, space, (holder, holders[holder]))


def search_item(body: dict[str, object], spaces: tuple[str, ...]) -> Built | Skip | None:
    """A content search result of ``changes`` with its space and container expanded."""
    kind, space = body.get("type"), as_dict(body.get("space")).get("key")
    if type(kind) is not str or kind not in TYPES or type(space) is not str:
        return None
    if space not in spaces or body.get("status") != "current":
        return None
    if kind != "attachment":
        return _built(kind, body, space, None)
    container = as_dict(body.get("container"))
    holder = number(container.get("id"))
    if container.get("type") not in HOLDER_TYPES or container.get("status") != "current":
        return None
    if holder is None:
        return None
    return _built(kind, body, space, (holder, clean_title(container.get("title"))))
