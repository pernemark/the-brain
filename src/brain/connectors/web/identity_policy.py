"""What the contract sees of a web page: ids, links, paths, collections, revisions, keys (pure).

Every function takes a ``WebUrl`` built by ``url_policy.normalise``, so its input is already bounded
ASCII; every value it makes passes ``connector_api.text_ok`` with the bound of its field, or
``InvalidValue`` is raised (by the properties of ``WebUrl`` none can).

- ``external_id`` is the URL's normal text: at most 2048 bytes, identical in every contract method
  because each takes it from here, and injective. Changing ``drop_query_params`` or ``sort_query``
  changes the ids of the pages concerned; the old ids then disappear when reconciliation next
  observes them (D13).
- ``item_path`` is readable and deterministic but need not be unique (``external_id`` is the
  identity): the host (and ``_`` and the port when it is not the default), then the path segments
  in normal form. A trailing ``/`` is dropped (the root is the host alone and ``/docs/`` maps as
  ``/docs`` does), an empty segment is ``_``, a segment of dots only has every dot written ``%2E``,
  and a query is appended to the last segment with every ``/`` written ``%2F``. A path over 4096
  characters is the host, ``/~`` and the SHA-256 hex digest of the ``external_id``.
- ``collection_of`` is one collection per origin (``scheme://host[:port]``), the same value for
  the id and the name.
- ``revision_of`` is a content hash, and ``change_key`` adds the kind and the crawl pass number so
  that a page that goes from A to B and back to A gives three different events.
"""

from __future__ import annotations

import hashlib

from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

MAX_ITEM_PATH_LENGTH = 4096
CHANGE_KINDS = ("added", "changed", "renamed", "deleted")


def _checked(value: str, max_bytes: int) -> str:
    if not connector_api.text_ok(value, max_bytes):
        raise connector_api.InvalidValue("a produced value is not text the core accepts")
    return value


def _url(url: WebUrl) -> WebUrl:
    if type(url) is not WebUrl:
        raise connector_api.InvalidValue("url must be a WebUrl")
    return url


def external_id(url: WebUrl) -> str:
    return _checked(_url(url).text, connector_api.MAX_KEY_BYTES)


def canonical_link(url: WebUrl) -> str:
    return _checked(_url(url).text, connector_api.MAX_URL_BYTES)


def _origin(url: WebUrl) -> str:
    port = "" if url.port is None else f":{url.port}"
    return f"{url.scheme}://{url.host}{port}"


def collection_of(url: WebUrl) -> tuple[str, str]:
    """The collection's external id and name: both the origin in normal form."""
    origin = _origin(_url(url))
    return (
        _checked(origin, connector_api.MAX_KEY_BYTES),
        _checked(origin, connector_api.MAX_TITLE_BYTES),
    )


def _segment(raw: str) -> str:
    if raw == "":
        return "_"
    if set(raw) == {"."}:
        return raw.replace(".", "%2E")
    return raw


def item_path(url: WebUrl) -> str:
    head = _url(url).host + ("" if url.port is None else f"_{url.port}")
    segments = url.path.split("/")[1:]
    if segments and segments[-1] == "":
        segments.pop()
    parts = [_segment(raw) for raw in segments]
    if url.query is not None:
        tail = "?" + url.query.replace("/", "%2F")
        if parts:
            parts[-1] += tail
        else:
            head += tail
    path = "/".join([head, *parts])
    if len(path) > MAX_ITEM_PATH_LENGTH:
        digest = hashlib.sha256(url.text.encode("utf-8")).hexdigest()
        path = f"{url.host}{'' if url.port is None else f'_{url.port}'}/~{digest}"
    return _checked(path, connector_api.MAX_PATH_BYTES)


def revision_of(content: bytes) -> str:
    """``sha256:`` and the lower-case hex SHA-256 of the body as fetched."""
    if type(content) is not bytes:
        raise connector_api.InvalidValue("content must be bytes")
    return "sha256:" + hashlib.sha256(content).hexdigest()


def change_key(kind: str, external_id: str, source_revision: str, epoch: int) -> str:
    """``web:`` and the hex SHA-256 of kind, id, revision (empty for ``deleted``) and pass number,
    each followed by NUL except the last."""
    if type(kind) is not str or kind not in CHANGE_KINDS:
        raise connector_api.InvalidValue("kind is not a change kind")
    if type(epoch) is not int or epoch < 0:
        raise connector_api.InvalidValue("epoch must be an int of at least 0")
    for text in (external_id, source_revision):
        _checked(text, connector_api.MAX_KEY_BYTES)
    material = "\x00".join((kind, external_id, source_revision, str(epoch)))
    return _checked(
        "web:" + hashlib.sha256(material.encode("utf-8")).hexdigest(), connector_api.MAX_KEY_BYTES
    )
