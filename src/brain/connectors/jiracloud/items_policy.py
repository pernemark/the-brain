"""Ids, paths, revisions, change keys, links and JQL of Jira items (M06-6 decisions 4 to 6). Pure.

- **External ids:** a project is ``project:<id>``, an issue its numeric id, a comment
  ``comment:<id>``. Every id taken from a response is checked with ``re.fullmatch`` and
  ``re.ASCII`` against ``[0-9]{1,19}`` on an exact ``str`` (:func:`numeric_id`). A result whose id
  does not match is never sent: ``discover`` records it ``skipped`` under :func:`invalid_ref`.
- **Paths:** ``<project key>/<issue key>/comment-<id>``, each segment escaped by
  :func:`segment` (form A of the package's escape, with ``\\`` also escaped and a segment of only
  dots or spaces getting its first character escaped, else form B); :func:`unsegment` reverses it.
- **Collection ids:** the project key under form B.
- **Revisions:** ``sha256:<hex>`` of the content bytes. **Change keys:**
  ``<external id>:<updated>:<first 16 hex of the digest>``, ``updated`` checked as text.
- **Links:** built from the configured base URL only, never from a response's ``self``.
- **JQL:** only checked project ids, written back as decimal digits, and dates the connector
  formats, each a double-quoted JQL string with ``\\`` and ``"`` escaped.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime

from brain.connectors.jiracloud.principal_policy import escape_a, escape_b
from brain.core.connector_api import MAX_TITLE_BYTES, InvalidValue, ItemRef

NUMERIC = re.compile(r"[0-9]{1,19}", re.ASCII)
UPDATED = re.compile(r"[0-9T:.+\-Z]{1,40}", re.ASCII)
PROJECT_PREFIX = "project:"
COMMENT_PREFIX = "comment:"
INVALID_PREFIX = "invalid:"
COMMENT_SEGMENT = "comment-"
_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_PERCENT = re.compile(rb"%([0-9A-Fa-f]{2})")


def numeric_id(value: object) -> str | None:
    """``value`` when it is exactly a ``str`` of 1 to 19 ASCII digits, else None."""
    if type(value) is not str or NUMERIC.fullmatch(value) is None:
        return None
    return value


def _contract_ok(path: str) -> bool:
    try:
        ItemRef("x", path)
    except InvalidValue:
        return False
    return True


def segment(text: str) -> str:
    """One path segment for the non-empty ``text`` (reversible with :func:`unsegment`); an
    empty ``text`` raises ValueError (callers check keys first)."""
    if type(text) is not str or not text:
        raise ValueError("a path segment needs text")
    escaped = escape_a(text).replace("\\", "%5C")
    if set(escaped) == {"."} or set(escaped) == {" "}:
        escaped = f"%{ord(escaped[0]):02X}" + escaped[1:]
    if _contract_ok(escaped):
        return escaped
    fallback = escape_b(text)
    if set(fallback) == {"."}:
        fallback = "%2E" + fallback[1:]
    return fallback


def unsegment(text: str) -> str:
    """The text of one escaped segment; raise ValueError when it is not one."""
    raw = text.encode("utf-8", "surrogatepass")
    return _PERCENT.sub(lambda m: bytes([int(m[1], 16)]), raw).decode("utf-8", "surrogatepass")


def collection_id(project_key: str) -> str:
    return escape_b(project_key)


def project_ref(project_id: str) -> str:
    return PROJECT_PREFIX + project_id


def comment_ref(comment_id: str) -> str:
    return COMMENT_PREFIX + comment_id


def project_path(project_key: str) -> str:
    return segment(project_key)


def issue_path(project_key: str, issue_key: str) -> str:
    return f"{segment(project_key)}/{segment(issue_key)}"


def comment_path(project_key: str, issue_key: str, comment_id: str) -> str:
    return f"{issue_path(project_key, issue_key)}/{COMMENT_SEGMENT}{comment_id}"


def invalid_ref(project_key: str, kind: str, raw: str) -> tuple[str, str]:
    """The external id and path of a result whose id is malformed: a digest of its raw id text,
    so it is never sent as it is and two raw ids never share one."""
    digest = hashlib.sha256(f"{kind}\x00{raw}".encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return f"{INVALID_PREFIX}{kind}:{digest}", f"{segment(project_key)}/{kind}-invalid-{digest}"


def revision(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def change_key(external_id: str, updated: object, content: bytes) -> str | None:
    """The change key, or None when ``updated`` is not text of the allowed form."""
    if type(updated) is not str or UPDATED.fullmatch(updated) is None:
        return None
    return f"{external_id}:{updated}:{hashlib.sha256(content).hexdigest()[:16]}"


def clean_text(text: str) -> str:
    """``text`` without NUL and lone surrogates ("Connector items" rule 18)."""
    return "".join(c for c in text if c != "\x00" and not 0xD800 <= ord(c) <= 0xDFFF)


def clean_title(text: str) -> str:
    """A title: cleaned, then cut to ``MAX_TITLE_BYTES`` at a character boundary."""
    cleaned = clean_text(text)
    data = cleaned.encode("utf-8")
    if len(data) <= MAX_TITLE_BYTES:
        return cleaned
    return data[:MAX_TITLE_BYTES].decode("utf-8", "ignore")


def encoded(value: str) -> str:
    """``value`` percent-encoded as a whole, nothing left safe."""
    raw = value.encode("utf-8", "surrogatepass")
    return "".join(chr(b) if b in _UNRESERVED else f"%{b:02X}" for b in raw)


def requestable(value: str) -> bool:
    """A value may be put into a request: never empty, ``.`` or ``..``."""
    return type(value) is str and value not in ("", ".", "..")


def project_url(base_url: str, project_key: str) -> str:
    return f"{base_url}/browse/{encoded(project_key)}"


def issue_url(base_url: str, issue_key: str) -> str:
    return f"{base_url}/browse/{encoded(issue_key)}"


def comment_url(base_url: str, issue_key: str, comment_id: str) -> str:
    return f"{issue_url(base_url, issue_key)}?focusedCommentId={encoded(comment_id)}"


def jql_string(value: str) -> str:
    """A double-quoted JQL string with ``\\`` and ``"`` escaped by a backslash."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def jql_id(project_id: str) -> str:
    """A checked project id written back as decimal digits; raise ValueError otherwise."""
    if numeric_id(project_id) is None:
        raise ValueError("a project id is not numeric")
    return str(int(project_id))


