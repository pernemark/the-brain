"""The Jira Cloud ``changes`` checkpoint (M06-12 decision 7). Pure: no I/O.

Compact JSON, at most ``MAX_CHECKPOINT_BYTES``, an object with exactly these keys:

- ``since``: the JQL date (``yyyy-MM-dd HH:mm``) of this pass, or null on the first pass;
- ``pass_start``: the pass's start, UTC ISO 8601 (``+00:00``);
- ``token``: the next page's ``nextPageToken``, opaque text of at most 2,048 bytes, or null;
- ``pages``: the pages of this pass read so far (M06-22 decision 6), an integer; a checkpoint
  written before it has none, which counts as 0.

Any other key, a missing key or a wrong type raises :class:`CheckpointRefused`. When a pass
completes, the next ``since`` is that pass's start minus 36 hours: JQL dates are in the account's
time zone (up to 14 hours from UTC) with minute precision, and clocks drift.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from brain.connectors.jiracloud.items_policy import jql_date
from brain.connectors.jiracloud.json_policy import JsonRefused, parse_json
from brain.connectors.jiracloud.paging_policy import fits
from brain.core.connector_api import MAX_CHECKPOINT_BYTES

OVERLAP = timedelta(hours=36)
_SINCE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}", re.ASCII)
_KEYS = frozenset({"since", "pass_start", "token"})


class CheckpointRefused(ValueError):
    """The checkpoint is not one this connector wrote (fixed text)."""


@dataclass(frozen=True, repr=False)
class PassState:
    since: str | None
    pass_start: datetime
    token: str | None
    pages: int = 0

    def __repr__(self) -> str:
        return "<PassState>"


def first_pass(now: datetime) -> PassState:
    return PassState(None, now.astimezone(UTC), None)


def next_pass(state: PassState, now: datetime) -> PassState:
    """The state after a completed pass: ``since`` overlaps the pass start by 36 hours."""
    return PassState(jql_date(state.pass_start - OVERLAP), now.astimezone(UTC), None)


def dump(state: PassState) -> str:
    value = json.dumps(
        {
            "since": state.since,
            "pass_start": state.pass_start.isoformat(),
            "token": state.token,
            "pages": state.pages,
        },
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
    if type(data) is not dict or set(data) - {"pages"} != _KEYS:
        raise CheckpointRefused("the checkpoint is not valid")
    since, token = data["since"], data["token"]
    if since is not None and (type(since) is not str or _SINCE.fullmatch(since) is None):
        raise CheckpointRefused("the checkpoint since is not a JQL date")
    if token is not None and (type(token) is not str or not token or not fits(token)):
        raise CheckpointRefused("the checkpoint token is not a token")
    pages = data.get("pages", 0)
    if type(pages) is not int or pages < 0:
        raise CheckpointRefused("the checkpoint pages are not a count")
    return PassState(since, _time(data["pass_start"]), token, pages)
