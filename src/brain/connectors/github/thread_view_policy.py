"""The text view of an issue or a pull request (``docs/work/M05-8.md`` decision 5, as
``docs/work/M05-25.md`` amends it). Pure: no I/O.

``text/plain`` UTF-8::

    Issue #<number>: <title>            (or: Pull request #<number>: <title>)
    Repository: <login>/<name>
    State: <state>
    Merged: yes|no                      (pull requests only: merged_at is a str)
    Draft: yes|no                       (pull requests only, when draft is exactly bool)
    Author: <user.login>
    Labels: <name>, <name>              (when at least one label name is exactly str)

    <body>

    Comment by <user.login> at <created_at>:
    <body>

One comment block per comment in listing order, each after a blank line. A value that is not
exactly ``str`` (or ``bool`` where named) is left out with its line; a comment whose ``user`` is
not an object gives ``Comment at <created_at>:``. Every value is cleaned
(``repository_policy.clean``); the single-line fields (title, state, logins, label names, times)
also have CR, LF, U+0085, U+2028 and U+2029 replaced by a space. The labels are sorted by name: a
listing and the thread's own record are not promised to have them in one order. The bytes are cut at
a character boundary. The text is data: nothing in it is followed.

:func:`text_digest` is what the source revision states of the text (``thread_policy``): all of it
from the record and the repository's name, without a comment, which no listing has, and without the
cut.
"""

from __future__ import annotations

import hashlib

from brain.connectors.github import repository_policy as repos
from brain.connectors.github.thread_policy import ThreadId, one_line

MEDIA_TYPE = "text/plain; charset=utf-8"


def _text(value: object) -> str | None:
    return one_line(value) if type(value) is str else None


def _login(record: dict[str, object]) -> str | None:
    user = record.get("user")
    return _text(user.get("login")) if type(user) is dict else None


def _labels(record: dict[str, object]) -> list[str]:
    labels = record.get("labels")
    if type(labels) is not list:
        return []
    names = (label.get("name") for label in labels if type(label) is dict)
    return sorted(one_line(name) for name in names if type(name) is str)


def _head(thread: ThreadId, record: dict[str, object], full: str) -> list[str]:
    kind = "Pull request" if thread.kind == "pull" else "Issue"
    title = _text(record.get("title"))
    lines = [f"{kind} #{thread.number}" + ("" if title is None else f": {title}")]
    lines.append(f"Repository: {full}")
    state = _text(record.get("state"))
    if state is not None:
        lines.append(f"State: {state}")
    if thread.kind == "pull":
        lines.append(f"Merged: {'yes' if type(record.get('merged_at')) is str else 'no'}")
        draft = record.get("draft")
        if type(draft) is bool:
            lines.append(f"Draft: {'yes' if draft else 'no'}")
    author = _login(record)
    if author is not None:
        lines.append(f"Author: {author}")
    labels = _labels(record)
    if labels:
        lines.append(f"Labels: {', '.join(labels)}")
    return lines


def _comment(comment: dict[str, object]) -> list[str]:
    header = "Comment"
    author = _login(comment)
    if author is not None:
        header += f" by {author}"
    created = _text(comment.get("created_at"))
    if created is not None:
        header += f" at {created}"
    lines = ["", header + ":"]
    body = comment.get("body")
    if type(body) is str:
        lines.append(repos.clean(body))
    return lines


def _record_lines(thread: ThreadId, record: dict[str, object], full: str) -> list[str]:
    """The text without the comments: all that a listing entry and the record both give."""
    lines = _head(thread, record, full)
    lines.append("")
    body = record.get("body")
    if type(body) is str:
        lines.append(repos.clean(body))
    return lines


def text_digest(thread: ThreadId, record: dict[str, object], full: str) -> str:
    """The SHA-256 hex digest of the text without the comments, uncut (module docstring)."""
    text = "\n".join(_record_lines(thread, record, full))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def view(
    thread: ThreadId,
    record: dict[str, object],
    full: str,
    comments: list[dict[str, object]],
    limit: int,
) -> bytes:
    """The view of ``thread`` (module docstring), at most ``limit`` bytes of UTF-8."""
    lines = _record_lines(thread, record, full)
    for comment in comments:
        lines += _comment(comment)
    return repos.cut("\n".join(lines).encode("utf-8"), limit)
