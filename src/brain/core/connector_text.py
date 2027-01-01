"""Which text fields of each contract value the one predicate checks, and with which bound (pure).

The table below names every text field a connector supplies and the bound of
:mod:`brain.core.text_policy` it is checked with. The guard (``brain.core.connector_rebuild``)
checks every value it rebuilds with :func:`refused`, and the contract kit's rule ``text-value``
(``brain.testing.connector_contract_values``) checks the connector's own objects with it, so both
apply the same predicate and the same bounds. ``None`` passes only in an optional field; a
required field that is ``None`` or not exactly ``str`` is refused like any other bad text.

Other connector values are covered elsewhere: ``FetchedItem.media_type`` by
:func:`brain.core.media_types.is_media_type` (printable ASCII), ``Change.kind`` and
``DiscoveredItem.status`` by a fixed set, ``content`` is bytes, times by
:func:`brain.core.utc_times.to_utc`, ``complete`` is exactly ``bool``, the content hash is
recomputed, and principals by the principal grammar (``brain.core.principals``).
"""

from __future__ import annotations

from collections.abc import Mapping

from brain.core import text_policy
from brain.core.connector_errors import SeenItem
from brain.core.connector_values import (
    Change,
    Checkpoint,
    DiscoveredCollection,
    DiscoveredItem,
    FetchedItem,
    ItemRef,
)
from brain.core.text_policy import (
    MAX_CHECKPOINT_BYTES,
    MAX_KEY_BYTES,
    MAX_OWNER_BYTES,
    MAX_PATH_BYTES,
    MAX_REASON_BYTES,
    MAX_TITLE_BYTES,
    MAX_URL_BYTES,
    REFUSED_PREFIX,
)

# (field, bound in UTF-8 bytes, optional)
Fields = tuple[tuple[str, int, bool], ...]

TEXT_FIELDS: dict[type, Fields] = {
    ItemRef: (
        ("external_id", MAX_KEY_BYTES, False),
        ("path", MAX_PATH_BYTES, True),
        ("source_revision", MAX_KEY_BYTES, True),
    ),
    Change: (
        ("external_id", MAX_KEY_BYTES, False),
        ("change_key", MAX_KEY_BYTES, False),
        ("path", MAX_PATH_BYTES, True),
        ("source_revision", MAX_KEY_BYTES, True),
        ("title", MAX_TITLE_BYTES, True),
        ("collection_id", MAX_KEY_BYTES, True),
    ),
    Checkpoint: (("value", MAX_CHECKPOINT_BYTES, False),),
    SeenItem: (
        ("external_id", MAX_KEY_BYTES, False),
        ("path", MAX_PATH_BYTES, False),
        ("source_revision", MAX_KEY_BYTES, False),
        ("title", MAX_TITLE_BYTES, False),
        ("canonical_url", MAX_URL_BYTES, False),
    ),
    DiscoveredCollection: (
        ("external_id", MAX_KEY_BYTES, False),
        ("name", MAX_TITLE_BYTES, False),
        ("history", MAX_KEY_BYTES, True),
    ),
    # The item's ref is checked as an ItemRef.
    DiscoveredItem: (
        ("collection_id", MAX_KEY_BYTES, True),
        ("reason", MAX_REASON_BYTES, True),
        ("canonical_url", MAX_URL_BYTES, True),
    ),
    # The item's ref is checked as an ItemRef.
    FetchedItem: (
        ("source_revision", MAX_KEY_BYTES, False),
        ("title", MAX_TITLE_BYTES, False),
        ("path", MAX_PATH_BYTES, False),
        ("canonical_url", MAX_URL_BYTES, False),
        ("owner", MAX_OWNER_BYTES, True),
    ),
}


def refused(fields: Mapping[str, object], cls: type) -> tuple[str, ...]:
    """The names of the text fields of ``cls`` in ``fields`` that the predicate refuses.

    A ``change_key`` that starts with the reserved ``refused:`` prefix is refused too: the core
    writes its own replacement keys under that prefix.
    """
    names: list[str] = []
    for name, bound, optional in TEXT_FIELDS[cls]:
        value = fields[name]
        if optional and value is None:
            continue
        if not text_policy.text_ok(value, bound):
            names.append(name)
    if cls is Change and "change_key" not in names:
        key = fields["change_key"]
        if type(key) is str and key.startswith(REFUSED_PREFIX):  # exactly str: it passed
            names.append("change_key")
    return tuple(names)
