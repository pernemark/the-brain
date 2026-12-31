"""Jira Cloud projects, issues and comments as items: ids, paths, titles, content and keys.

A result whose id is malformed is :class:`Skip` (``discover`` records it ``skipped``; ``changes``
leaves it out). An issue of another project, or an archived one, is None (left out). Content is
built by :mod:`content_policy` from the item's own allow-listed fields only.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.jiracloud.content_policy import (
    comment_content,
    issue_content,
    project_content,
)
from brain.connectors.jiracloud.errors import JiraCloudError
from brain.connectors.jiracloud.items_policy import (
    change_key,
    clean_title,
    collection_id,
    comment_path,
    comment_ref,
    invalid_ref,
    issue_path,
    numeric_id,
    project_path,
    project_ref,
    revision,
)
from brain.connectors.jiracloud.project_policy import ProjectInfo

INVALID_ID = "invalid_id"
INVALID_KEY = "invalid_key"


@dataclass(frozen=True, repr=False)
class Built:
    """One item as the connector sends it."""

    external_id: str
    path: str
    title: str
    content: bytes
    collection_id: str
    updated: object
    issue_key: str
    ident: str

    @property
    def revision(self) -> str:
        return revision(self.content)

    @property
    def change_key(self) -> str | None:
        return change_key(self.external_id, self.updated, self.content)

    def __repr__(self) -> str:
        return "<Built>"


@dataclass(frozen=True, repr=False)
class Skip:
    """A result that is never sent: its digest id, path and reason code."""

    external_id: str
    path: str
    reason: str
    collection_id: str

    def __repr__(self) -> str:
        return f"<Skip {self.reason}>"


def _dict(value: object) -> dict[str, object]:
    return value if type(value) is dict else {}


def project_title(key: str, body: dict[str, object]) -> str:
    name = body.get("name")
    return clean_title(f"{key} {name}" if type(name) is str else key)


def project_item(project: ProjectInfo) -> Built:
    return Built(
        project_ref(project.id),
        project_path(project.key),
        project_title(project.key, project.body),
        project_content(project.body),
        collection_id(project.key),
        None,
        "",
        project.id,
    )


def issue_project_id(result: dict[str, object]) -> str | None:
    """The numeric ``fields.project.id`` of a search result or issue, else None."""
    return numeric_id(_dict(_dict(result.get("fields")).get("project")).get("id"))


def issue_item(project: ProjectInfo, result: dict[str, object]) -> Built | Skip | None:
    """The issue item of ``result`` in ``project`` (see the module docstring)."""
    fields = _dict(result.get("fields"))
    archived = fields.get("archived", False)
    if type(archived) is not bool:
        raise JiraCloudError("malformed")
    if issue_project_id(result) != project.id or archived:
        return None
    collection = collection_id(project.key)
    ident = numeric_id(result.get("id"))
    if ident is None:
        ext, path = invalid_ref(project.key, "issue", repr(result.get("id")))
        return Skip(ext, path, INVALID_ID, collection)
    key = result.get("key")
    if type(key) is not str or not key or "\x00" in key:
        ext, path = invalid_ref(project.key, "issue-key", ident)
        return Skip(ext, path, INVALID_KEY, collection)
    summary = fields.get("summary")
    title = clean_title(f"{key} {summary}" if type(summary) is str else key)
    return Built(
        ident,
        issue_path(project.key, key),
        title,
        issue_content(key, fields),
        collection,
        fields.get("updated"),
        key,
        ident,
    )


def comment_item(project: ProjectInfo, issue: Built, comment: object) -> Built | Skip:
    """The comment item of ``comment``, read from ``issue``'s own comment resource."""
    body = _dict(comment)
    ident = numeric_id(body.get("id"))
    collection = issue.collection_id
    if ident is None:
        raw = f"{issue.ident}/{body.get('id')!r}"
        ext, path = invalid_ref(project.key, "comment", raw)
        return Skip(ext, path, INVALID_ID, collection)
    return Built(
        comment_ref(ident),
        comment_path(project.key, issue.issue_key, ident),
        clean_title(f"{issue.issue_key} comment {ident}"),
        comment_content(body),
        collection,
        body.get("updated"),
        issue.issue_key,
        ident,
    )
