"""The id forms of the GitHub connector's items and their dispatch (``docs/work/M05-4.md``
decision 11). Pure: no I/O.

:func:`parse` reads an external id into exactly one form, or None:

- ``repo/<id>`` (M05-3's repository item);
- ``repo/<id>/file/<E>``: ``E`` canonical under ``git_path_policy.escape`` and its decoded path
  usable (no empty, ``.`` or ``..`` segment, no NUL);
- ``repo/<id>/file-sha256/<64 lower hex>``;
- ``repo/<id>/commit/<40 or 64 lower hex>``;
- ``repo/<id>/tree``;
- ``repo/<id>/issue/<n>`` and ``repo/<id>/pull/<n>`` (M05-8's threads, ``thread_policy``'s
  number rule): these go only to ``thread_reads.thread_permissions`` and its bound fetch, never to
  ``repository_permissions`` directly (the thread is bound to its repository first).

``<id>`` is decimal with no sign and no leading zero, from 1 to 2^63 - 1. An id over
``MAX_KEY_BYTES`` or of any other form is None: ``permissions`` answers unknown and ``fetch``
``ItemGone``, before any request or store call. Every known form names exactly one repository id,
the one in its first segment, and that id alone chooses the evidence (``repository_permissions``,
after the binding for a thread) and the mirror (``r<id>``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from brain.connectors.github import git_path_policy as paths
from brain.connectors.github import thread_policy as threads
from brain.connectors.github.principal_ids_policy import valid_id
from brain.core.connector_api import MAX_KEY_BYTES

Form = Literal["repo", "file", "digest", "commit", "tree", "issue", "pull"]
_HEAD = re.compile(r"repo/([1-9][0-9]{0,18})((?:/[^/]*)*)", re.DOTALL)
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, repr=False)
class ItemId:
    """One parsed id: its form, its repository id, and the path (``file``), SHA (``commit``) or
    number (``issue``, ``pull``)."""

    form: Form
    repository_id: int
    path: bytes | None = None
    sha: str | None = None
    number: int = 0

    def __repr__(self) -> str:
        return f"<ItemId {self.form}>"


def _rest(repository_id: int, rest: str) -> ItemId | None:
    if rest == "":
        return ItemId("repo", repository_id)
    if rest == "/tree":
        return ItemId("tree", repository_id)
    kind, slash, value = rest[1:].partition("/")
    if not slash:
        return None
    if kind == "commit":
        return ItemId("commit", repository_id, sha=value) if paths.sha_ok(value) else None
    if kind == "issue" or kind == "pull":
        number = threads.parse_number(value)
        form: Form = "issue" if kind == "issue" else "pull"
        return None if number is None else ItemId(form, repository_id, number=number)
    if kind == "file-sha256":
        return ItemId("digest", repository_id) if _DIGEST.fullmatch(value) is not None else None
    if kind == "file":
        path = paths.canonical_path(value)
        return None if path is None else ItemId("file", repository_id, path=path)
    return None


def parse(value: object) -> ItemId | None:
    """The form of ``value`` (module docstring), or None."""
    if type(value) is not str or not value.isascii() or len(value) > MAX_KEY_BYTES:
        return None
    found = _HEAD.fullmatch(value)
    if found is None:
        return None
    repository_id = int(found.group(1))
    if not valid_id(repository_id):
        return None
    return _rest(repository_id, found.group(2))
