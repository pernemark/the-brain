"""SQL names and keys, pure (M09-6, spec D10, D11).

PostgreSQL folds unquoted identifiers to lower case and keeps quoted ones. A name must then
match a strict charset, so a target key never holds a separator, a space or a control character;
a name that does not (non-ASCII, a dot, over 63 characters) is refused whole, never truncated or
escaped. Nothing here reads a file or runs SQL.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from brain.core.text_policy import text_ok
from brain.references.reference import CONTROL_CHARS, MAX_QUALIFIER_BYTES

DEFAULT_SCHEMA = "public"
MAX_TYPE_CHARS = 255
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,62}")


def fold_identifier(name: object, *, quoted: bool) -> str | None:
    """The PostgreSQL name of an identifier, or ``None`` when it fails the charset."""
    if type(name) is not str or _IDENTIFIER.fullmatch(name) is None:
        return None
    return name if quoted else name.lower()


def table_key(schema: str, table: str) -> str:
    return f"sql:{schema}.{table}"


def column_key(owner: str, column: str) -> str:
    """The key of ``column`` of the table whose key is ``owner``."""
    return f"{owner}.{column}"


def type_qualifier(rendered: object) -> str | None:
    """A rendered column type as a qualifier: 1 to 255 characters, one line, no control
    character; otherwise ``None``."""
    if type(rendered) is not str or not 1 <= len(rendered) <= MAX_TYPE_CHARS:
        return None
    if CONTROL_CHARS.search(rendered) is not None or rendered.strip() == "":
        return None
    return rendered if text_ok(rendered, MAX_QUALIFIER_BYTES) else None


def sets_search_path(words: Sequence[str]) -> bool:
    """Whether a statement whose first words (lower case) are ``words`` is
    ``SET [SESSION | LOCAL] search_path`` (or ``SET SCHEMA``): the schema of an unqualified name
    is then not known."""
    if len(words) < 2 or words[0] != "set":
        return False
    index = 2 if words[1] in ("session", "local") else 1
    return len(words) > index and words[index] in ("search_path", "schema")
