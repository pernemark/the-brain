"""Whether a visited file is reported, as what, and what its key is chained to (pure;
``docs/work/M04-8.md`` decision 2). The one rule for the walk, the sweep of an incomplete pass and
``walk_phase.lost_change``.

The key holds the state a pass read, evidence included, but the catalog's evidence comes from
another read: the engine's ``permissions`` after the change, or a reconcile. So a live file is
unchanged only when its state is that of the known key **and** the catalog holds no grant other than
what this pass read (:func:`grants_other`, ``docs/work/M04-26.md`` decision 1). Otherwise closed
access would stay open while the pass reads the state it knows.
"""

from __future__ import annotations

from typing import Literal

from brain.connectors.files import key_calc
from brain.core.connector_api import Change, KnownItem, evidence_digest

Kind = Literal["added", "changed", "renamed"]
Decided = tuple[Kind, str | None]


def grants_other(known: KnownItem, principals: frozenset[str] | None) -> bool:
    """Whether the catalog holds a grant that is not exactly ``principals``, what this pass read
    (``None``: unknown evidence).

    A catalog without a grant (a digest of ``None``) holds none, whatever was read: it shows the
    file to nobody. Evidence read as unknown, or as known without principals, equals no grant; the
    digest of the empty set stands for neither and is not compared."""
    held = known.evidence_digest
    if held is None:
        return False
    return not principals or held != evidence_digest(principals)


def decide(
    earlier: Change | None,
    path: str,
    state: str,
    principals: frozenset[str] | None,
    known: KnownItem | None,
    unread: bool = False,
) -> Decided | None:
    """(kind, the key the new key is chained to), or ``None`` when the file is unchanged.

    ``earlier`` is the change already reported for the id in this page; ``principals`` the evidence
    just read, ``None`` when unknown. ``unread``: the access facts could not be read, so nothing is
    concluded from an equal state (``docs/work/M04-24.md``, amendment)."""
    if earlier is not None:
        return ("changed" if earlier.path == path else "renamed"), earlier.change_key
    if known is None or known.deleted:
        return "added", None if known is None else known.change_key
    same = key_calc.state_of(known.change_key) == state
    if same and not unread and not grants_other(known, principals):
        return None
    return ("changed" if known.path == path else "renamed"), known.change_key
