"""A group of files whose directory facts a backend may read once (``docs/work/M04-25.md``
decisions 1, 4, 5 and 6; ``docs/work/M12-71.md``).

:func:`run` handles one group: at most :data:`SIZE` visits of a walk (of ``changes`` or of
``discover``) or known items of the sweep.
``attempt`` must start from the state before the group and leave no trace but its result, because
the result counts only when the backend confirms the group. Otherwise it is dropped whole and
``attempt`` runs once more outside any group, where every ``access``, ``stat_path`` and
``read_file`` checks its directories again as it does for a single item. A failure at the
confirmation fails the call. A group is also what ``permissions_of`` is asked for in one call
(``permission_group``, ``docs/work/M12-73.md``): the core asks for at most ``MAX_EVIDENCE_GROUP``
files, which is :data:`SIZE`; and what ``still_gives`` reads a call's files in (``still``,
``docs/work/M12-105.md``), and ``permissions`` its one file. :func:`run_confirmed` also says whether
the result is the confirmed one, which the evidence of a permissions call needs.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from brain.connectors.files.backend import BackendFailure, ShareBackend
from brain.connectors.files.errors import ListingFailed

SIZE = 250


async def run[T](backend: ShareBackend, attempt: Callable[[], Awaitable[T]]) -> T:
    result, _ = await run_confirmed(backend, attempt)
    return result


async def run_confirmed[T](
    backend: ShareBackend, attempt: Callable[[], Awaitable[T]]
) -> tuple[T, bool]:
    """:func:`run`, and whether the result is that of the try the backend confirmed (``False``:
    of the second try, which nothing confirms)."""
    await backend.begin_group()
    try:
        result = await attempt()
    except BaseException:
        await backend.end_group(confirm=False)
        raise
    failed = confirmed = False
    try:
        confirmed = await backend.end_group()
    except BackendFailure:
        failed = True
    if failed:
        raise ListingFailed
    if confirmed:
        return result, True
    del result  # what the first try gave is gone before the second begins
    return await attempt(), False
