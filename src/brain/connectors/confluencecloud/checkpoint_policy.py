"""The Confluence Cloud ``changes`` checkpoint (M06-15 decision 6). Pure: no I/O.

Compact JSON, at most ``MAX_CHECKPOINT_BYTES``, an object with exactly three keys:

- ``since``: the CQL date (``yyyy-MM-dd HH:mm``) of this pass, or null on the first pass;
- ``pass_start``: the pass's start, UTC ISO 8601 (``+00:00``);
- ``cursor``: the cursor of the next page, or null; at most 2,048 bytes.

Any other key, a missing key or a wrong type raises :class:`CheckpointRefused`. When a pass
completes, the next ``since`` is that pass's start minus 36 hours: CQL dates are read in the
server's or the account's time zone (up to 14 hours from UTC) with minute precision, and clocks
drift.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from brain.connectors.confluencecloud.cursor_paging import MAX_CURSOR_BYTES
from brain.connectors.confluencecloud.items_policy import cql_date
from brain.connectors.confluencecloud.json_policy import JsonRefused, parse_json
from brain.core.connector_api import MAX_CHECKPOINT_BYTES

OVERLAP = timedelta(hours=36)
_SINCE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}", re.ASCII)
_KEYS = frozenset({"since", "pass_start", "cursor"})


class CheckpointRefused(ValueError):
    """The checkpoint is not one this connector wrote (fixed text)."""


@dataclass(frozen=True)
class PassState:
    since: str | None
    pass_start: datetime
    cursor: str | None


def first_pass(at: datetime) -> PassState:
    return PassState(None, at.astimezone(UTC), None)


def next_pass(state: PassState, at: datetime) -> PassState:
    """The state after a completed pass: ``since`` overlaps the pass start by 36 hours."""
    return PassState(cql_date(state.pass_start - OVERLAP), at.astimezone(UTC), None)


def dump(state: PassState) -> str:
    value = json.dumps(
        {"since": state.since, "pass_start": state.pass_start.isoformat(), "cursor": state.cursor},
        separators=(",", ":"),
        sort_keys=True,
    )
    if len(value.encode("utf-8")) > MAX_CHECKPOINT_BYTES:
        raise CheckpointRefused("the checkpoint is too long")
    return value


def _time(value: object) -> datetime:
    if type(value) is not str or len(value) > 40:
        raise CheckpointRefused("the checkpoint pass start is not a time")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        moment = None
    if moment is None or moment.utcoffset() != timedelta(0):
        raise CheckpointRefused("the checkpoint pass start is not a UTC time")
    return moment.astimezone(UTC)


def parse(value: str) -> PassState:
    if type(value) is not str or len(value.encode("utf-8", "surrogatepass")) > MAX_CHECKPOINT_BYTES:
        raise CheckpointRefused("the checkpoint is not valid")
    try:
        data = parse_json(value.encode("utf-8", "surrogatepass"))
    except JsonRefused:
        data = None
    if type(data) is not dict or set(data) != _KEYS:
        raise CheckpointRefused("the checkpoint is not valid")
    since, cursor = data["since"], data["cursor"]
    if since is not None and (type(since) is not str or _SINCE.fullmatch(since) is None):
        raise CheckpointRefused("the checkpoint since is not a CQL date")
    if cursor is not None and (
        type(cursor) is not str
        or not 0 < len(cursor.encode("utf-8", "surrogatepass")) <= MAX_CURSOR_BYTES
    ):
        raise CheckpointRefused("the checkpoint cursor is not one")
    return PassState(since, _time(data["pass_start"]), cursor)
