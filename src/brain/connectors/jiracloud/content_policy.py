"""The content of Jira items, built from an allow-list of the item's own fields (decision 10).

Pure: no I/O. Content is UTF-8 text (``text/plain; charset=utf-8``) made of sections. A section
is a fixed English label at column 0 ending with ``:``, then the value's lines, each indented by
two spaces. Every line break that ``str.splitlines`` recognises (``\\r\\n``, ``\\r``, ``\\v``,
``\\f``, ``\\x1c`` to ``\\x1e``, ``\\x85``, U+2028 and U+2029) is first written as ``\\n``, so text
inside a value can never open a section, whichever splitter a later reader uses. Single-line
values (names, labels, link types) have every line break replaced by a space. NUL and lone
surrogates are dropped (rule 18).

**Issue:** key, summary, type, status, priority, resolution, labels, components and fix versions
(names), created, updated, due date, description (as given), reporter and assignee by account id
only, the parent's and subtasks' numeric ids, and links as ``<direction> <target id> <type>``,
the target's numeric id only. **Never** another issue's key, summary or status, an embedded
comment, attachment or worklog list, watches, a custom field, ``renderedFields``, a display name or
an e-mail address. **Project:** key, name, description. **Comment:** author account id and body.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.connectors.jiracloud.items_policy import clean_text, numeric_id

MEDIA_TYPE = "text/plain; charset=utf-8"
Section = tuple[str, tuple[str, ...]]


def lines(value: str) -> tuple[str, ...]:
    """The lines of a multi-line value, split on every break ``str.splitlines`` knows."""
    return tuple(clean_text(value).splitlines())


def one_line(value: str) -> str:
    """A single-line value: every line break becomes a space."""
    return " ".join(clean_text(value).splitlines())


def render(sections: Sequence[Section]) -> bytes:
    out: list[str] = []
    for label, values in sections:
        out.append(f"{label}:")
        out.extend(f"  {line}" for line in values)
    return ("\n".join(out) + "\n").encode("utf-8")


def _text(value: object) -> str | None:
    return value if type(value) is str else None


def _name(value: object) -> str | None:
    """The ``name`` of an object such as ``status`` or ``issuetype``."""
    return _text(value.get("name")) if type(value) is dict else None


def _account(value: object) -> str | None:
    """A user's ``accountId`` only, never a display name or e-mail address."""
    return _text(value.get("accountId")) if type(value) is dict else None


def _single(label: str, value: str | None) -> Section:
    return (label, () if value is None else (one_line(value),))


def _multi(label: str, value: str | None) -> Section:
    return (label, () if value is None else lines(value))


def _names(label: str, value: object) -> Section:
    found = [_name(item) for item in value] if type(value) is list else []
    return (label, tuple(one_line(name) for name in found if name is not None))


def _labels(value: object) -> Section:
    found = list(value) if type(value) is list else []
    return ("Labels", tuple(one_line(item) for item in found if type(item) is str))


def _links(value: object) -> Section:
    entries: list[str] = []
    for link in value if type(value) is list else []:
        if type(link) is not dict:
            continue
        kind = _name(link.get("type"))
        for direction, field in (("outward", "outwardIssue"), ("inward", "inwardIssue")):
            target = link.get(field)
            ident = numeric_id(target.get("id")) if type(target) is dict else None
            if ident is not None:
                entries.append(f"{direction} {ident} {one_line(kind or '')}".rstrip())
    return ("Links", tuple(entries))


def _ids(label: str, value: object) -> Section:
    items = value if type(value) is list else [value]
    found = [numeric_id(item.get("id")) if type(item) is dict else None for item in items]
    return (label, tuple(ident for ident in found if ident is not None))


def issue_content(issue_key: str, fields: dict[str, object]) -> bytes:
    return render(
        (
            _single("Key", issue_key),
            _single("Summary", _text(fields.get("summary"))),
            _single("Type", _name(fields.get("issuetype"))),
            _single("Status", _name(fields.get("status"))),
            _single("Priority", _name(fields.get("priority"))),
            _single("Resolution", _name(fields.get("resolution"))),
            _labels(fields.get("labels")),
            _names("Components", fields.get("components")),
            _names("Fix versions", fields.get("fixVersions")),
            _single("Created", _text(fields.get("created"))),
            _single("Updated", _text(fields.get("updated"))),
            _single("Due", _text(fields.get("duedate"))),
            _single("Reporter", _account(fields.get("reporter"))),
            _single("Assignee", _account(fields.get("assignee"))),
            _ids("Parent", fields.get("parent")),
            _ids("Subtasks", fields.get("subtasks")),
            _links(fields.get("issuelinks")),
            _multi("Description", _text(fields.get("description"))),
        )
    )


def project_content(project: dict[str, object]) -> bytes:
    return render(
        (
            _single("Key", _text(project.get("key"))),
            _single("Name", _text(project.get("name"))),
            _multi("Description", _text(project.get("description"))),
        )
    )


def comment_content(comment: dict[str, object]) -> bytes:
    return render(
        (
            _single("Author", _account(comment.get("author"))),
            _single("Created", _text(comment.get("created"))),
            _single("Updated", _text(comment.get("updated"))),
            _multi("Body", _text(comment.get("body"))),
        )
    )
