"""The rule ``history-named`` of the contract kit (``brain.testing.connector_contract``, M12-106).

A source that named the history of a collection once goes on naming one in every batch whose
entries of that collection have a link into a history, also a batch that goes on from a checkpoint:
a link stored without a name is closed. The kit judges by the link that ``fetch`` gives, not by
what the connector or the scenario says (``docs/work/M05-26.md`` decision 9).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from brain.core.connector_api import Change
from brain.testing.connector_contract_failure import ContractFailure

# The two forms from which ``brain.api.citation_policy`` takes a commit id, in the kit's own words.
_COMMIT: Final = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"
_NAMES_COMMIT: Final = re.compile(
    rf"https?://[^/?#]+/[^/?#]+/[^/?#]+/(?:blob/{_COMMIT}/[^?#]+|commit/{_COMMIT})"
)


def names_commit(link: str) -> bool:
    """``link`` is that of a file at a commit, or of a commit, at a Git host."""
    return _NAMES_COMMIT.fullmatch(link) is not None


class HistoryRule:
    """What the batches read so far have named, over all steps."""

    def __init__(self) -> None:
        self.named: set[str] = set()
        self.unnamed: set[str] = set()  # this step's entries of a named collection without a name

    def step(self) -> None:
        """A new step: what the one before noted is not judged any more."""
        self.unnamed.clear()

    def batch(self, changes: Sequence[Change], histories: Sequence[tuple[str, str]]) -> None:
        found = {collection for collection, _ in histories}
        for change in changes:
            collection = change.collection_id
            if change.kind != "deleted" and collection in self.named and collection not in found:
                self.unnamed.add(change.external_id)
        self.named |= found

    def fetched(self, external_id: str, link: str) -> None:
        """What a ``fetch`` of the step gave for the item."""
        if external_id in self.unnamed and names_commit(link):
            raise ContractFailure(
                "history-named",
                "an item with a link into a history is in a batch that names none for its "
                "collection, which an earlier batch named one for",
            )
