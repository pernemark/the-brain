"""What the site's answer about a project says (M06-22 decision 1). Pure: no I/O.

Three answers, for ``discover``, ``changes`` and ``fetch`` alike. The id and the key must be the
ones asked, and ``archived``, ``deleted`` (absent is false: the documented example of a live
project has neither), ``style`` and ``projectTypeKey`` must each be a documented word. Then:

- :class:`ProjectInfo`, read: company-managed (``classic``), of type ``software`` or
  ``business``, neither archived nor deleted;
- :class:`NotReadProject`, not read here: archived, deleted, team-managed (``next-gen``), or of
  type ``service_desk`` or ``product_discovery``;
- None, unknown: everything else. Nothing is left out or called gone on such an answer.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.jiracloud.items_policy import numeric_id

READ_TYPES = ("software", "business")
OTHER_TYPES = ("service_desk", "product_discovery")
READ_STYLE = "classic"  # company-managed
OTHER_STYLE = "next-gen"  # team-managed


@dataclass(frozen=True, repr=False)
class ProjectInfo:
    """A project whose content is read."""

    id: str
    key: str
    body: dict[str, object]

    def __repr__(self) -> str:
        return "<ProjectInfo>"


@dataclass(frozen=True, repr=False)
class NotReadProject:
    """A project the site plainly describes as one this connector does not read. It is no
    :class:`ProjectInfo`, so nothing that reads a project's content takes it."""

    id: str
    key: str
    body: dict[str, object]

    def __repr__(self) -> str:
        return "<NotReadProject>"


def checked_project(
    body: object, key: str | None, ident: str | None = None
) -> ProjectInfo | NotReadProject | None:
    """The answer ``body`` gives of the project asked by ``key`` or by ``ident``."""
    if type(body) is not dict:
        return None
    found_id = numeric_id(body.get("id"))
    found_key = body.get("key")
    if found_id is None or (ident is not None and found_id != ident):
        return None
    if type(found_key) is not str or not found_key or (key is not None and found_key != key):
        return None
    kind, style = body.get("projectTypeKey"), body.get("style")
    archived, deleted = body.get("archived", False), body.get("deleted", False)
    if kind not in READ_TYPES + OTHER_TYPES or style not in (READ_STYLE, OTHER_STYLE):
        return None
    if type(archived) is not bool or type(deleted) is not bool:
        return None
    if archived or deleted or style == OTHER_STYLE or kind in OTHER_TYPES:
        return NotReadProject(found_id, found_key, body)
    return ProjectInfo(found_id, found_key, body)
