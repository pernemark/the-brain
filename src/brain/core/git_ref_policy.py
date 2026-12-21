"""Mirror keys, branch names, object ids and tree paths of the Git mirror store (pure; M05-7).

``docs/work/M05-7.md`` decisions 2, 3 and 8. Every check takes the exact built-in type (a ``str``
or ``bytes`` subclass is refused) and answers a bool; :func:`check_key`, :func:`check_branches`,
:func:`check_sha` and :func:`check_path` raise :class:`InvalidValue` with fixed text instead. A
caller's string never becomes a revision expression: only a full lower-case hex object id passes
:func:`sha_ok`, and branch names follow ``git check-ref-format --branch`` restricted to visible
ASCII.
"""

from __future__ import annotations

import re

from brain.core.connector_errors import InvalidValue

MAX_BRANCHES = 16
MAX_BRANCH_BYTES = 255
MAX_PATH_BYTES = 4096

_KEY = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# Visible ASCII less the characters ``git check-ref-format`` refuses anywhere in a name.
_BRANCH_CHARS = re.compile(r"[!-~]+")
_BRANCH_REFUSED = frozenset(" ~^:?*[\\")


def key_ok(value: object) -> bool:
    """A mirror key: exactly ``str``, ``[a-z0-9][a-z0-9_-]{0,63}``."""
    return type(value) is str and _KEY.fullmatch(value) is not None


def sha_ok(value: object) -> bool:
    """A full object id: exactly ``str`` of 40 or 64 lower-case hex digits."""
    return type(value) is str and _SHA.fullmatch(value) is not None


def branch_ok(value: object) -> bool:
    """A branch name ``git check-ref-format --branch`` accepts, in visible ASCII, at most
    :data:`MAX_BRANCH_BYTES` bytes; never ``HEAD`` or ``@`` and never starting with ``-``."""
    if type(value) is not str or not value or len(value) > MAX_BRANCH_BYTES:
        return False
    if _BRANCH_CHARS.fullmatch(value) is None or any(c in _BRANCH_REFUSED for c in value):
        return False
    if value in ("HEAD", "@") or value.startswith("-") or value.endswith("."):
        return False
    if ".." in value or "@{" in value or "//" in value:
        return False
    if value.startswith("/") or value.endswith("/"):
        return False
    return all(
        part and not part.startswith(".") and not part.endswith(".lock")
        for part in value.split("/")
    )


def path_ok(value: object) -> bool:
    """A tree path to look up literally: exactly ``bytes``, 1 to :data:`MAX_PATH_BYTES` bytes, no
    NUL, and no empty, ``.`` or ``..`` segment (so no leading or trailing ``/``)."""
    if type(value) is not bytes or not value or len(value) > MAX_PATH_BYTES or b"\x00" in value:
        return False
    return all(part not in (b"", b".", b"..") for part in value.split(b"/"))


def check_key(value: object) -> str:
    if not key_ok(value):
        raise InvalidValue("the mirror key is not valid")
    assert isinstance(value, str)  # for the type checker: exact already
    return value


def check_sha(value: object) -> str:
    if not sha_ok(value):
        raise InvalidValue("the object id is not a full lower-case hex id")
    assert isinstance(value, str)  # for the type checker: exact already
    return value


def check_path(value: object) -> bytes:
    if not path_ok(value):
        raise InvalidValue("the tree path is not valid")
    assert isinstance(value, bytes)  # for the type checker: exact already
    return value


def check_branches(value: object) -> tuple[str, ...]:
    """1 to :data:`MAX_BRANCHES` distinct valid branch names, given as a ``list`` or ``tuple``."""
    if type(value) not in (list, tuple):
        raise InvalidValue("branches must be a list or tuple of branch names")
    assert isinstance(value, list | tuple)  # for the type checker: exact already
    names = tuple(value)
    if not all(branch_ok(name) for name in names):
        raise InvalidValue("a branch name is not valid")
    if not 1 <= len(names) <= MAX_BRANCHES or len(set(names)) != len(names):
        raise InvalidValue("branches must hold 1 to 16 distinct names")
    return names


def check_max_bytes(value: object, limit: int) -> int:
    """A read bound: exactly ``int``, from 1 to ``limit``."""
    if type(value) is not int or not 1 <= value <= limit:
        raise InvalidValue("max_bytes must be an int from 1 to the item limit")
    return value
