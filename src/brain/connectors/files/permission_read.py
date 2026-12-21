"""``permissions`` of one file (``docs/work/M04-7.md`` criteria 2, 7 and 9; D5).

Without a ``principal_host``, with an invalid configuration, a ref without a path, or a path or
id ``fetching.raw_names`` refuses, it raises ``PermissionUnknown`` before any I/O. Otherwise it
asks the backend for the file's access facts (``ShareBackend.access``), takes ``read_at`` from the
platform's UTC clock after that call, and computes the principals with ``access_calc``. Every
backend error, a config or root error, unknown evidence and a principal the core refuses give
``PermissionUnknown`` (fixed text, raised outside every ``except`` block, so no chain). It never
raises ``ItemGone`` and never reuses evidence of an earlier call.
"""

from __future__ import annotations

from datetime import UTC, datetime

from brain.connectors.files import access_calc, config_policy, fetching
from brain.connectors.files.backend import BackendError, ItemAccess, open_backend
from brain.connectors.files.errors import no_evidence
from brain.core.connector_api import (
    ConnectorError,
    InvalidPrincipal,
    InvalidValue,
    ItemRef,
    PermissionEvidence,
    Source,
)


def _target(source: Source, item_ref: ItemRef) -> tuple[str, tuple[str, ...], int] | None:
    """(host, raw names, file id), or ``None`` when no evidence can be read (no I/O)."""
    try:
        config = config_policy.parse(source.config)
    except ConnectorError:
        return None
    if config.principal_host is None:
        return None
    parsed = fetching.raw_names(item_ref)
    if parsed is None:
        return None
    _, names, file_id = parsed
    return config.principal_host, names, file_id


async def _access(source: Source, names: tuple[str, ...], file_id: int) -> ItemAccess | None:
    try:
        async with open_backend(source) as backend:
            return await backend.access(names, file_id)
    except (BackendError, ConnectorError):
        pass
    return None


def _evidence(principals: frozenset[str], read_at: datetime) -> PermissionEvidence | None:
    try:
        return PermissionEvidence(principals, read_at)
    except (InvalidPrincipal, InvalidValue):
        pass
    return None


async def permissions(source: Source, item_ref: ItemRef) -> PermissionEvidence:
    target = _target(source, item_ref)
    if target is None:
        raise no_evidence()
    host, names, file_id = target
    access = await _access(source, names, file_id)
    if access is None:
        raise no_evidence()
    read_at = datetime.now(UTC)
    principals = access_calc.evidence(access, host, len(names) + 1)
    if principals is None:
        raise no_evidence()
    evidence = _evidence(principals, read_at)
    if evidence is None:
        raise no_evidence()
    return evidence
