"""The fixed messages of the GitHub permission mapping, and the one way it fails (spec D5).

Every failure of the mapping is :class:`PermissionUnknown` with one of :data:`MESSAGES`. A message
is fixed text: it never carries a host, an id, a login, a field value or any other payload text,
because ``CheckedConnector`` passes a ``ConnectorError``'s message through unchanged ("Connector
items" rule 7). The mapping raises outside any ``except`` block, so no exception is chained to
one that could hold a payload value.
"""

from __future__ import annotations

from brain.core.connector_api import PermissionUnknown

HOST = "the configured GitHub host is not a canonical host name"
ID = "a GitHub account, team, organisation or repository id is not valid"
FLAG = "a GitHub mapping flag is not exactly a bool"
REPOSITORY = "the GitHub repository record is not readable"
OTHER_REPOSITORY = "the GitHub repository record belongs to another repository"
VISIBILITY = "the GitHub repository visibility is unknown or inconsistent"
OWNER = "the GitHub repository owner is of an unknown type"
LISTING = "a GitHub listing the repository needs is missing, incomplete or not readable"
LISTING_SIZE = "a GitHub listing holds too many entries"
COLLABORATOR = "a GitHub collaborator entry is not readable or inconsistent"
ACCOUNT_TYPE = "a GitHub collaborator is of an account type that grants unknown access"
TEAM = "a GitHub repository team entry is not readable or inconsistent"
ACCESS = "a GitHub read access answer is unknown or inconsistent"
USER_TEAMS = "a GitHub repository owned by a user account lists teams"
TREE = "the GitHub team tree is missing, not readable or inconsistent"
OTHER_ORG = "the GitHub team tree belongs to another organisation"
TOO_MANY = "the GitHub repository has too many readers"
READ_AT = "the GitHub permission read time is not valid"
UNREADABLE = "a GitHub record the permissions need could not be read"
OUT_OF_SCOPE = "the GitHub repository is outside the configured organisations"
ITEM_ID = "the GitHub item id is not one this connector serves"
THREAD = "the GitHub issue or pull request could not be bound to its repository"
FILES = "the GitHub repository's files are not listed"
MIRROR = "the GitHub mirror cannot tell whether the file is at the head"
CHANGED = "the GitHub repository's access facts are not those its listing gave"
NO_REVISION = "the GitHub item was listed without the revision it was read at"

MESSAGES: tuple[str, ...] = (
    HOST,
    ID,
    FLAG,
    REPOSITORY,
    OTHER_REPOSITORY,
    VISIBILITY,
    OWNER,
    LISTING,
    LISTING_SIZE,
    COLLABORATOR,
    ACCOUNT_TYPE,
    TEAM,
    ACCESS,
    USER_TEAMS,
    TREE,
    OTHER_ORG,
    TOO_MANY,
    READ_AT,
    UNREADABLE,
    OUT_OF_SCOPE,
    ITEM_ID,
    THREAD,
    FILES,
    MIRROR,
    CHANGED,
    NO_REVISION,
)


def unknown(message: str) -> PermissionUnknown:
    """The error to raise for ``message``, one of :data:`MESSAGES`."""
    return PermissionUnknown(message)
