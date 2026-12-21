"""The catalog's second line for text that may come from a connector (``docs/work/M02-15.md`` 7).

The connector guard checks every connector-supplied string with the one predicate
(``brain.core.text_policy``) before anything is written. The catalog's input checks
(``assets.Change``, ``failures.record_failed``, ``sources.upsert_collection``,
``revisions.RevisionInput``) call the same predicate with the same bounds, so a caller that bypasses
the guard gets a per-item :class:`InvalidInput`, never a database ``DataError`` or a
``UnicodeEncodeError``. The message is fixed text: it never holds the value.
"""

from __future__ import annotations

from brain.core import text_policy
from brain.core.catalog.errors import InvalidInput

# A field: its value, its bound in UTF-8 bytes, and whether None is allowed.
Field = tuple[object, int, bool]


def check(*fields: Field) -> None:
    """:class:`InvalidInput` unless every field passes ``text_policy.text_ok`` (or is an
    optional ``None``)."""
    for value, bound, optional in fields:
        if not (optional and value is None) and not text_policy.text_ok(value, bound):
            raise InvalidInput("a text field is not text the catalog accepts")