def jql_date(moment: datetime) -> str:
    """``yyyy-MM-dd HH:mm`` in UTC, as a JQL date value."""
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


def discover_jql(project_id: str) -> str:
    return f"project = {jql_id(project_id)} ORDER BY created ASC, key ASC"


def changes_jql(project_ids: tuple[str, ...], since: str | None) -> str:
    ids = ", ".join(jql_id(i) for i in project_ids)
    clause = f"project in ({ids})"
    if since is not None:
        clause += f" AND updated >= {jql_string(since)}"
    return clause + " ORDER BY updated ASC, key ASC"


def parse_ref(external_id: str, path: str | None) -> tuple[str, str, str | None] | None:
    """``(kind, id, issue key)`` of one of this connector's refs, else None.

    A comment's external id holds no issue: its issue key is the second segment of its own path
    ``<project key>/<issue key>/comment-<id>``. The comment is read only through that issue's
    comment resource, which answers 404 for a comment of another issue, so a wrong or stale path
    never binds a comment to another issue's evidence.
    """
    if type(external_id) is not str:
        return None
    if external_id.startswith(PROJECT_PREFIX):
        ident = numeric_id(external_id[len(PROJECT_PREFIX) :])
        return None if ident is None else ("project", ident, None)
    if external_id.startswith(COMMENT_PREFIX):
        ident = numeric_id(external_id[len(COMMENT_PREFIX) :])
        parts = path.split("/") if type(path) is str else []
        if ident is None or len(parts) != 3 or parts[2] != COMMENT_SEGMENT + ident:
            return None
        try:
            issue_key = unsegment(parts[1])
        except ValueError:
            return None
        return ("comment", ident, issue_key) if requestable(issue_key) else None
    ident = numeric_id(external_id)
    return None if ident is None else ("issue", ident, None)
