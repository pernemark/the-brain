"""Which keys the ``config`` of a source may hold (spec D1). Pure, no I/O.

``config`` holds no secrets: a credential is a ``credential_ref`` naming a secret file. The checks
below are defence in depth, a heuristic denylist, not enforcement; the rule is ``*_ref`` plus
review. At any depth, a key is refused when:

- it is not ASCII ``[A-Za-z0-9_.-]+`` (so Unicode look-alikes such as a Cyrillic letter or
  fullwidth letters cannot slip past the words below);
- it does not end in ``_ref`` and either contains one of the M02-1 substrings (``password``,
  ``secret``, ``token``, ...), or, split into words on ``_``, ``-``, ``.`` and case changes, has a
  word in :data:`SECRET_WORDS` or the adjacent words ``api key``, ``private key`` or ``access key``
  (``author`` stays allowed, ``authToken`` and ``Authorization`` do not);
- it ends in ``_ref`` and its value is not a secret name (``brain.core.secret_refs``), so a secret
  value pasted under a ``*_ref`` key is refused (defence in depth only: a token of letters, digits
  and ``_`` still looks like a name);
- it ends in ``_REF`` or any other case of ``_ref``: only lower-case ``_ref`` names a secret.

Messages are fixed text: they never carry a key's value.
"""

from __future__ import annotations

import re
from itertools import pairwise

from brain.core.catalog.errors import InvalidInput
from brain.core.secret_names_policy import is_secret_name

_SECRET_KEY = re.compile(r"password|passwd|secret|token|api[_-]?key|private[_-]?key|credential")
_KEY_CHARS = re.compile(r"[A-Za-z0-9_.-]+")
_WORD_BREAKS = (re.compile(r"([a-z0-9])([A-Z])"), re.compile(r"([A-Z]+)([A-Z][a-z])"))
SECRET_WORDS = frozenset(
    {
        "password",
        "passwd",
        "passphrase",
        "pwd",
        "secret",
        "token",
        "bearer",
        "auth",
        "authorization",
        "credential",
        "credentials",
        "apikey",
    }
)
SECRET_PAIRS = frozenset({("api", "key"), ("private", "key"), ("access", "key")})
REF_SUFFIX = "_ref"


def _words(key: str) -> list[str]:
    for pattern in _WORD_BREAKS:
        key = pattern.sub(r"\1_\2", key)
    return [word for word in re.split(r"[_.-]+", key.lower()) if word]


def _looks_secret(key: str) -> bool:
    if _SECRET_KEY.search(key.lower()):
        return True
    words = _words(key)
    return any(word in SECRET_WORDS for word in words) or any(
        pair in SECRET_PAIRS for pair in pairwise(words)
    )


def check_config_key(key: object, value: object) -> None:
    """:class:`InvalidInput` for a key, with its value, that no source's ``config`` may hold."""
    if type(key) is not str:
        raise InvalidInput("config keys must be strings")
    if _KEY_CHARS.fullmatch(key) is None:
        raise InvalidInput("config keys must be ASCII letters, digits, '_', '.' or '-'")
    if key.lower().endswith(REF_SUFFIX) and not key.endswith(REF_SUFFIX):
        # `Source.secret` reads only a lower-case `_ref` suffix: refuse other cases at write.
        raise InvalidInput("a *_ref config key must end in lower-case _ref")
    if key.endswith(REF_SUFFIX):
        if not is_secret_name(value):
            raise InvalidInput("a *_ref config key must hold a secret name, not a secret")
    elif _looks_secret(key):
        raise InvalidInput("config must not hold secrets: use a credential_ref")


def check_config(value: object) -> None:
    """:func:`check_config_key` for every key of ``value``, at any depth."""
    if isinstance(value, dict):
        for key, inner in value.items():
            check_config_key(key, inner)
            check_config(inner)
    elif isinstance(value, list):
        for inner in value:
            check_config(inner)
