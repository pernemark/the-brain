"""Confluence content results as items (M06-2 decisions 4, 7, 9 and 10). Pure: no I/O.

A content result (a search result or a content read) is one of:

- **left out** (None): its space is not one asked for, its type is not one asked for, its status
  is not ``current``, or, for an attachment, its expanded container is absent, is not a ``current``
  page or blog post, or is in another space;
- :class:`Skip`: its id, its container's id or its version does not match decision 4, or its
  download link is not accepted (``discover`` records it ``skipped`` with the reason code;
  ``changes`` leaves it out). A malformed id is never sent: the skipped entry carries a digest of
  it (:func:`invalid_ref`); any other skip keeps the item's own checked id;
- :class:`Built`: the item as the connector sends it.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.confluence.items_policy import (
    CONTAINER_TYPES,
    TYPES,
    change_key,
    clean_title,
    collection_id,
    content_id,
    download_path,
    invalid_ref,
    item_id,
    item_path,
    media_type,
    revision,
    version_number,
)

INVALID_ID = "invalid_id"
INVALID_VERSION = "invalid_version"
INVALID_CONTAINER = "invalid_container"
INVALID_DOWNLOAD = "invalid_download"
SKIP_REASONS = frozenset({INVALID_ID, INVALID_VERSION, INVALID_CONTAINER, INVALID_DOWNLOAD})


@dataclass(frozen=True, repr=False)
class Built:
    """One item as the connector sends it."""

    kind: str
    external_id: str
    space_key: str
    path: str
    title: str
    version: int
    container_id: str | None
    download: str | None
    media_type: str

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
    """A result that is never sent: its digest id, path and reason code."""

    external_id: str
    path: str
    reason: str
    collection_id: str

    def __repr__(self) -> str:
        return f"<Skip {self.reason}>"


def as_dict(value: object) -> dict[str, object]:
    return value if type(value) is dict else {}


def space_key(body: dict[str, object]) -> str | None:
    """The ``space.key`` of a content object, when it is text."""
    key = as_dict(body.get("space")).get("key")
    return key if type(key) is str and key else None


def _container(body: dict[str, object], space: str) -> dict[str, object] | None:
    container = body.get("container")
    if type(container) is not dict:
        return None
    if container.get("type") not in CONTAINER_TYPES or container.get("status") != "current":
        return None
    return container if space_key(container) == space else None


def _skip(space: str, kind: str, raw: object, reason: str) -> Skip:
    ext, path = invalid_ref(space, kind, repr(raw))
    return Skip(ext, path, reason, collection_id(space))


def _skip_valid(space: str, ident: str, reason: str) -> Skip:
    """A result with a valid id that cannot be sent: listed ``skipped`` under its own id."""
    return Skip(ident, item_path(space, (ident,), ident), reason, collection_id(space))


def build(
    body: object, spaces: tuple[str, ...], kinds: tuple[str, ...], context: str
) -> Built | Skip | None:
    """The item of the content object ``body`` (see the module docstring)."""
    if type(body) is not dict:
        return None
    kind = body.get("type")
    space = space_key(body)
    if kind not in kinds or kind not in TYPES or space not in spaces or space is None:
        return None
    assert type(kind) is str
    if body.get("status") != "current":
        return None
    container = _container(body, space) if kind == "attachment" else None
    if kind == "attachment" and container is None:
        return None
    ident = item_id(kind, body.get("id"))
    if ident is None:
        return _skip(space, kind, body.get("id"), INVALID_ID)
    number = version_number(body.get("version"))
    if number is None:
        return _skip_valid(space, ident, INVALID_VERSION)
    title = clean_title(body.get("title"))
    if container is None:
        path = item_path(space, (title,), ident)
        return Built(kind, ident, space, path, title, number, None, None, "")
    holder = content_id(container.get("id"))
    if holder is None:
        return _skip_valid(space, ident, INVALID_CONTAINER)
    links = as_dict(body.get("_links"))
    download = download_path(links.get("download"), context, holder)
    if download is None:
        return _skip_valid(space, ident, INVALID_DOWNLOAD)
    path = item_path(space, (clean_title(container.get("title")), title), ident)
    metadata, extensions = as_dict(body.get("metadata")), as_dict(body.get("extensions"))
    given = metadata.get("mediaType", extensions.get("mediaType"))
    return Built(kind, ident, space, path, title, number, holder, download, media_type(given))
