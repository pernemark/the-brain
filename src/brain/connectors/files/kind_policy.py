"""Whether a visited file is reported, as what, and what its key is chained to (pure;
``docs/work/M04-8.md`` decision 2). The one rule for the walk, the sweep of an incomplete pass and
``walk_phase.lost_change``.
"""

from __future__ import annotations

from typing import Literal

from brain.connectors.files import key_calc
from brain.core.connector_api import Change, KnownItem

Kind = Literal["added", "changed", "renamed"]
Decided = tuple[Kind, str | None]


def decide(
    earlier: Change | None, path: str, state: str, known: KnownItem | None, unread: bool = False
) -> Decided | None:
    """(kind, the key the new key is chained to), or ``None`` when the file is unchanged.
    ``earlier`` is the change already reported for the id in this page."""
    if earlier is not None:
        return ("changed" if earlier.path == path else "renamed"), earlier.change_key
    if known is None or known.deleted:
        return "added", None if known is None else known.change_key
    if not unread and key_calc.state_of(known.change_key) == state:
        return None
    return ("changed" if known.path == path else "renamed"), known.change_key
