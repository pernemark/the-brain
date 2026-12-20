"""Secret references: how a connector reaches a credential without ever holding the file.

A source's ``config`` holds no secret, only ``*_ref`` keys naming a secret file (for example
``credential_ref: github_token``). The core passes the connector a :class:`SecretReader` on its
``Source``; the reader resolves a name to the value, wrapped in :class:`Secret`. A connector never
opens secret files itself and cannot reach ``brain.config``.

No ``repr``, ``str`` or error message here contains a secret value or a secret name: every error
is :class:`SecretUnavailable` with fixed text, raised ``from None``.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from brain.config import Settings, read_secret
from brain.core.connector_errors import SecretUnavailable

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

    Every failure (an invalid name, a missing or unreadable file, an empty value, any error of the
    underlying function) raises :class:`SecretUnavailable` with fixed text.
    """

    __slots__ = ("_read",)

    def __init__(self, read: Callable[[str], str]) -> None:
        self._read = read

    def read(self, name: str) -> Secret:
        if not is_secret_name(name):
            raise SecretUnavailable("the secret reference is not a valid secret name")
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


def file_secret_reader(settings: Settings | None = None) -> SecretReader:
    """The core's reader: files in ``settings.secrets_dir`` via ``brain.config.read_secret``."""
    resolved = settings or Settings()

    def read(name: str) -> str:
        return read_secret(name, resolved).get_secret_value()

    return SecretReader(read)
