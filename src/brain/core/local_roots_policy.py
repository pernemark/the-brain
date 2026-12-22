"""The operator's local roots: the canonical form and the "equal to or under" test (pure; no I/O).

``docs/work/M04-16.md`` decision 2. A root and a checked path are both canonical: exactly a ``str``
(no subclass, which could override comparison); absolute; not ``/``; no trailing ``/``; no empty,
``.`` or ``..`` segment; no NUL; passing :func:`~brain.core.text_policy.text_ok` at
:data:`~brain.core.text_policy.MAX_PATH_BYTES`.

:func:`allows` is lexical: a canonical path is allowed only if it equals a root or starts with a
root plus ``/``, so ``/srv/share`` allows ``/srv/share/a`` and not ``/srv/shared``. There is no
``realpath``, no Unicode normalisation and no case folding: the comparison is byte-exact on the
string the connector will open. That no symbolic link lies on the way stays the opener's check.
"""

from __future__ import annotations

from collections.abc import Iterable

from brain.core import text_policy

MAX_LOCAL_ROOTS = 64
_SEPARATOR = "/"
_BAD_SEGMENTS = frozenset({"", ".", ".."})


def canonical(path: object) -> bool:
    """True if ``path`` is a canonical absolute path (the rule above)."""
    if type(path) is not str or not text_policy.text_ok(path, text_policy.MAX_PATH_BYTES):
        return False
    if "\x00" in path or not path.startswith(_SEPARATOR) or path == _SEPARATOR:
        return False
    return not any(segment in _BAD_SEGMENTS for segment in path[1:].split(_SEPARATOR))


def allows(roots: Iterable[str], path: object) -> bool:
    """True only if ``path`` is canonical and equals one of ``roots`` or lies under it, segment by
    segment. ``roots`` are canonical already (checked where they are built)."""
    if not canonical(path):
        return False
    assert isinstance(path, str)  # for the type checker: canonical() checked the exact type
    return any(path == root or path.startswith(root + _SEPARATOR) for root in roots)
