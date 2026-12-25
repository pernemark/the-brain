"""The calls to OpenSearch, over ``httpx``: the indexer's (``docs/work/M08-3.md`` 9) and the
document query's (``docs/work/M08-4.md`` 8) and the rebuild's (``docs/work/M08-9.md`` 3).

TLS is verified (host name too) against ``search_ca_file`` and the system store, and a configured
user is sent as Basic authentication over ``https`` only (``docs/work/M08-11.md`` 3 and 4).
No redirect is followed, no proxy of the environment is used, and a response is read with a bound.
Errors have fixed text and never hold anything of a response: ``IndexUnavailable`` for a
connection error, a time-out or a ``5xx``, ``IndexOvertaken`` for a write that came too late,
``IndexRejected`` for everything else unexpected.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any, Final

import httpx

from brain.config import Settings
from brain.core import fetch_transport
from brain.search import bulk_calc
from brain.search.search_credential import credential
from brain.search.search_errors import (
    IndexOvertaken,
    IndexRejected,
    IndexUnavailable,
    SearchError,
)

MAX_RESPONSE_BYTES: Final = 16 * 1024 * 1024
_EXISTS: Final = "resource_already_exists_exception"
_MISSING_DOC: Final = "document_missing_exception"
_CONFLICT: Final = "version_conflict_engine_exception"


def _parse(content: bytes) -> dict[str, Any]:
    try:
        value = json.loads(content)
    except (ValueError, RecursionError):  # the error holds the content: dropped, never chained
        value = None
    if type(value) is not dict:
        raise IndexRejected
    return value


def _meta(found: object) -> object:
    """The ``_meta`` of one index's entry in a mapping answer."""
    mapping = found.get("mappings") if isinstance(found, dict) else None
    return mapping.get("_meta") if isinstance(mapping, dict) else None


def _error_type(answer: dict[str, Any]) -> object:
    error = answer.get("error")
    return error.get("type") if isinstance(error, dict) else None


def _all_shards(status: int, answer: dict[str, Any]) -> None:
    shards = answer.get("_shards")
    if status != 200 or not isinstance(shards, dict) or shards.get("failed") != 0:
        raise IndexRejected


def _missing_ids(actions: list[bulk_calc.Action], answer: dict[str, Any]) -> set[str]:
    """The ids an ``update`` found no document for. ``IndexOvertaken`` for a document that another
    call has written since; any other item error is ``IndexRejected``."""
    items = answer.get("items")
    if type(items) is not list or len(items) != len(actions):
        raise IndexRejected
    missing: set[str] = set()
    for action, item in zip(actions, items, strict=True):
        result = item.get(action.verb) if isinstance(item, dict) else None
        if not isinstance(result, dict) or type(status := result.get("status")) is not int:
            raise IndexRejected
        if action.verb == "update" and status == 404 and _error_type(result) == _MISSING_DOC:
            missing.add(action.doc_id)
        elif status == 409 and _error_type(result) == _CONFLICT:
            raise IndexOvertaken
        elif "error" in result or not (
            200 <= status < 300 or (action.verb == "delete" and status == 404)
        ):
            raise IndexRejected
    return missing


