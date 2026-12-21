"""The errors of the GitHub repository inventory (``docs/work/M05-3.md`` decision 11).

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
