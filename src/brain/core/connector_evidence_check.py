"""The core's check of an :class:`~brain.core.connector_evidence_group.EvidenceBatch`, used by
``CheckedConnector.permissions_of`` (``docs/work/M12-72.md`` decisions 3, 4 and 8).

An answer belongs to the id it names, never to its place:

* an id without an answer is ``unknown``, or not reached if the batch carries a limit;
* an id with two or more answers is ``unknown``, also when they are equal;
* an answer for an id that was not asked for is dropped and only counted.

Each item keeps its own. Its evidence is built again and its namespaces are checked by the
functions of the call for one item; what breaks a rule there is ``error`` for that item alone.
``read_at`` is the one its own answer gave. A batch that cannot be read as such (another type, more
answers than ``len(ids) + MAX_EVIDENCE_GROUP``, an answer whose id cannot be read) is a
:class:`~brain.core.connector_errors.ContractViolation`: then no answer of it counts.

Between two answers the event loop gets its turn as in the check of a listing
(``brain.core.connector_rebuild.in_turns``). Each answer is read once and in one go, and only
strings and the time are kept of it, never the built evidence.

Nothing here decides who may see content, and no log record holds an id or a principal.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final
from uuid import UUID

from brain.core import connector_rebuild
from brain.core.connector_errors import ContractViolation, InvalidValue, RateLimited
from brain.core.connector_evidence import PermissionEvidence, check_namespaces
from brain.core.connector_evidence_group import MAX_EVIDENCE_GROUP, EvidenceAnswer, EvidenceBatch
from brain.core.connector_fields import as_tuple
from brain.core.connector_rebuild_entries import field_values
from brain.core.exact_types import is_exactly

logger = logging.getLogger(__name__)

KNOWN: Final = "known"
UNKNOWN: Final = "unknown"
ERROR: Final = "error"
INVALID = "permissions_of returned an invalid batch"


@dataclass(frozen=True)
class CheckedAnswer:
    """What the call gave for one item. Principals, ``read_at`` and ``at_one_moment`` only with
    ``known``."""

    status: str
    principals: tuple[str, ...] = field(default=(), repr=False)
    read_at: datetime | None = None
    at_one_moment: bool = False


@dataclass(frozen=True)
class CheckedEvidence:
    """One :class:`CheckedAnswer` for each id asked for. With a ``limit`` an id may be missing: the
    item was not reached. ``not_asked``: how many answers named another item."""

    answers: Mapping[str, CheckedAnswer]
    limit: RateLimited | None
    not_asked: int = 0


async def checked(
    batch: EvidenceBatch, ids: tuple[str, ...], namespaces: frozenset[str], source_id: UUID
) -> CheckedEvidence:
    """The batch checked for the items ``ids``, or ``ContractViolation`` for the whole of it. A
    limit without an answer is raised, as the bare one it should have been."""
    found = await connector_rebuild.in_turns(_steps(batch, ids, namespaces), INVALID)
    if found.not_asked:
        logger.warning(
            "evidence for items not asked for was dropped",
            extra={"fields": {"source_id": str(source_id), "count": found.not_asked}},
        )
    if found.limit is not None and not found.answers:
        raise found.limit
    return found


def _steps(
    batch: EvidenceBatch, ids: tuple[str, ...], namespaces: frozenset[str]
) -> Iterator[CheckedEvidence | None]:
    """None wherever the event loop is due a turn, then what was found, once. The answers and the
    limit are taken before the first turn."""
    due = connector_rebuild.next_turn()
    given = field_values(batch, EvidenceBatch)
    if not is_exactly(given["answers"], tuple, list):
        raise InvalidValue("answers must be a tuple or a list")
    if len(given["answers"]) > len(ids) + MAX_EVIDENCE_GROUP:  # type: ignore[arg-type]
        raise InvalidValue("too many answers")
    answers = as_tuple(given["answers"], EvidenceAnswer, "answers")
    limit = _limit(given["limit"])
    asked = frozenset(ids)
    found: dict[str, CheckedAnswer] = {}
    not_asked = 0
    for answer in answers:
        if connector_rebuild.turn_is_due(due):
            yield None
            due = connector_rebuild.next_turn()
        own = _own(answer)
        external_id = own["external_id"]
        if type(external_id) is not str:
            raise InvalidValue("an answer names no item")
        if external_id not in asked:
            not_asked += 1
        elif external_id in found:
            found[external_id] = CheckedAnswer(UNKNOWN)  # what was kept of the first goes
        else:
            found[external_id] = _answer(own, namespaces)
    if limit is None:
        for external_id in ids:
            found.setdefault(external_id, CheckedAnswer(UNKNOWN))
    yield CheckedEvidence(found, limit, not_asked)


def _limit(given: object) -> RateLimited | None:
    if given is None:
        return None
    if not issubclass(type(given), RateLimited):
        raise InvalidValue("limit must be a RateLimited")
    return connector_rebuild.rate_limited(given)  # type: ignore[arg-type]  # its type is checked


def _own(answer: object) -> dict[str, object]:
    """The answer's own fields, taken once: what it holds later is not looked at."""
    own = object.__getattribute__(answer, "__dict__")
    if type(own) is not dict:
        raise InvalidValue("an answer has no plain field mapping")
    return dict(own)


def _answer(own: dict[str, object], namespaces: frozenset[str]) -> CheckedAnswer:
    """The answer of an item that was asked for. Whatever is wrong with it is ``error`` for this
    item, and for no other."""
    try:
        return connector_rebuild.guarded(lambda: _checked(own, namespaces), INVALID)
    except ContractViolation:
        return CheckedAnswer(ERROR)


def _checked(own: dict[str, object], namespaces: frozenset[str]) -> CheckedAnswer:
    given, outcome = own["evidence"], own["outcome"]
    if given is None and type(outcome) is str and outcome == "unknown":
        return CheckedAnswer(UNKNOWN)
    if outcome is not None or type(given) is not PermissionEvidence:
        return CheckedAnswer(ERROR)  # ``gone``, ``failed``, both, neither or another type
    evidence = connector_rebuild.evidence(given)
    check_namespaces(evidence, namespaces)
    principals = tuple(evidence.principal_strings())
    return CheckedAnswer(KNOWN, principals, evidence.read_at, evidence.at_one_moment)
