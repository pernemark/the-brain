"""``FileShareConnector``: the four contract methods (``docs/work/M04-6.md`` criteria 1, 2, 12) and
the optional ``permissions_of`` (``permission_group``, ``docs/work/M12-73.md``) and
``still_gives`` (``still``, ``docs/work/M12-105.md``).

Building it takes no arguments and does no I/O; the configuration is read from ``source.config``
on every call and never cached. :func:`factory` builds a new one per call (``docs/work/M04-8.md``
decision 7; registered in ``brain.worker.connectors``). ``changes``, ``discover`` and a
``permissions`` call without a path read the source's known items (``source.known``,
``docs/work/M04-8.md``); so does ``fetch`` of a ref without a path, only to raise ``ItemGone`` for
a known item that is deleted (the contract kit's ``deleted-not-present``); any other ref without a
path stays unavailable, as in M04-6. ``permissions`` reads the file's owners, modes and POSIX access
ACLs and those of every directory from ``/`` to it (``permission_read``, ``docs/work/M04-7.md``);
whatever it cannot establish raises ``PermissionUnknown`` (fail closed, D5); ``permissions_of``
gives for several files at once what ``permissions`` gives for each.
"""

from __future__ import annotations

from brain.connectors.files import (
    config_policy,
    fetching,
    known_ref,
    listing,
    passes,
    permission_group,
    permission_read,
    still,
)
from brain.connectors.files.backend import open_backend
from brain.connectors.files.errors import gone
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    Discovery,
    EvidenceBatch,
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
            return await listing.discover(
                backend, config, source.limits.max_item_bytes, source.known, passes.HASH_BUDGET
            )

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        config = config_policy.parse(source.config)
        async with open_backend(source) as backend:
            return await passes.changes(
                backend, config, source.limits.max_item_bytes, source.known, checkpoint
            )

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        config = config_policy.parse(source.config)
        if item_ref.path is None and (await known_ref.resolve(source, item_ref)).deleted:
            raise gone()
        async with open_backend(source) as backend:
            return await fetching.fetch(backend, config, source.limits.max_item_bytes, item_ref)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        return await permission_read.permissions(source, item_ref)

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> EvidenceBatch:
        return await permission_group.permissions_of(source, refs)

    async def still_gives(self, source: Source, refs: tuple[ItemRef, ...]) -> frozenset[str]:
        return await still.still_gives(source, refs, passes.HASH_BUDGET)


def factory() -> FileShareConnector:
    """A new connector per call, with no I/O (``brain.core.connector_api.ConnectorFactory``)."""
    return FileShareConnector()
