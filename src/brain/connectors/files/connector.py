"""``FileShareConnector``: the four contract methods (``docs/work/M04-6.md`` criteria 1, 2, 12).

Building it takes no arguments and does no I/O; the configuration is read from ``source.config``
on every call and never cached. ``permissions`` reads the file's owners, modes and POSIX access
ACLs and those of every directory from ``/`` to it (``permission_read``, ``docs/work/M04-7.md``);
whatever it cannot establish raises ``PermissionUnknown`` (fail closed, D5).
"""

from __future__ import annotations

from brain.connectors.files import config_policy, fetching, listing, passes, permission_read
from brain.connectors.files.backend import open_backend
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Discovery,
    FetchedItem,
    ItemRef,
    PermissionEvidence,
    Source,
)

CONNECTOR_TYPE = "files"
NAMESPACES = frozenset({"fs"})


class FileShareConnector:
    """A file share: a local directory now, an SMB share from M04-10 on."""

    @property
    def connector_type(self) -> str:
        return CONNECTOR_TYPE

    @property
    def principal_namespaces(self) -> frozenset[str]:
        return NAMESPACES

    async def discover(self, source: Source) -> Discovery:
        config = config_policy.parse(source.config)
        async with open_backend(source) as backend:
            return await listing.discover(backend, config, source.limits.max_item_bytes)

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        config = config_policy.parse(source.config)
        async with open_backend(source) as backend:
            return await passes.changes(backend, config, source.limits.max_item_bytes, checkpoint)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        config = config_policy.parse(source.config)
        async with open_backend(source) as backend:
            return await fetching.fetch(backend, config, source.limits.max_item_bytes, item_ref)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        return await permission_read.permissions(source, item_ref)
