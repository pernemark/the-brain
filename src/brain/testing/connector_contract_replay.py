"""Change reading and the replay rules of the contract kit (``brain.testing.connector_contract``).

Paging helpers that read ``changes`` on a fresh connector with the kit's type and text checks, and
the rules that replay a step's starting checkpoint after all steps: ``replay-earlier`` for a
history-keeping source, ``replay-present`` for a snapshot source (``Scenario.snapshot``).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from brain.core.connector_api import Change, Checkpoint, Connector, Source
from brain.testing import connector_contract_values as values
from brain.testing.connector_contract_failure import ContractFailure
from brain.testing.connector_contract_links import HistoryRule

MAX_PAGES = 1000


def signature(changes: Sequence[Change]) -> list[tuple[str, str, str | None, str | None]]:
    return [(c.kind, c.external_id, c.path, c.source_revision) for c in changes]


async def changes_page(
    make_connector: Callable[[], Connector],
    source: Source,
    checkpoint: Checkpoint | None,
    named: frozenset[str],
    histories: HistoryRule | None = None,
) -> tuple[tuple[Change, ...], Checkpoint, bool]:
    """One ``changes`` call on a fresh connector, its result checked for exact types and text
    first."""
    try:
        batch = await make_connector().changes(source, checkpoint)
    except Exception:
        raise ContractFailure("changes", "changes raised an exception") from None
    changes, next_checkpoint, complete = values.change_batch(batch)
    values.batch_text(changes, next_checkpoint, named)
    if histories is not None:
        histories.batch(changes, values.histories(batch))
    return changes, next_checkpoint, complete


async def read_all(
    make_connector: Callable[[], Connector],
    source: Source,
    checkpoint: Checkpoint | None,
    named: frozenset[str],
) -> list[Change]:
    """Every change since ``checkpoint``, without the per-page replay."""
    found: list[Change] = []
    for _ in range(MAX_PAGES):
        changes, next_checkpoint, complete = await changes_page(
            make_connector, source, checkpoint, named
        )
        found.extend(changes)
        if complete:
            return found
        checkpoint = next_checkpoint
    raise ContractFailure("changes-progress", f"no complete batch in {MAX_PAGES} pages")


async def check_replay_earlier(
    make_connector: Callable[[], Connector],
    source: Source,
    history: Sequence[tuple[Checkpoint | None, list[Change]]],
    named: frozenset[str],
) -> None:
    for start, changes in history:
        replayed = (await read_all(make_connector, source, start, named))[: len(changes)]
        if signature(replayed) != signature(changes) or [c.change_key for c in replayed] != [
            c.change_key for c in changes
        ]:
            raise ContractFailure(
                "replay-earlier", "an earlier checkpoint replayed after later events differs"
            )


def _final_state(history: Sequence[tuple[Checkpoint | None, list[Change]]]) -> dict[str, Change]:
    """Each reported id with its last reported change: its final kind and, unless ``deleted``,
    its final revision."""
    final: dict[str, Change] = {}
    for _, changes in history:
        for change in changes:
            final[change.external_id] = change
    return final


def _present_fault(change: Change, final: dict[str, Change]) -> str | None:
    """What is wrong with one replayed change against the final state, as fixed text."""
    last = final.get(change.external_id)
    if last is None:
        return "an earlier checkpoint replayed an item no step reported"
    if change.kind == "deleted":
        return None  # a deletion is allowed for any item the steps reported
    if last.kind == "deleted":
        return "an earlier checkpoint replayed an item deleted later as present"
    if change.source_revision != last.source_revision:
        return "an earlier checkpoint replayed an older revision as present"
    return None


async def check_replay_present(
    make_connector: Callable[[], Connector],
    source: Source,
    history: Sequence[tuple[Checkpoint | None, list[Change]]],
    named: frozenset[str],
) -> None:
    """``replay-present`` (a snapshot source): a replay shows only the present state, and the same
    checkpoint read twice gives the same changes."""
    final = _final_state(history)
    for start, _ in history:
        first = await read_all(make_connector, source, start, named)
        for change in first:
            fault = _present_fault(change, final)
            if fault is not None:
                raise ContractFailure("replay-present", fault)
        second = await read_all(make_connector, source, start, named)
        if signature(first) != signature(second) or [c.change_key for c in first] != [
            c.change_key for c in second
        ]:
            raise ContractFailure(
                "replay-present", "an earlier checkpoint read twice gave other changes"
            )
