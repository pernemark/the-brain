"""Thread (issue and pull request) ids, paths, titles, links, revisions and change keys
(``docs/work/M05-8.md`` decision 1, as ``docs/work/M05-25.md`` amends it). Pure: no I/O.

- External id: ``repo/<repository id>/issue/<number>`` or ``repo/<repository id>/pull/<number>``,
  both decimal with no sign and no leading zero, 1 to 2^63 - 1. :func:`parse_external_id` accepts
  exactly these forms; the collection id is the repository's ``repo/<id>``.
- Path: ``<login>/<name>/issues/<number>`` or ``<login>/<name>/pull/<number>`` of a usable
  repository (M05-3 decision 5's rules, ``repository_policy.describe``).
- Title: ``<login>/<name>#<number>: <title>``, the thread's title cleaned
  (``repository_policy.clean``), made one line (:func:`one_line`) and the whole cut to
  ``MAX_TITLE_BYTES`` at a character boundary; ``<login>/<name>#<number>`` when the title is not
  exactly ``str``.
- Canonical link: the web origin plus ``/<login>/<name>/issues/<number>`` or ``.../pull/<number>``.
- Source revision: ``state:`` and the SHA-256 hex digest of the canonical JSON (sorted keys, ASCII,
  no whitespace) of :data:`ISSUE_FIELDS` (and for a pull request :data:`PULL_FIELDS`), missing ones
  as ``null``, and of the digest of the text without its comments (:data:`TEXT`,
  ``thread_view_policy.text_digest``): the text names the repository, and one revision never has two
  texts. Each is in both a listing entry and the object record; ``updated_at`` alone stands for the
  comments.
- Change key: ``<external id>:<revision>``, the base of the reported key, which follows the known
  item (``pass_policy.repository_key``, ``docs/work/M05-17.md`` decision 1).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal

from brain.connectors.github import repository_policy as repos
from brain.connectors.github.principal_ids_policy import valid_id
from brain.core.connector_api import MAX_TITLE_BYTES

Kind = Literal["issue", "pull"]
KINDS: tuple[Kind, ...] = ("issue", "pull")
MAX_NUMBER = 2**63 - 1
_NUMBER = re.compile(r"[1-9][0-9]{0,18}")
_EXTERNAL_ID = re.compile(r"repo/([1-9][0-9]{0,18})/(issue|pull)/([1-9][0-9]{0,18})")
_LINE_BREAKS = re.compile("[\r\n\x85\u2028\u2029]")
ISSUE_FIELDS = ("id", "number", "title", "state", "locked", "updated_at", "closed_at")
PULL_FIELDS = (*ISSUE_FIELDS, "draft", "merged_at")
TEXT = "text"
_WEB_SEGMENT = {"issue": "issues", "pull": "pull"}


@dataclass(frozen=True, repr=False)
class ThreadId:
    """One thread: its kind, its repository id and its number. ``repr`` hides the numbers."""

    kind: Kind
    repository_id: int
    number: int

    def __repr__(self) -> str:
        return f"<ThreadId {self.kind}>"


def number_ok(value: object) -> bool:
    """``value`` is exactly an ``int`` from 1 to 2^63 - 1 (never a ``bool``)."""
    return type(value) is int and 1 <= value <= MAX_NUMBER


def parse_number(value: object) -> int | None:
    """The number of exactly a canonical decimal ``str`` (module docstring), or None."""
    if type(value) is not str or _NUMBER.fullmatch(value) is None:
        return None
    number = int(value)
    return number if number_ok(number) else None


def external_id(kind: Kind, repository_id: int, number: int) -> str:
    if kind not in KINDS or not valid_id(repository_id) or not number_ok(number):
        raise ValueError("not a valid GitHub thread")
    return f"{repos.external_id(repository_id)}/{kind}/{number}"


def parse_external_id(value: object) -> ThreadId | None:
    """The thread ``value`` names (module docstring), or None."""
    if type(value) is not str:
        return None
    found = _EXTERNAL_ID.fullmatch(value)
    if found is None:
        return None
    repository_id, number = int(found.group(1)), int(found.group(3))
    if not valid_id(repository_id) or not number_ok(number):
        return None
    kind: Kind = "issue" if found.group(2) == "issue" else "pull"
    return ThreadId(kind, repository_id, number)


def one_line(value: str) -> str:
    """``value`` cleaned, with CR, LF, U+0085, U+2028 and U+2029 each replaced by a space."""
    return _LINE_BREAKS.sub(" ", repos.clean(value))


def path(full: str, thread: ThreadId) -> str:
    """The path of ``thread`` in the repository ``full`` (``<login>/<name>``)."""
    return f"{full}/{_WEB_SEGMENT[thread.kind]}/{thread.number}"


def link(web_origin: str, full: str, thread: ThreadId) -> str:
    return f"{web_origin}/{path(full, thread)}"


def title(full: str, thread: ThreadId, record: dict[str, object]) -> str:
    head = f"{full}#{thread.number}"
    value = record.get("title")
    text = head if type(value) is not str else f"{head}: {one_line(value)}"
    return repos.cut(text.encode("utf-8"), MAX_TITLE_BYTES).decode("utf-8")


def revision(kind: Kind, record: dict[str, object], text_digest: str) -> str:
    """``state:`` and the digest of the record's revision fields and of ``text_digest``, which
    ``thread_view_policy`` gives (module docstring)."""
    names = PULL_FIELDS if kind == "pull" else ISSUE_FIELDS
    fields = {name: record.get(name) for name in names} | {TEXT: text_digest}
    text = json.dumps(fields, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return "state:" + hashlib.sha256(text.encode("ascii")).hexdigest()


def change_key(thread: ThreadId, state: str) -> str:
    return f"{external_id(thread.kind, thread.repository_id, thread.number)}:{state}"


@dataclass(frozen=True, repr=False)
class ThreadFacts:
    """What one thread record gives a ``DiscoveredItem``, a ``Change`` and a ``FetchedItem``."""

    external_id: str
    collection_id: str
    path: str
    label: str
    link: str
    revision: str
    change_key: str

    def __repr__(self) -> str:
        return "<ThreadFacts>"


def facts(
    full: str, web_origin: str, thread: ThreadId, record: dict[str, object], text_digest: str
) -> ThreadFacts:
    """The ids, path, title, link, revision and key of ``thread`` (module docstring).
    ``text_digest`` is that of ``record`` in the repository ``full``."""
    state = revision(thread.kind, record, text_digest)
    return ThreadFacts(
        external_id=external_id(thread.kind, thread.repository_id, thread.number),
        collection_id=repos.external_id(thread.repository_id),
        path=path(full, thread),
        label=title(full, thread, record),
        link=link(web_origin, full, thread),
        revision=state,
        change_key=change_key(thread, state),
    )
