"""The empty or unmounted root guard (``docs/work/M04-8.md`` decision 6, criterion 6).

A share root that lists no entry, or whose own mount is not one M04-7's mount check accepts (known,
not idmapped, a trusted local filesystem type: ``access_calc.root_trusted``; on SMB, directories
whose share root's descriptor parses: ``evidence_calc.root_trusted``), looks exactly like a
share whose every file was deleted. So while the source's known items hold a live item, ``changes``
and ``discover`` raise the connector's listing failure instead: the run fails and nothing is
deleted, by the sweep or by reconcile. With no live known item an empty root is a valid empty
source. A view that cannot answer raises ``KnownItemsUnavailable`` (fail closed): the guard never
guesses that nothing is known. An operator who empties a share on purpose disables or removes the
source.
"""

from __future__ import annotations

from brain.connectors.files import evidence_calc
from brain.connectors.files.backend import BackendError, ShareBackend
from brain.connectors.files.errors import ListingFailed
from brain.core.connector_api import KnownItems


async def root_ok(backend: ShareBackend) -> bool:
    """Whether the root lists an entry and its mount is trusted; ``False`` on any backend error."""
    trusted = False
    try:
        entries = await backend.list_directory(())
        trusted = bool(entries) and evidence_calc.root_trusted(await backend.root_access())
    except BackendError:
        trusted = False
    return trusted


async def check(backend: ShareBackend, known: KnownItems) -> None:
    """Raise ``ListingFailed`` when the root is empty or untrusted while a live item is known."""
    live = await known.live_after(None, 1)
    if live and not await root_ok(backend):
        raise ListingFailed
