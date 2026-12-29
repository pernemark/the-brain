"""The core's checks of the optional call ``still_gives`` (``docs/work/M12-99.md`` decisions 2 to
4), used by ``CheckedConnector.still_gives``.

What is asked is checked before the connector is called, and what it answers before anything is read
from it: exactly a ``frozenset`` of exactly ``str``, its length looked at first. An id that was not
asked for is dropped and named in no log record. A wrong answer gives nobody.

Nothing here decides who may see content.
"""

from __future__ import annotations

from typing import Final

from brain.core.connector_errors import ContractViolation
from brain.core.connector_values import ItemRef

MAX_STILL_GIVES: Final = 50
NOT_BY_RULES = "still_gives is asked only by its rules"
INVALID = "still_gives returned an invalid answer"


class NoAnswer(frozenset[str]):
    """What a call that failed gives: nobody, as an empty answer does. The core tells the two apart,
    since content whose question failed has not been seen to move (``docs/work/M12-100.md``)."""


def asked_ids(refs: object) -> frozenset[str]:
    """The ids of ``refs``, or ``ValueError``: a tuple of 1 to ``MAX_STILL_GIVES`` refs with
    different ids, each with a path and a source revision."""
    if type(refs) is not tuple or not 1 <= len(refs) <= MAX_STILL_GIVES:
        raise ValueError(NOT_BY_RULES)
    ids: set[str] = set()
    for ref in refs:
        if type(ref) is not ItemRef or ref.path is None or ref.source_revision is None:
            raise ValueError(NOT_BY_RULES)
        ids.add(ref.external_id)
    if len(ids) < len(refs):
        raise ValueError(NOT_BY_RULES)
    return frozenset(ids)


def checked(answer: object, asked: frozenset[str]) -> frozenset[str]:
    """The ids of ``answer`` that were asked for, or :class:`ContractViolation`. The types are
    checked before anything of the answer is used, so no code of the connector runs here."""
    if type(answer) is not frozenset or len(answer) > MAX_STILL_GIVES:
        raise ContractViolation(INVALID)
    if any(type(member) is not str for member in answer):
        raise ContractViolation(INVALID)
    return asked & answer
