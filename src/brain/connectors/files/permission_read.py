"""``permissions`` of one file (``docs/work/M04-7.md`` criteria 2, 7 and 9, ``docs/work/M04-8.md``
decision 5; D5).

Without a ``principal_host`` or with an invalid configuration it raises ``PermissionUnknown``
before any I/O. A ref without a path is resolved through the source's known items
(``known_ref``): only a live known item gives a path; an unknown id, a deleted item or a
view that cannot answer is ``PermissionUnknown``. A path, given or resolved, that
``fetching.raw_names`` refuses is ``PermissionUnknown`` before any backend call. Otherwise it asks
the backend for the file's access facts (``ShareBackend.access``, which opens the file at that
path only if it still has the ref's file id, and never for reading), takes ``read_at`` from the
platform's UTC clock after that call, and computes the principals with ``access_calc``
(``evidence_read``). Every backend error, a config or root error, unknown evidence and a principal
the core refuses give ``PermissionUnknown`` (fixed text, raised outside every ``except`` block, so
no chain). It never raises ``ItemGone``, never gives evidence of another file and never reuses
evidence of an earlier call.
"""

from __future__ import annotations

from datetime import UTC, datetime

from brain.connectors.files import config_policy, evidence_read, fetching, known_ref
from brain.connectors.files.backend import open_backend
from brain.connectors.files.errors import no_evidence
from brain.core.connector_api import (
    ConnectorError,
    InvalidPrincipal,
    InvalidValue,
    ItemRef,
    PermissionEvidence,
    Source,
)


def _host(source: Source) -> str | None:
    try:
        config = config_policy.parse(source.config)
    except ConnectorError:
        return None
    return config.principal_host


async def _principals(
    source: Source, host: str, names: tuple[str, ...], file_id: int
) -> frozenset[str] | None:
    read: evidence_read.Read = evidence_read.UNKNOWN
    try:
        async with open_backend(source) as backend:
            read = await evidence_read.read(backend, host, names, file_id)
    except ConnectorError:
        read = evidence_read.UNKNOWN
    return read.principals


def _evidence(principals: frozenset[str], read_at: datetime) -> PermissionEvidence | None:
    try:
        return PermissionEvidence(principals, read_at)
    except (InvalidPrincipal, InvalidValue):
        pass
    return None


async def permissions(source: Source, item_ref: ItemRef) -> PermissionEvidence:
    host = _host(source)
    if host is None:
        raise no_evidence()
    ref = (await known_ref.resolve(source, item_ref)).ref
    parsed = None if ref is None else fetching.raw_names(ref)
    if parsed is None:
        raise no_evidence()
    _, names, file_id = parsed
    principals = await _principals(source, host, names, file_id)
    if principals is None:
        raise no_evidence()
    evidence = _evidence(principals, datetime.now(UTC))
    if evidence is None:
        raise no_evidence()
    return evidence
