"""One file's evidence from the backend's access facts (``docs/work/M04-7.md`` decisions 1 to 9,
``docs/work/M04-8.md`` decision 4).

:func:`read` asks ``ShareBackend.access`` for the file at the raw names with that id and computes
its principals with ``access_calc``. The result is ``vanished`` when the file is no longer there
with that id (the walk then leaves it to the next pass), else its principals, or ``None`` when the
evidence is unknown: any other backend error (``failed``: no facts were read, so nothing may be
concluded from an equal earlier result; ``docs/work/M04-24.md``, amendment), an unknown or
untrusted mount, an ACL or descriptor the parser refuses, facts of the variant the
configured backend does not give
(``evidence_calc``, ``docs/work/M04-20.md`` decision 8), or a set of principals the core would
refuse. Nothing here raises a backend error.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from brain.connectors.files import evidence_calc
from brain.connectors.files.backend import BackendError, ItemAccess, ShareBackend, Vanished
from brain.connectors.files.config_policy import ShareConfig
from brain.core.connector_api import InvalidPrincipal, InvalidValue, PermissionEvidence


@dataclass(frozen=True)
class Read:
    vanished: bool
    principals: frozenset[str] | None
    failed: bool = False  # a backend error: no facts were read
    at_one_moment: bool = False  # ``access`` itself says so (``local_access``)


VANISHED = Read(True, None)
UNKNOWN = Read(False, None)
FAILED = Read(False, None, failed=True)


def _valid(principals: frozenset[str]) -> bool:
    try:
        PermissionEvidence(principals, datetime.now(UTC))
    except (InvalidPrincipal, InvalidValue):
        return False
    return True


async def principals_of(
    backend: ShareBackend, config: ShareConfig, names: tuple[str, ...], file_id: int
) -> Read:
    """As :func:`read`, but the principals are not yet checked by the core's rules: the caller
    builds the evidence with them at once (``permission_group``)."""
    outcome: Read | None = None
    try:
        access = await backend.access(names, file_id)
    except Vanished:
        outcome = VANISHED
    except BackendError:
        outcome = FAILED
    if outcome is not None:
        return outcome
    word = isinstance(access, ItemAccess) and access.at_one_moment
    principals = evidence_calc.evidence(access, config, len(names))
    return Read(False, principals, at_one_moment=word)


async def read(
    backend: ShareBackend, config: ShareConfig, names: tuple[str, ...], file_id: int
) -> Read:
    found = await principals_of(backend, config, names, file_id)
    if found.principals is not None and not _valid(found.principals):
        return UNKNOWN
    return found
