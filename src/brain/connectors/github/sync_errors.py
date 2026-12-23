"""The errors of the GitHub repository inventory (``docs/work/M05-3.md`` decision 11) and of its
Git mirrors (``docs/work/M05-4.md`` decision 12).

Each is a ``ConnectorError`` with fixed text and no arguments ("Connector items" rule 7): no
message, ``args`` or ``repr`` holds a login, a name, a description, a URL, an id, a header value,
a body byte or a token. They are raised outside any ``except`` block, so neither ``__cause__`` nor
``__context__`` is ever set. A raising inventory gives no ``Discovery`` and no ``ChangeBatch``, so
reconcile deletes nothing and the sync checkpoint does not move (spec D5).
"""

from __future__ import annotations

from brain.core.connector_api import ConnectorError

LISTING_INCOMPLETE = "a GitHub repository listing could not be read to its end"
LISTING_UNAVAILABLE = "a configured GitHub organisation or its repository listing is not readable"
LISTING_INVALID = "a GitHub repository listing holds an entry that cannot be identified"
SCOPE_MISMATCH = "a GitHub record does not belong to the configured organisation"


class _Fixed(ConnectorError):
    """A ``ConnectorError`` whose only text is the class's ``text``."""

    text = ""

    def __init__(self) -> None:
        super().__init__(self.text)

    def __reduce__(self) -> str | tuple[object, ...]:
        return (type(self), ())


class ListingIncomplete(_Fixed):
    """A listing came back with ``complete`` not exactly ``True``, or above the source bound: it is
    never read as the last page or as a complete inventory."""

    text = LISTING_INCOMPLETE


class ListingUnavailable(_Fixed):
    """A configured organisation, or its repository listing, answered gone or denied: it is never
    an organisation without repositories."""

    text = LISTING_UNAVAILABLE


class ListingInvalid(_Fixed):
    """A listing entry has no valid numeric id or owner, so it can be neither listed nor skipped."""

    text = LISTING_INVALID


class ScopeMismatch(_Fixed):
    """A login answers another organisation id, or an entry names another owner."""

    text = SCOPE_MISMATCH


REPOSITORY_GONE = "the record of a listed GitHub repository is gone"
REPOSITORY_DENIED = "the record of a listed GitHub repository is denied"
MIRROR_MOVED = "a GitHub repository no longer answers to the name its mirror was fetched from"
MIRROR_NOT_READY = "the Git mirror of a GitHub repository is not there yet"
REVISION_MISMATCH = "a GitHub item is not at the revision its listing gave"


class RepositoryGone(_Fixed):
    """A repository of the inventory whose own record, ``GET /repositories/{id}``, answered 404 or
    410 in this call (``docs/work/M05-19.md`` decision 1). ``changes`` passes over the repository
    and ``discover`` leaves its items out, so it never leaves the connector."""

    text = REPOSITORY_GONE


class RepositoryDenied(_Fixed):
    """A repository of the inventory whose own record answered 403 twice in this call while its
    organisation answered (``docs/work/M05-23.md`` decision 1). ``changes`` passes over it and
    ``discover`` lists what the catalog holds of it, so it never leaves the connector."""

    text = REPOSITORY_DENIED


class MirrorMoved(_Fixed):
    """The post-sync read of a repository answered another id, owner or name than the URL was
    built from (``docs/work/M05-4.md`` decision 6): the mirror is removed and the call fails."""

    text = MIRROR_MOVED


class MirrorNotReady(_Fixed):
    """``fetch`` found no mirror for the repository: the item is failed and retried, never gone."""

    text = MIRROR_NOT_READY


class RevisionMismatch(_Fixed):
    """A file's content is not the blob of the item's revision (or the revision is not a ``git:``
    object id), or a repository's record does not have the access facts its revision states: the
    item is failed, never gone, and the next listing brings the current revision
    (``docs/work/M05-4.md`` decision 10, ``docs/work/M05-18.md`` decision 3)."""

    text = REVISION_MISMATCH
