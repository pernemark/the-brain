"""One file's evidence from the backend's access facts (``docs/work/M04-7.md`` decisions 1 to 9,
``docs/work/M04-8.md`` decision 4).

:func:`read` asks ``ShareBackend.access`` for the file at the raw names with that id and computes
its principals with ``access_calc``. The result is ``vanished`` when the file is no longer there
with that id (the walk then leaves it to the next pass), else its principals, or ``None`` when the
evidence is unknown: any other backend error, an unknown or untrusted mount, an ACL the parser
refuses, or a set of principals the core would refuse. Nothing here raises a backend error.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from brain.connectors.files import access_calc
from brain.connectors.files.backend import BackendError, ShareBackend, Vanished
from brain.core.connector_api import InvalidPrincipal, InvalidValue, PermissionEvidence


@dataclass(frozen=True)
class Read:
    vanished: bool
    principals: frozenset[str] | None


VANISHED = Read(True, None)
UNKNOWN = Read(False, None)


def _valid(principals: frozenset[str]) -> bool:
    try:
        PermissionEvidence(principals, datetime.now(UTC))
    except (InvalidPrincipal, InvalidValue):
        return False
    return True


async def read(backend: ShareBackend, host: str, names: tuple[str, ...], file_id: int) -> Read:
    outcome: Read | None = None
    try:
        access = await backend.access(names, file_id)
    except Vanished:
        outcome = VANISHED
    except BackendError:
        outcome = UNKNOWN
    if outcome is not None:
        return outcome
    principals = access_calc.evidence(access, host, len(names) + 1)
    if principals is None or not _valid(principals):
        return UNKNOWN
    return Read(False, principals)
