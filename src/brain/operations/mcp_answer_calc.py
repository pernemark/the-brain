"""What a tool shows of a route's answer (pure, no I/O; ``docs/work/M13-15.md`` decision 6).

Both functions leave out keys, rows or lines and compute nothing: whatever a tool says is what the
route said. A ``settings_digest`` is left out wherever the settings that it stands for are not in
the same answer, so that no client sends back the digest of settings it was not shown.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any, Final

INVALID: Final = "invalid"
_KEPT: Final = (
    "id",
    "name",
    "connector_type",
    "state",
    "credential_state",
    "unconfirmed",
    "last_sync",
    "last_sync_success_at",
    "last_reconcile",
    "last_reconcile_success_at",
)
_RUNS: Final = ("last_sync", "last_reconcile")
_KEPT_OF_A_RUN: Final = ("finished_at", "error_class")
_FAMILY: Final = "# HELP "


class Refused(ValueError):
    """A call that is answered with a tool error. ``detail`` is a fixed code, with the name of one
    of our own fields at most, never a value."""

    def __init__(self, code: str, field: str = "") -> None:
        self.code = code
        self.detail = f"{code} {field}".rstrip()
        super().__init__(self.detail)


def invalid(field: str = "") -> Refused:
    return Refused(INVALID, field)


def id_of(body: str) -> str:
    """The id of the source of a ``DetailAnswer``."""
    return str(json.loads(body)["source"]["id"])


def number_of(body: str) -> int:
    """The number of the request of a ``RequestAnswer``."""
    return int(json.loads(body)["request"]["number"])


def asks(body: str) -> bool:
    """Whether this answer to an edit is a request that a person has to confirm."""
    return "request" in json.loads(body)


def _row(source: dict[str, Any]) -> dict[str, Any]:
    row = {key: source[key] for key in _KEPT}
    for run in _RUNS:
        if row[run] is not None:
            row[run] = {key: row[run][key] for key in _KEPT_OF_A_RUN}
    return row


def sources_page(body: str, state: str | None, after: str | None, limit: int) -> str:
    """The page of ``GET /api/sources``: at most ``limit`` sources in ``state``, behind the one
    named ``after``; ``next`` is the last name given when there are more, else null.

    The place of ``after`` is found by equality in the list as the route gives it, before the filter
    by ``state``: names are never compared, since their order is the route's own, and a source that
    has changed its state since the last page still marks its place. A name is never given to
    another source and none is taken off the list, so one that is not there is ``invalid``."""
    sources: list[dict[str, Any]] = json.loads(body)["sources"]
    if after is not None:
        places = [place for place, each in enumerate(sources) if each["name"] == after]
        if not places:
            raise invalid("after")
        sources = sources[places[0] + 1 :]
    found = [each for each in sources if state is None or each["state"] == state]
    page = [_row(each) for each in found[:limit]]
    more = len(found) > limit
    answer = {"sources": page, "next": page[-1]["name"] if more else None}
    return json.dumps(answer, ensure_ascii=False, separators=(",", ":"))  # as the routes write


def families(body: str, names: Collection[str]) -> str:
    """The metric families ``names`` of an exposition text, each with its two comment lines. One
    that has no sample now is not in the text and gives nothing."""
    kept: list[str] = []
    wanted = False
    for line in body.splitlines(keepends=True):
        if line.startswith(_FAMILY):
            wanted = line.removeprefix(_FAMILY).split(" ", 1)[0] in names
        if wanted:
            kept.append(line)
    return "".join(kept)
