"""Whether a person can be shown the whole of what a waiting request would do
(``docs/work/M13-25.md`` decision 4). Pure, no I/O.

**What cannot be shown whole nobody can confirm,** and the server says so, not the page alone: the
answer of ``GET`` and the refusal of ``confirm`` both ask here
(``request_answer_calc.why_not``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Final

CONSOLE_NAME: Final = "operator"
"""The name that the console's token stands for. Said here again, since only the composition root
reaches the module of the token (rule ``operator-token``); a test holds the two together."""

EDIT: Final = "edit"
REMOVE: Final = "remove"
RETIRE: Final = "retire"
REINSTATE: Final = "reinstate"
OPERATOR_ADD: Final = "operator_add"
OPERATOR_ENABLE: Final = "operator_enable"
OPERATOR_DISABLE: Final = "operator_disable"

# A service identity that reads content (M12-85).
IDENTITY_ADD: Final = "identity_add"
IDENTITY_ENABLE: Final = "identity_enable"
IDENTITY_SET_SOURCES: Final = "identity_set_sources"
IDENTITY_SET_PRINCIPALS: Final = "identity_set_principals"

OPERATORS: Final = frozenset({OPERATOR_ADD, OPERATOR_ENABLE, OPERATOR_DISABLE})
READER_SETS: Final = frozenset({IDENTITY_SET_SOURCES, IDENTITY_SET_PRINCIPALS})
READERS: Final = frozenset({IDENTITY_ADD, IDENTITY_ENABLE, *READER_SETS})
COLLECTIONS: Final = frozenset({RETIRE, REINSTATE})
# The index, the purge and the bucket (M13-33).
REINDEX: Final = "reindex"
REBUILD: Final = "rebuild_index"
PURGE: Final = "purge"
REPAIR: Final = "repair_content_store"
DEPLOYMENT: Final = frozenset(
    {"check_index", REBUILD, "count_purge", PURGE, "check_content_store", REPAIR, "ensure_bucket"}
)
"""The actions about the deployment as a whole: a request has no source."""
DELETIONS: Final = frozenset({PURGE, REPAIR})
"""What deletes for good: ``proposed`` has the last count or check."""
COUNT_HOLDS: Final = timedelta(hours=24)
"""How long a count of what a purge would remove lets a person confirm the purge."""
WITH_FORM: Final = frozenset({EDIT, *COLLECTIONS, *OPERATORS, *READERS, *DELETIONS})
"""The actions that have a form in ``proposed``."""
KEEPS_MARK: Final = frozenset({REMOVE, *COLLECTIONS})
"""They do not use the settings of their source: who confirms one has confirmed no address, so the
mark ``unconfirmed`` stays."""


def locks_out(name: str, confirmer: str | None) -> bool:
    """Exception 2 of the plan: ``name`` is one that must not be disabled by a request."""
    return name in (CONSOLE_NAME, confirmer)


def count_holds(last_count: Mapping[str, Any] | None, at: datetime) -> bool:
    """Whether the last count that is done lets a purge be confirmed at ``at``: it has the window
    that it was made with, and is not older than :data:`COUNT_HOLDS`."""
    if last_count is None or type(last_count["report"].get("window_seconds")) is not int:
        return False
    return at - datetime.fromisoformat(last_count["finished_at"]) <= COUNT_HOLDS


def whole(
    steps: Sequence[Mapping[str, Any]], proposed: Mapping[str, Any] | None, reader: str | None
) -> bool:
    """False for steps, of the shapes of the contract, that a person cannot confirm from what
    ``proposed`` says. ``reader``: who looks, or confirms."""
    for step in steps:
        action = step["action"]
        if action == OPERATOR_DISABLE and locks_out(step["name"], reader):
            return False
        if action not in WITH_FORM:
            continue
        if proposed is None or proposed.get("changes_more", 0) > 0:
            return False
        if action in COLLECTIONS and proposed["collection"] is None:
            return False
        # It holds something else than when this was asked, or it is an operator's name now.
        if action in READERS and not proposed["reading"]["current"]:
            return False
    return True
