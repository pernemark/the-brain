"""A name of a secret that has the shape of a credential (``docs/work/M12-40.md``). Pure, no I/O.

A ``*_ref`` key of a source's settings holds the name of a secret, and most API tokens have the form
of a name. One pasted there would be stored, shown to every operator and kept in every backup, so
whatever writes settings asks :func:`credential_refusal` first.

**A heuristic, on purpose without a list of vendors' prefixes.** :func:`looks_like_credential` knows
four shapes. A short token, a password made of words and a token cut into short parts are still
taken for a name. A real name can be refused (``confluenceProductionToken``): its file is renamed.
Lower-case words joined by ``_`` always pass, up to 64 characters. A UUID anywhere in the name is
one of the shapes (``docs/work/M12-54.md``).

It judges what is written, never what is stored: ``is_secret_name`` stays the rule of the engine.
"""

from __future__ import annotations

import re
from typing import Final
from uuid import UUID

from brain.core.source_secret_names_policy import field_of

MAX_NAME: Final = 64
LONG_PART: Final = 16
LONG_MIXED: Final = 20

SHAPE_TEXT: Final = (
    "the value at `{where}` looks like a credential, not like the name of one, so the settings "
    "were not saved: enter the credential in the credential field and refer to it as "
    "`console:<field>`, or name its file in lower-case words. If the settings held this value "
    "before, treat it as disclosed and rotate the credential at its source"
)
_SEPARATORS: Final = re.compile(r"[_.-]")
_ONE_CASE: Final = re.compile(r"[a-z]*|[A-Z]*")
_CLASSES: Final = (re.compile(r"[a-z]"), re.compile(r"[A-Z]"), re.compile(r"[0-9]"))
# Anywhere in the name, since some tokens are a short prefix and a UUID. With a letter or a digit
# directly beside them the five groups are no UUID (M12-54).
_UUID: Final = re.compile(
    r"(?<![0-9A-Za-z])[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}(?![0-9A-Za-z])"
)


def looks_like_credential(name: str) -> bool:
    """True when the secret name ``name`` has one of the four shapes of a credential."""
    return (
        len(name) > MAX_NAME
        or any(
            len(part) >= LONG_PART and _ONE_CASE.fullmatch(part) is None
            for part in _SEPARATORS.split(name)
        )
        or (len(name) >= LONG_MIXED and all(each.search(name) for each in _CLASSES))
        or _UUID.search(name) is not None
    )


def credential_refusal(name: str, where: str, source_id: UUID | None) -> str | None:
    """The fixed text, which holds the key path only, for a name at ``where`` that looks like a
    credential, or None. Of ``source_id``'s own ``ui.<id>.<field>`` the field alone is judged: the
    id is the platform's. Ask ``onboard_calc.reserved_refusal`` first: it refuses every other name
    of that form."""
    field = field_of(name, source_id)
    judged = name if field is None else field
    return SHAPE_TEXT.format(where=where) if looks_like_credential(judged) else None
