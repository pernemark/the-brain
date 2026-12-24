"""The evidence of several items from one call: what ``permissions_of`` returns
(``docs/work/M12-72.md`` decisions 1 and 2).

An :class:`EvidenceAnswer` names its item and holds either the item's own evidence or why there is
none. An answer counts for the item it names and for no other, wherever it stands in the batch.
Like :class:`~brain.core.connector_evidence.PermissionEvidence`, nothing here is a decision, and
nothing has a default that lets anybody see anything: an item without a usable answer has no
evidence. The core checks every batch again (``brain.core.connector_evidence_check``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from brain.core.connector_errors import InvalidValue, RateLimited
from brain.core.connector_evidence import PermissionEvidence
from brain.core.connector_fields import as_tuple, one_of, text

MAX_EVIDENCE_GROUP = 250  # the items of one call
EVIDENCE_OUTCOMES = ("unknown", "gone", "failed")


@dataclass(frozen=True)
class EvidenceAnswer:
    """What the connector read for the item ``external_id``: its ``evidence``, with the item's own
    ``read_at``, or the ``outcome`` that the call for this item alone would have ended in.

    ``unknown``: its evidence cannot be established (``PermissionUnknown``). ``gone``: the source
    no longer has it (``ItemGone``); nothing is deleted because of it. ``failed``: any other error
    of this item alone. A rate limit of the source is none of them (:class:`EvidenceBatch`).
    """

    external_id: str
    evidence: PermissionEvidence | None = None
    outcome: str | None = None

    def __post_init__(self) -> None:
        text(self.external_id, "external_id")
        if self.evidence is None:
            one_of(self.outcome, EVIDENCE_OUTCOMES, "outcome")
        elif type(self.evidence) is not PermissionEvidence or self.outcome is not None:
            raise InvalidValue("an answer holds evidence or an outcome, not both")


@dataclass(frozen=True)
class EvidenceBatch:
    """One answer for each item asked for, in any order.

    ``limit`` is the rate limit of the source as a whole that ended the call early. Then the
    answers are what was read before it, at least one, and every item without an answer was **not
    reached**: it is no ``unknown`` and no ``failed`` one. A limit before the first answer is a bare
    :class:`~brain.core.connector_errors.RateLimited`, as from every other call.
    """

    answers: Sequence[EvidenceAnswer]
    limit: RateLimited | None = None

    def __post_init__(self) -> None:
        answers = as_tuple(self.answers, EvidenceAnswer, "answers")
        if self.limit is not None and not issubclass(type(self.limit), RateLimited):
            raise InvalidValue("limit must be a RateLimited")
        object.__setattr__(self, "answers", answers)
