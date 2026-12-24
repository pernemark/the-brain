"""The D4 warning vocabulary and where each code applies (pure, no I/O).

Four codes, always in this order: ``stale``, ``inferred``, ``scope_incomplete``,
``permission_unverified``. Run warnings (``scope_incomplete``, ``permission_unverified``) apply to
the whole answer and are carried once, at the top of the envelope. Item warnings (``stale``,
``inferred``) belong to one result.

- ``scope_incomplete``: the answer may miss something. The run's scope was narrowed to what the
  caller may use, so it may miss sources the caller asked for; what it shows rests on a source
  whose latest pass was partial or that has finished none (M10-11); or a part of the search could
  not be asked (M08-23).
- ``permission_unverified``: the run is a service run. Its results were decided for an unattended
  service identity and its source scope (spec section 5), not for any person's entitlement;
  whoever passes them on to a person must check that person's access. It never means uncertain
  evidence: unknown or expired evidence shows nothing (D5).
- ``stale``: the source has moved past the cited revision.
- ``inferred``: the result rests on an inferred relationship (D10).
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

STALE: Final = "stale"
INFERRED: Final = "inferred"
SCOPE_INCOMPLETE: Final = "scope_incomplete"
PERMISSION_UNVERIFIED: Final = "permission_unverified"

ORDER: Final = (STALE, INFERRED, SCOPE_INCOMPLETE, PERMISSION_UNVERIFIED)
RUN_WARNINGS: Final = frozenset({SCOPE_INCOMPLETE, PERMISSION_UNVERIFIED})
ITEM_WARNINGS: Final = frozenset({STALE, INFERRED})

_KINDS: Final = ("service", "user")


def _exactly(value: object, kind: type) -> bool:
    return type(value) is kind


def run_warnings(context_warnings: object, subject_kind: object) -> tuple[str, ...]:
    """The warnings of a whole run, each once, in :data:`ORDER`."""
    if not _exactly(context_warnings, tuple) or not isinstance(context_warnings, tuple):
        raise ValueError("run warnings must be a tuple of codes")
    if not all(_exactly(code, str) and code == SCOPE_INCOMPLETE for code in context_warnings):
        raise ValueError("a run carries no warning but scope_incomplete")
    if not _exactly(subject_kind, str) or subject_kind not in _KINDS:
        raise ValueError("the subject kind must be service or user")
    chosen = set(context_warnings)
    if subject_kind == "service":
        chosen.add(PERMISSION_UNVERIFIED)
    return tuple(code for code in ORDER if code in chosen)


def item_warnings(
    *,
    revision_id: UUID,
    current_revision_id: UUID | None,
    newer_at_source: bool,
    inferred: bool,
) -> tuple[str, ...]:
    """The warnings of one result, in :data:`ORDER`."""
    if not _exactly(newer_at_source, bool) or not _exactly(inferred, bool):
        raise ValueError("the warning flags must be booleans")
    chosen = set[str]()
    if revision_id != current_revision_id or newer_at_source:
        chosen.add(STALE)
    if inferred:
        chosen.add(INFERRED)
    return tuple(code for code in ORDER if code in chosen)
