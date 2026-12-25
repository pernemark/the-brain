"""Secret references: how a connector reaches a credential without ever holding the file.

A source's ``config`` holds no secret, only ``*_ref`` keys naming a secret file (for example
``credential_ref: github_token``). The core passes the connector a :class:`SecretReader` on its
``Source``; the reader resolves a name to the value, wrapped in :class:`Secret`. A connector never
opens secret files itself and cannot reach ``brain.config``.

The reader on a ``Source`` is scoped to the secret names that source's config declares under
``*_ref`` keys: another source's secret is out of its reach. The core's file reader
(:func:`file_secret_reader`) is built by the engine for one source and reads only the names the
operator bound to that source (``brain.core.secret_binding_policy``: referenced, bound to the
current configuration, and not a platform secret). Its read function itself refuses every other
name before any filesystem call, so reaching the reader's private function gives no more than
``read``. The threat this answers is a configuration author less trusted than the operator, not
hostile code in the worker process; rotating a credential at its source is the operator's real
revocation (a job already running keeps the values it started with). It reads only a regular
file of at most 64 KiB that resolves inside the secrets directory: a symlink leaving the
directory is refused, one inside it (as Kubernetes mounts secrets, through ``..data``) is read,
but not one that leads to a reserved name.

A file on a dead mount can block whoever reads it for ever. So the engine reads the names of that
reader ahead (``secret_ahead.read_ahead``), and the connector's reader answers from memory.

Two directories (``docs/work/M13-2.md``). ``BRAIN_SECRETS_DIR`` holds the files the operator
places. ``BRAIN_SOURCE_SECRETS_DIR`` holds the credentials the operator enters in the console
(``source_secrets`` writes them), under reserved names, ``ui.<source id>.<field>``. The name alone
decides the directory: a reserved name is never read from ``BRAIN_SECRETS_DIR``, by any reader
here, and no other name is ever read from ``BRAIN_SOURCE_SECRETS_DIR``. A reserved name is read
only by a reader built for the source whose id it holds, and only when bound as any other name.
There no symlink is followed at all: a link from one source's name to another's would hand over
the other's credential.

No ``repr``, ``str`` or error message here contains a secret value or a secret name: every error
is :class:`SecretUnavailable` with fixed text, and an error of the read function is dropped, not
chained.

The rule for a secret *name* (:func:`is_secret_name`) is also applied to every ``*_ref`` value
at write (``catalog.sources``). That is defence in depth only, not enforcement: a token made of
letters, digits and ``_`` still looks like a name. The rule is ``*_ref`` plus review.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from brain.config import Settings
from brain.core.connector_errors import SecretUnavailable
from brain.core.secret_binding_policy import PLATFORM_SECRET_NAMES, platform_secret_names
from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_dir import open_source_secrets
from brain.core.source_secret_names_policy import is_foreign, is_reserved

MAX_SECRET_BYTES = 64 * 1024

_REDACTED = "**********"
NOT_REFERENCED = "the secret is not referenced by this source's config"
NOT_BOUND = "the secret is not bound to this source by the operator"
UNREADABLE = "the secret is missing or unreadable"


class SecretNotBound(SecretUnavailable):
    """Raised by the bound read function of :func:`file_secret_reader` (fixed text)."""

    def __init__(self) -> None:
        super().__init__(NOT_BOUND)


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
    underlying function) raises :class:`SecretUnavailable` with fixed text. ``refusal`` is the text
    for a name out of scope; scoped readers keep it.
    """

    __slots__ = ("_allowed", "_read", "_refusal")

    def __init__(
        self,
        read: Callable[[str], str],
        allowed: frozenset[str] | None = None,
        *,
        refusal: str = NOT_REFERENCED,
    ) -> None:
        self._read = read
        self._allowed = allowed
        self._refusal = refusal

    def scoped(self, names: frozenset[str]) -> SecretReader:
        """A reader for ``names`` only (within this reader's own scope)."""
        allowed = names if self._allowed is None else self._allowed & names
        return SecretReader(self._read, frozenset(allowed), refusal=self._refusal)

    def read(self, name: str) -> Secret:
        if not is_secret_name(name):
            raise SecretUnavailable("the secret reference is not a valid secret name")
        if self._allowed is not None and name not in self._allowed:
            raise SecretUnavailable(self._refusal)
        refusal = None
        try:
            value = self._read(name)
        except SecretNotBound:
            refusal = NOT_BOUND
        except Exception:
            refusal = UNREADABLE
        if refusal is not None:
            # Outside the handler: the underlying error may name the file or carry bytes from it.
            raise SecretUnavailable(refusal)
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

    A reserved name (``ui.``) is refused, also as the file that a link leads to. Raises
    ``ValueError`` or ``OSError``; :class:`SecretReader` turns either into fixed text.
    """
    if not is_secret_name(name) or is_reserved(name):  # `ui.`: never in this directory
        raise ValueError("invalid secret name")
    root = directory.resolve(strict=True)
    target = (root / name).resolve(strict=True)
    if not target.is_relative_to(root) or target == root:
        raise ValueError("the secret resolves outside the secrets directory")
    if is_reserved(target.name):
        raise ValueError("the secret resolves to a reserved name")
    if not stat.S_ISREG(os.stat(target, follow_symlinks=False).st_mode):
        raise ValueError("the secret is not a regular file")  # never open a FIFO or a device
    # O_NONBLOCK: should the file be swapped for a FIFO after the check, open does not block.
    descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    return _content(descriptor)


def _content(descriptor: int) -> str:
    """The value in an open file, which is closed: bounded, UTF-8, one trailing newline removed."""
    with os.fdopen(descriptor, "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError("the secret is not a regular file")
        data = file.read(MAX_SECRET_BYTES + 1)  # bounded: never more than the cap is read
    if len(data) > MAX_SECRET_BYTES:
        raise ValueError("the secret is too large")
    return data.decode("utf-8").removesuffix("\n")


def read_source_secret_file(settings: Settings, source_id: UUID, name: str) -> str:
    """The value of an entered credential of ``source_id``: ``name`` in
    ``settings.source_secrets_dir``, a regular file and no symlink, not even one that stays inside
    the directory. Otherwise as :func:`read_secret_file`; also raises
    ``SourceSecretsUnavailable``."""
    if not is_reserved(name) or is_foreign(name, source_id):
        raise ValueError("not an entered credential of this source")
    with open_source_secrets(settings) as directory:
        if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
            raise ValueError("the secret is not a regular file")  # never open a FIFO or a device
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        return _content(os.open(name, flags, dir_fd=directory))


def file_secret_reader(
    settings: Settings, *, source_id: UUID, bound: frozenset[str]
) -> SecretReader:
    """The core's reader for the source ``source_id``: the names in ``bound`` only (the effective
    names of ``secret_binding_policy``), an entered credential from ``settings.source_secrets_dir``
    (:func:`read_source_secret_file`), any other name from ``settings.secrets_dir``
    (:func:`read_secret_file`). Both arguments are required, so no caller gets an unbound reader,
    or one that does not know its source, by accident.

    The read function refuses, before any filesystem call, every name outside ``bound``, every
    platform secret name and every reserved name that is not a well-formed name of ``source_id``,
    with :class:`SecretNotBound`; the reader refuses them with the same text.
    """
    refused = platform_secret_names(settings.embeddings_credential_ref)
    allowed = frozenset(
        name
        for name in bound
        if is_secret_name(name) and name not in refused and not is_foreign(name, source_id)
    )

    def read(name: str) -> str:
        if type(name) is not str or name not in allowed:
            raise SecretNotBound()
        if is_reserved(name):
            return read_source_secret_file(settings, source_id, name)
        return read_secret_file(settings.secrets_dir, name)

    return SecretReader(read, allowed, refusal=NOT_BOUND)


def settings_secret(settings: Settings, name: str) -> Secret:
    """A secret a platform setting names (``BRAIN_EMBEDDINGS_CREDENTIAL_REF``), never a source's
    config: only that one name is readable, and never a :data:`PLATFORM_SECRET_NAMES` name (those
    are read by ``brain.config.read_secret``) nor a reserved one (``ui.``, always
    a source's). Raises :class:`SecretUnavailable` (fixed text)."""
    directory = settings.secrets_dir

    def read(asked: str) -> str:
        if asked != name or asked in PLATFORM_SECRET_NAMES or is_reserved(asked):
            raise SecretNotBound()
        return read_secret_file(directory, asked)

    return SecretReader(read, frozenset({name}), refusal=NOT_BOUND).read(name)
