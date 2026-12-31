"""The rule ``history-named`` of the contract kit (``brain.testing.connector_contract``, M12-106).

A source that named the history of a collection once goes on naming one in every batch that has
entries of that collection that may be fetched, also a batch that goes on from a checkpoint: a link
stored without a name is closed.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.core.connector_api import Change
from brain.testing.connector_contract_failure import ContractFailure


class HistoryRule:
    """What the batches read so far have named, over all steps."""

    def __init__(self) -> None:
        self.named: set[str] = set()

    def batch(self, changes: Sequence[Change], histories: Sequence[tuple[str, str]]) -> None:
        found = {collection for collection, _ in histories}
        for change in changes:
            collection = change.collection_id
            if change.kind != "deleted" and collection in self.named and collection not in found:
                raise ContractFailure(
                    "history-named",
                    "a batch has entries of a collection an earlier batch named a history for, "
                    "and names none",
                )
        self.named |= found
