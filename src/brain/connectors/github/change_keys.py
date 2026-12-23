"""The reported keys of one ``changes`` batch (``docs/work/M05-12.md``,
``docs/work/M05-16.md``): one ``source.known`` read, then the rules of ``pass_policy``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from brain.connectors.github.pass_policy import chained_key, repository_key
from brain.core.connector_api import Change, KnownItem, KnownItems


async def chain_keys(
    known: KnownItems,
    changes: list[Change],
    git: Sequence[int],
    states: Sequence[int] = (),
    entries: dict[str, KnownItem] | None = None,
) -> list[Change]:
    """``changes`` with the key of each change at an index in ``git`` chained and of each at an
    index in ``states`` chosen by ``repository_key``, after one ``lookup`` of their ids (none when
    both are empty), whose answer is added to ``entries``. A second Git change of one id chains to
    the first one's new key; a batch reports a repository or a thread at most once."""
    indexes = sorted({*git, *states})
    if not indexes:
        return changes
    found = await known.lookup(list(dict.fromkeys(changes[index].external_id for index in indexes)))
    if entries is not None:
        entries.update(found)
    last = {external_id: entry.change_key for external_id, entry in found.items()}
    chained = list(changes)
    for index in states:
        change = changes[index]
        entry = found.get(change.external_id)
        key = repository_key(change.change_key, change.source_revision, entry)
        chained[index] = replace(change, change_key=key)
    for index in git:
        change = changes[index]
        key = chained_key(change.change_key, last.get(change.external_id))
        chained[index] = replace(change, change_key=key)
        last[change.external_id] = key
    return chained