class OpenSearchClient:
    """One connection pool to the configured node. Building it makes no request, but reads the CA
    file and, with a user name set, the password file: ``MissingSecret`` if there is none."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(
            base_url=settings.search_url,
            timeout=settings.search_timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            headers={"Accept-Encoding": "identity"},
            auth=credential(settings),
            verify=fetch_transport.tls_context(settings.search_ca_file),
            transport=transport,
        )

    def __repr__(self) -> str:
        return "<OpenSearchClient>"

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _call(
        self,
        method: str,
        path: str,
        content: bytes | None = None,
        media_type: str = "application/json",
    ) -> tuple[int, bytes]:
        failure: type[SearchError] | None = None
        status = 0
        received = bytearray()
        try:
            headers = None if content is None else {"Content-Type": media_type}
            async with self._client.stream(
                method, path, content=content, headers=headers
            ) as response:
                status = response.status_code
                async for piece in response.aiter_bytes():
                    received += piece
                    if len(received) > MAX_RESPONSE_BYTES:
                        failure = IndexRejected
                        break
        except (httpx.HTTPError, httpx.InvalidURL):
            failure = IndexUnavailable
        if failure is None and status >= 500:
            failure = IndexUnavailable
        if failure is not None:
            raise failure  # outside the handler: the cause, with its URL, is not chained
        return status, bytes(received)

    async def create_index(self, name: str, body: dict[str, Any], *, exists_ok: bool) -> None:
        """Create ``name``. With ``exists_ok`` an index that already exists is left as it is."""
        status, content = await self._call("PUT", f"/{name}", json.dumps(body).encode())
        if status == 200:
            return
        if not (exists_ok and status == 400 and _error_type(_parse(content)) == _EXISTS):
            raise IndexRejected

    async def put_alias(self, index: str, alias: str) -> None:
        status, _ = await self._call("PUT", f"/{index}/_alias/{alias}")
        if status != 200:
            raise IndexRejected

    async def alias_targets(self, alias: str) -> list[str]:
        """The indexes ``alias`` points to; empty if there is no such alias.

        The alias is also the index of the request: without one, a secured node wants the
        permission to read aliases on every index (``docs/work/M08-18.md`` 1)."""
        status, content = await self._call("GET", f"/{alias}/_alias/{alias}")
        if status == 404:
            return []
        if status != 200:
            raise IndexRejected
        return sorted(_parse(content))

    async def alias_indexes(self, alias: str) -> list[str]:
        """Every index whose name starts ``<alias>-m``; the caller decides which are its own."""
        status, content = await self._call("GET", f"/{alias}-m*/_alias")
        if status != 200:
            raise IndexRejected
        return sorted(_parse(content))

    async def switch_alias(self, index: str, alias: str) -> None:
        """Move ``alias`` to ``index`` alone, in one atomic request.

        Each index the alias names is removed by its own name: a pattern would cover the index of
        the security plugin, and a secured node refuses that (``docs/work/M08-19.md``)."""
        held = await self.alias_targets(alias)
        actions = [{"remove": {"index": name, "alias": alias}} for name in held]
        actions.append({"add": {"index": index, "alias": alias}})
        status, _ = await self._call("POST", "/_aliases", json.dumps({"actions": actions}).encode())
        if status != 200:
            raise IndexRejected

    async def delete_index(self, name: str) -> None:
        """Delete the index ``name``; one that is not there is accepted."""
        status, _ = await self._call("DELETE", f"/{name}")
        if status not in (200, 404):
            raise IndexRejected

    async def refresh(self, index: str) -> None:
        status, content = await self._call("POST", f"/{index}/_refresh")
        _all_shards(status, _parse(content))

    async def count(self, index: str, body: bytes | None = None) -> int:
        """The documents of ``index`` as of its last refresh, or those that the query matches."""
        status, content = await self._call(
            "GET" if body is None else "POST", f"/{index}/_count", body
        )
        answer = _parse(content)
        _all_shards(status, answer)
        if type(found := answer.get("count")) is not int:
            raise IndexRejected
        return found

    async def meta(self, index: str) -> object:
        """The ``_meta`` of the mapping of ``index``."""
        status, content = await self._call("GET", f"/{index}/_mapping")
        if status != 200:
            raise IndexRejected
        return _meta(_parse(content).get(index))

    async def index_mapping(self, alias: str) -> dict[str, object] | None:
        """The indexes ``alias`` names, each with its ``_meta``; ``None`` if it names none."""
        status, content = await self._call("GET", f"/{alias}/_mapping")
        if status == 404:
            return None
        if status != 200:
            raise IndexRejected
        return {name: _meta(found) for name, found in _parse(content).items()}

    async def search(self, index: str, body: bytes) -> dict[str, Any]:
        """The answer of one search of the physical ``index``; never a partial one by request."""
        path = f"/{index}/_search?allow_partial_search_results=false"
        return await self._query(path, body)

    async def mget(self, index: str, body: bytes) -> dict[str, Any]:
        """The answer of one multi-get on the physical ``index``."""
        return await self._query(f"/{index}/_mget", body)

    async def _query(self, path: str, body: bytes) -> dict[str, Any]:
        status, content = await self._call("POST", path, body)
        if status != 200:
            raise IndexRejected
        return _parse(content)

    async def bulk(self, index: str, actions: Iterable[bulk_calc.Action]) -> set[str]:
        """Send ``actions`` in bounded requests; the ids of updates with no document."""
        missing: set[str] = set()
        for held, body in bulk_calc.batches(index, actions):
            status, content = await self._call("POST", "/_bulk", body, "application/x-ndjson")
            if status != 200:
                raise IndexRejected
            missing |= _missing_ids(held, _parse(content))
        return missing
