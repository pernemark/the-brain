"""The second read of an item's permissions (``docs/work/M12-104.md`` decisions 1 to 5).

A connector can put evidence together from several requests, and then name somebody who never had
all of the rights at once. So a read that does not say ``at_one_moment`` is made twice where it
would let somebody in (``brain.core.content_confirm`` says where, and asks its question after), and
:func:`agreed` makes one read of the two: whom both name, with the ``read_at`` of the second. A
withdrawal that either shows is in it. A second read that is ``unknown`` or ``error`` is what
counts, as it is. A second read that is not younger than the first is a kept answer and none.

:func:`agreed` is pure and decides nothing about who may see content: it only narrows names.
"""

from __future__ import annotations

from dataclasses import replace

from brain.core.item_reads import KNOWN, Read
from brain.core.principals import PUBLIC, in_both


def agreed(first: Read, second: Read) -> Read | None:
    """The read that the two known-or-not reads make; None where ``second`` is a kept answer: its
    ``read_at`` is not after the end of ``first`` (``first.now``, the platform's clock)."""
    if second.status != KNOWN:
        return second
    assert second.read_at is not None
    if second.read_at <= first.now:
        return None
    both = in_both(first.principals, second.principals)
    return replace(
        second,
        principals=tuple(sorted(both)),
        at_one_moment=True,  # proved: it is not to be read again
        # with ``public`` in both, everybody is, also whom only one of the two names beside it
        left_out=PUBLIC not in both
        and not (set(first.principals) <= both and set(second.principals) <= both),
    )
