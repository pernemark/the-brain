"""Which credential a GitHub source uses (``docs/work/M05-5.md`` decision 1). Pure: no I/O, no
secret read.

Exactly one mode is configured, decided by the top-level keys present:

- ``token_ref`` and none of the App keys: token mode (M05-2's ``TokenCredentials``);
- all of ``app_id``, ``installation_id`` and ``private_key_ref``, and no ``token_ref``: App mode;
- anything else (neither mode, one or two App keys, any App key beside ``token_ref``):
  ``ConfigInvalid("auth")``.

``app_id`` and ``installation_id`` are each exactly ``int`` (never ``bool``) from 1 to 2^53 - 1,
else ``ConfigInvalid("app_id")`` or ``ConfigInvalid("installation_id")``. ``private_key_ref`` is a
secret name like ``token_ref``: only the core's reader resolves it. It must be exactly a ``str``
(it keys the token cache); any other value is ``ConfigInvalid("auth")`` naming it. There is no
fallback from one mode to the other.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from brain.connectors.github.rest_errors import ConfigInvalid

TOKEN_REF = "token_ref"
APP_ID = "app_id"
INSTALLATION_ID = "installation_id"
PRIVATE_KEY_REF = "private_key_ref"
APP_KEYS = (APP_ID, INSTALLATION_ID, PRIVATE_KEY_REF)
MAX_APP_ID = 2**53 - 1


@dataclass(frozen=True, repr=False)
class AppSettings:
    """The checked App settings of one source. ``repr`` shows no configured value."""

    app_id: int
    installation_id: int
    private_key_ref: str

    def __repr__(self) -> str:
        return "<AppSettings>"


def _id_ok(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAX_APP_ID


def auth_mode(config: Mapping[str, object]) -> AppSettings | None:
    """The App settings of ``config`` in App mode, ``None`` in token mode, else
    :class:`ConfigInvalid` (module docstring). ``config`` is an already checked mapping."""
    present = [key for key in APP_KEYS if key in config]
    has_token = TOKEN_REF in config
    if not present:
        if has_token:
            return None
        raise ConfigInvalid("auth")
    if len(present) != len(APP_KEYS) or has_token:
        raise ConfigInvalid("auth")
    app_id, installation_id = config[APP_ID], config[INSTALLATION_ID]
    if not _id_ok(app_id):
        raise ConfigInvalid("app_id")
    if not _id_ok(installation_id):
        raise ConfigInvalid("installation_id")
    key_ref = config[PRIVATE_KEY_REF]
    if type(key_ref) is not str:
        raise ConfigInvalid("auth", PRIVATE_KEY_REF)
    assert type(app_id) is int  # for the type checker: checked above
    assert type(installation_id) is int
    return AppSettings(app_id, installation_id, key_ref)
