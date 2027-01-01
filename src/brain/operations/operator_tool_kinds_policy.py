"""The tools of an operator by their kind, the exceptions, and the form of a line of the table
(``docs/work/M13-15.md`` decision 7). Pure, no I/O.

``operator_tools_policy`` holds the lines themselves and gives these names on. Like that module this
one names commands and reaches nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

READ: Final = "read"  # answered at once
DIRECT: Final = "direct"  # carried out at once
PERSON: Final = "person"  # stored as a request that a person confirms in the console

KINDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "list_sources": READ,
        "get_source": READ,
        "get_metrics": READ,
        "check_source": READ,
        "list_gaps": READ,
        "list_collections": READ,
        "get_collection": READ,
        "get_operator": READ,
        "check_database_roles": READ,
        "list_stalls": READ,
        "list_requests": READ,
        "get_request": READ,
        "list_service_identities": READ,
        "get_service_identity": READ,
        "add_source": DIRECT,
        "edit_source": DIRECT,
        "disable_source": DIRECT,
        "sync_source": DIRECT,
        "unapprove_source": DIRECT,
        "test_source": DIRECT,
        "withdraw_request": DIRECT,
        "reindex_source": DIRECT,
        "check_index": DIRECT,
        "count_purge": DIRECT,
        "count_revisions": DIRECT,
        "check_content_store": DIRECT,
        "ensure_bucket": DIRECT,
        "disable_service_identity": DIRECT,
        "set_identity_sources": DIRECT,
        "set_identity_principals": DIRECT,
        "set_up_source": PERSON,
        "remove_source": PERSON,
        "retire_collection": PERSON,
        "reinstate_collection": PERSON,
        "change_operator": PERSON,
        "change_service_identity": PERSON,
        "rebuild_index": PERSON,
        "purge": PERSON,
        "repair_content_store": PERSON,
        "remove_revisions": PERSON,
    }
)

EXCEPTIONS: Final[Mapping[int, str]] = MappingProxyType(
    {
        1: "The click that confirms and the text of a credential protect against a client that "
        "obeys hostile text.",
        2: "Nobody could undo the disabling of the identity with which one confirms.",
        3: "It needs the password of the owner of all tables, and runs with each installation.",
        4: "It reads a test set and writes a report on the machine of whoever compares models.",
        5: "The endpoint is in one of these processes; the deployment starts and stops them.",
        6: "Backup and restore: what is saved is as sensitive as a backup, and the rest runs "
        "while the platform stands still, this endpoint too.",
    }
)


@dataclass(frozen=True)
class Use:
    """A tool that does it, with its arguments.
    ``by_request``, in the line of a route or an action: the tool stores a request for it and never
    calls that route, which stays closed to tools also when the tool is there. Every tool of the
    kind ``person`` works so, and a ``direct`` one can (``test_source``)."""

    tool: str
    arguments: tuple[str, ...] = ()
    by_request: bool = False


@dataclass(frozen=True)
class Line:
    """``exception`` beside ``uses`` is for one case of what the tools do."""

    uses: tuple[Use, ...] = ()
    exception: int | None = None
    no_action: bool = False
