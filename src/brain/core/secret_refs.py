"""Secret references: how a connector reaches a credential without ever holding the file.

A source's ``config`` holds no secret, only ``*_ref`` keys naming a secret file (for example
``credential_ref: github_token``). The core passes the connector a :class:`SecretReader` on its
``Source``; the reader resolves a name to the value, wrapped in :class:`Secret`. A connector never
opens secret files itself and cannot reach ``brain.config``.

The reader on a ``Source`` is scoped to the secret names that source's config declares under
``*_ref`` keys: another source's secret is out of its reach. The core's file reader reads only a
regular file of at most 64 KiB that resolves inside the secrets directory: a symlink leaving the
directory is refused, one inside it (as Kubernetes mounts secrets, through ``..data``) is read.

No ``repr``, ``str`` or error message here contains a secret value or a secret name: every error
is :class:`SecretUnavailable` with fixed text, raised ``from None``.

The rule for a secret *name* (:func:`is_secret_name`) is also applied to every ``*_ref`` value
at write (``catalog.sources``). That is defence in depth only, not enforcement: a token made of
letters, digits and ``_`` still looks like a name. The rule is ``*_ref`` plus review.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable
from pathlib import Path

from brain.config import Settings
from brain.core.connector_errors import SecretUnavailable

MAX_SECRET_BYTES = 64 * 1024

# A strict subset of the names `brain.config.read_secret` accepts: no path separator, no `..`,
# no NUL, no space, at most 128 ASCII characters. A secret *value* pasted under a `*_ref` key is
# refused when it is not of this form (catalog.sources checks the same rule at write).
_SECRET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_REDACTED = "**********"


def is_secret_name(value: object) -> bool:
    """True when ``value`` is a usable secret file name."""
    return type(value) is str and _SECRET_NAME.fullmatch(value) is not None and ".." not in value


class Secret:
    """A secret value. ``repr`` and ``str`` are redacted; :meth:`reveal` returns the value."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"Secret('{_REDACTED}')"

    def __str__(self) -> str:
        return _REDACTED

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("a Secret cannot be pickled")


class SecretReader:
    """Resolves a secret name to its value through a function the core supplies.

    A scoped reader (:meth:`scoped`) reads only the names it was given. Every failure (a name out
    of scope or invalid, a missing, unreadable or oversized file, an empty value, any error of the
    underlying function) raises :class:`SecretUnavailable` with fixed text.
    """

    __slots__ = ("_allowed", "_read")

    def __init__(self, read: Callable[[str], str], allowed: frozenset[str] | None = None) -> None:
        self._read = read
        self._allowed = allowed

    def scoped(self, names: frozenset[str]) -> SecretReader:
        """A reader for ``names`` only (within this reader's own scope)."""
        allowed = names if self._allowed is None else self._allowed & names
        return SecretReader(self._read, frozenset(allowed))

    def read(self, name: str) -> Secret:
        if not is_secret_name(name):
            raise SecretUnavailable("the secret reference is not a valid secret name")
        if self._allowed is not None and name not in self._allowed:
            raise SecretUnavailable("the secret is not referenced by this source's config")
        try:
            value = self._read(name)
        except Exception:
            # The underlying error may name the file or carry bytes from it: say nothing of it.
            raise SecretUnavailable("the secret is missing or unreadable") from None
        if type(value) is not str or not value:
            raise SecretUnavailable("the secret is empty")
        return Secret(value)

    def __repr__(self) -> str:
        return "<SecretReader>"

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("a SecretReader cannot be pickled")


def no_secrets() -> SecretReader:
    """A reader that holds nothing: every read raises :class:`SecretUnavailable`."""

    def refuse(_name: str) -> str:
        raise SecretUnavailable("no secrets are available")

    return SecretReader(refuse)


def read_secret_file(directory: Path, name: str) -> str:
    """The value of ``directory/name``: a regular file inside ``directory`` (after resolving
    symlinks) of at most :data:`MAX_SECRET_BYTES`, UTF-8, one trailing newline removed.

    Raises ``ValueError`` or ``OSError``; :class:`SecretReader` turns either into fixed text.
    """
    if not is_secret_name(name):
        raise ValueError("invalid secret name")
    root = directory.resolve(strict=True)
    target = (root / name).resolve(strict=True)
    if not target.is_relative_to(root) or target == root:
        raise ValueError("the secret resolves outside the secrets directory")
    if not stat.S_ISREG(os.stat(target, follow_symlinks=False).st_mode):
        raise ValueError("the secret is not a regular file")  # never open a FIFO or a device
    # O_NONBLOCK: should the file be swapped for a FIFO after the check, open does not block.
    descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as file:
        data = file.read(MAX_SECRET_BYTES + 1)  # bounded: never more than the cap is read
    if len(data) > MAX_SECRET_BYTES:
        raise ValueError("the secret is too large")
    return data.decode("utf-8").removesuffix("\n")


def file_secret_reader(settings: Settings | None = None) -> SecretReader:
    """The core's reader: files in ``settings.secrets_dir`` (see :func:`read_secret_file`)."""
    directory = (settings or Settings()).secrets_dir

    def read(name: str) -> str:
        return read_secret_file(directory, name)

    return SecretReader(read)
