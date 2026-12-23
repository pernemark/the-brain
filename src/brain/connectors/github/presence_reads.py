"""Whether a file item is at the head of its repository's mirror, for ``permissions``
(``docs/work/M05-13.md`` decision 2; the M05-13 amendment of ``docs/work/M05-4.md`` decision 11).

:func:`check_presence` runs inside ``evidence_reads.read_repository``, after the one
``GET /repositories/{id}`` and its owner check and before any listing, on that same record (never
a second read); or, when the evidence is shared, on the record kept with it, at most a minute old
(``docs/work/M05-22.md`` decision 6). It reads only the mirror ``r<id>`` of the id's own
repository, and only with ``open``, ``head``, ``read_path`` and ``tree``: it never syncs, removes
or writes a mirror and never asks for a Git credential.

- The record's :func:`git_target_policy.target` gives the branch; a marker reason
  (``name_unusable``, ``disabled``, ``branch_unusable``) is unknown.
- ``open("r<id>")`` (None: unknown), then ``head(branch)`` (None or a refused branch: unknown).
- A ``file`` id: ``read_path(head, path, max_bytes=1)``. Content, empty included, or
  ``ResponseTooLarge`` is present; None (no entry, or one that is not a regular blob) is absent.
- A ``file-sha256`` id: one ``tree(head)``; present when an entry's raw path has the id's SHA-256
  (``git_path_policy.digest_id`` of the entry equals the id), else absent.

Present returns None and the caller reads the evidence. Absent at a head the mirror holds is
:class:`ItemGone` (fixed text, no chain). Anything that cannot tell is :class:`PermissionUnknown`
(fixed text, raised outside the ``except`` block, so with no chain), never ``ItemGone`` and never
evidence (D5): no mirror, a missing head, a refused branch, any ``MirrorFailed`` (``too_many``
from ``tree`` included) and any ``InvalidValue`` from the store. Every other error propagates.

A branch missing from the mirror is deliberately unknown here and ``ItemGone`` in ``fetch``
(``item_fetch``). ``fetch``'s ``ItemGone`` deletes the asset, which is safe: the next sync or
reconcile lists it again if it is back. A permission answer has to be right about what it
claims, and a missing head says nothing about the file, so it is the unknown of D5; both answers
hide the item.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.git_target_policy import mirror_key, target
from brain.connectors.github.item_ids_policy import ItemId
from brain.core.connector_api import (
    InvalidValue,
    ItemGone,
    Mirror,
    MirrorFailed,
    MirrorStore,
    ResponseTooLarge,
)

ABSENT = "the GitHub file is not at the head of its repository"


@dataclass(frozen=True, repr=False)
class Presence:
    """What :func:`check_presence` needs: the source's mirror store, the parsed ``file`` or
    ``file-sha256`` id and the external id it was parsed from. ``repr`` shows none of them."""

    mirrors: MirrorStore
    item: ItemId
    external_id: str

    def __repr__(self) -> str:
        return "<Presence>"


async def _found(mirror: Mirror, head: str, presence: Presence) -> bool:
    item = presence.item
    if item.form == "file":
        assert item.path is not None  # for the type checker: a file id has a path
        try:
            content = await mirror.read_path(head, item.path, max_bytes=1)
        except ResponseTooLarge:
            return True
        return content is not None
    wanted = presence.external_id
    return any(
        paths.digest_id(item.repository_id, entry.path) == wanted
        for entry in await mirror.tree(head)
    )


async def _present(presence: Presence, branch: str) -> bool | None:
    """True or False when the head of ``branch`` tells, None when it cannot tell."""
    mirror = await presence.mirrors.open(mirror_key(presence.item.repository_id))
    if mirror is None:
        return None
    head = await mirror.head(branch)
    if head is None:
        return None
    return await _found(mirror, head, presence)


async def check_presence(presence: Presence, record: dict[str, object], web_origin: str) -> None:
    """Return when the item is at the head; else raise (module docstring)."""
    if presence.item.form not in ("file", "digest"):
        raise fail.unknown(fail.ITEM_ID)
    found = target(record, presence.item.repository_id, web_origin)
    if isinstance(found, str):
        raise fail.unknown(fail.FILES)
    answer: bool | None = None
    try:
        answer = await _present(presence, found.branch)
    except (MirrorFailed, InvalidValue):
        answer = None
    if answer is None:
        raise fail.unknown(fail.MIRROR)
    if not answer:
        raise ItemGone(ABSENT)
