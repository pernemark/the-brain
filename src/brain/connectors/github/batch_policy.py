"""What one ``changes`` batch holds while the pass fills it (``changes_pass``): its changes, the
checkpoint it has reached and its bounds. No I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from brain.connectors.github import repository_policy as repos
from brain.core.connector_api import Change


@dataclass(repr=False)
class Batch:
    checkpoint: str
    max_changes: int
    max_syncs: int
    changes: list[Change] = field(default_factory=list)
    syncs: int = 0
    git: list[int] = field(default_factory=list)  # the indexes of the changes from Git lists
    states: list[int] = field(default_factory=list)  # and of the repository and thread changes
    partial: bool = False  # a repository was denied
    histories: dict[str, str] = field(default_factory=dict, repr=False)  # by collection

    def told(self, repository_id: int, history: str | None) -> None:
        """Tell the core the history of the repository's collection; None tells nothing."""
        if history is not None:
            self.histories[repos.external_id(repository_id)] = history

    def room(self) -> bool:
        return len(self.changes) < self.max_changes

    def sync_room(self) -> bool:
        return self.room() and self.syncs < self.max_syncs

    def report(self, change: Change, checkpoint: str) -> None:
        self.changes.append(change)
        self.checkpoint = checkpoint

    def report_state(self, change: Change, checkpoint: str) -> None:
        self.states.append(len(self.changes))
        self.report(change, checkpoint)

    def report_git(self, change: Change, checkpoint: str) -> None:
        self.git.append(len(self.changes))
        self.report(change, checkpoint)

    def denied(self, repository_id: int) -> None:
        """Withdraw the changes of a denied repository, but no deletion (``changes_pass``)."""
        self.partial = True
        denied = repos.external_id(repository_id)
        self.histories.pop(denied, None)
        kept = [
            index
            for index, change in enumerate(self.changes)
            if change.collection_id != denied or change.kind == "deleted"
        ]
        moved = {old: new for new, old in enumerate(kept)}
        self.changes = [self.changes[index] for index in kept]
        self.git = [moved[index] for index in self.git if index in moved]
        self.states = [moved[index] for index in self.states if index in moved]


def repository_change(described: repos.Described) -> Change:
    """M05-3's repository change with its base key; ``chain_keys`` gives the reported one."""
    return Change(
        kind="added",
        external_id=described.external_id,
        change_key=f"{described.external_id}:{described.revision}",
        path=described.path,
        source_revision=described.revision,
        title=described.label,
        collection_id=described.external_id,
    )
