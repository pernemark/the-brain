"""The one predicate for connector-supplied text, and its bounds (pure; no I/O).

``text_ok(value, max_bytes)``: exactly a ``str`` (no subclass, which could override comparison or
encoding), no NUL (PostgreSQL text cannot hold it), encodes to UTF-8 (no lone or paired surrogate
code point, which psycopg cannot send), and at most ``max_bytes`` bytes in UTF-8. Every check of
these properties calls it through this module (``text_policy.text_ok``), never a copy: the guard
(``brain.core.connector_rebuild``), the value constructors' path and link rules
(``brain.core.connector_fields``), the coverage reason rule (``brain.core.coverage_policy``), the
catalog's input checks and the contract kit's rule ``text-value``. ``brain.core.connector_api``
re-exports it and the bounds, so a connector checks or cleans its own text with this function.

Bounds are in UTF-8 bytes. Values the catalog indexes or uses as a key (external ids, change keys,
source revisions, collection ids) stay at most :data:`MAX_KEY_BYTES`, which keeps an index entry
under PostgreSQL's B-tree limit of about 2700 bytes with a core prefix (``gone:``) and a UUID.

``replacement_key`` is the key the core writes a refused change under when its own ``change_key``
was refused (``docs/work/M02-15.md`` criterion 4 a). It starts with :data:`REFUSED_PREFIX`, which
the guard refuses in a connector's own key, so the two never collide.
"""

from __future__ import annotations

import hashlib

MAX_KEY_BYTES = 2048
MAX_TITLE_BYTES = 4096
MAX_OWNER_BYTES = 1024
# Four times the existing character limits (``Checkpoint.value``, ``path``, ``canonical_url``,
# a reason): no character takes more than four bytes in UTF-8.
MAX_CHECKPOINT_BYTES = 4 * 4096
MAX_PATH_BYTES = 4 * 4096
MAX_URL_BYTES = 4 * 2048
MAX_REASON_BYTES = 4 * 200
# The core prefixes a connector's key (``gone:``); the catalog accepts that much more.
KEY_PREFIX_ALLOWANCE = 16
MAX_STORED_KEY_BYTES = MAX_KEY_BYTES + KEY_PREFIX_ALLOWANCE
REFUSED_PREFIX = "refused:"


def text_ok(value: object, max_bytes: int) -> bool:
    """Exactly ``str``, no NUL, encodes to UTF-8, and at most ``max_bytes`` bytes in UTF-8."""
    if type(value) is not str or "\x00" in value:
        return False
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return len(encoded) <= max_bytes


def replacement_key(kind: str, key: object, checkpoint: str, position: int) -> str:
    """``refused:`` and a SHA-256 hex digest the core derives for a refused ``change_key``.

    Deterministic: the same entry gives the same key on a replay (D8). The change ``kind`` is part
    of the digest, so a connector that reuses one bad key for a ``changed`` and a later
    ``deleted`` of one item gets two keys, and the deletion is applied. When the key is exactly
    ``str`` the digest is of its bytes (``surrogatepass``: a lone surrogate still encodes); when it
    is not, of the batch's next checkpoint and the entry's position in the batch, so a replay
    that returns the batch in another order can derive a second key for the same entry (a second
    failure record, harmless: the item stays hidden).
    """
    if type(key) is str:
        data = b"key\x00" + kind.encode("utf-8") + b"\x00" + key.encode("utf-8", "surrogatepass")
    else:
        data = (
            b"position\x00"
            + kind.encode("utf-8")
            + b"\x00"
            + str(position).encode("ascii")
            + b"\x00"
            + checkpoint.encode("utf-8", "surrogatepass")
        )
    return REFUSED_PREFIX + hashlib.sha256(data).hexdigest()
