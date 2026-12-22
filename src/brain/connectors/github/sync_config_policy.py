"""The GitHub source settings (``docs/work/M05-3.md`` decision 2). Pure: no I/O, no secret read.

The configuration is exactly a ``dict`` or ``MappingProxyType`` with these keys and no other:

- ``api_url`` (M05-2's rule, ``api_config_policy``);
- the credential: ``token_ref``, or ``app_id``, ``installation_id`` and ``private_key_ref`` (exactly
  one mode, ``app_config_policy``; the secrets are read by the client's provider only);
- ``anonymous_public``: required, exactly ``bool``;
- ``organisations``: exactly a ``list`` or ``tuple`` of 1 to 100 objects (``dict`` or
  ``MappingProxyType``), each with exactly ``login`` (exactly ``str`` matching
  ``[A-Za-z0-9][A-Za-z0-9-]{0,38}``) and ``id`` (exactly ``int``, 1 to 2^63 - 1). No two entries
  share an id or a login, compared exactly (never case-folded).

The web host is derived, never configured: ``github.com`` for exactly ``https://api.github.com``,
otherwise the API host, which must be a canonical host name (M05-1's rule) whose last label starts
with a letter, so an IPv4 literal is refused. The web origin is ``https://github.com`` or the API
origin (its port kept). Anything else is :class:`ConfigInvalid` with fixed text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType

from brain.connectors.github.api_config_policy import ApiBase, api_base
from brain.connectors.github.app_config_policy import auth_mode
from brain.connectors.github.principal_ids_policy import valid_host, valid_id
from brain.connectors.github.rest_errors import ConfigInvalid

GITHUB_API = "https://api.github.com"
GITHUB_HOST = "github.com"
GITHUB_WEB = "https://github.com"
MAX_ORGANISATIONS = 100
KEYS = frozenset(
    {
        "api_url",
        "token_ref",
        "app_id",
        "installation_id",
        "private_key_ref",
        "anonymous_public",
        "organisations",
    }
)
ENTRY_KEYS = frozenset({"login", "id"})
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_LAST_LABEL_START = re.compile(r"[a-z]")


@dataclass(frozen=True, repr=False)
class Organisation:
    """One configured organisation: its login (used only after its id is checked) and its id."""

    login: str
    id: int

    def __repr__(self) -> str:
        return "<Organisation>"


@dataclass(frozen=True, repr=False)
class SyncSettings:
    """The checked settings of one source. ``repr`` shows no configured value."""

    api: ApiBase
    host: str
    web_origin: str
    anonymous_public: bool
    organisations: tuple[Organisation, ...]

    def __repr__(self) -> str:
        return "<SyncSettings>"

    def organisation(self, org_id: object) -> Organisation | None:
        """The configured organisation of ``org_id`` (compared as an exact ``int``), or None."""
        if not valid_id(org_id):
            return None
        for organisation in self.organisations:
            if organisation.id == org_id:
                return organisation
        return None


def _is_mapping(value: object) -> bool:
    return type(value) is dict or type(value) is MappingProxyType


def login_ok(value: object) -> bool:
    """``value`` is exactly a ``str`` of the configured-login form."""
    return type(value) is str and LOGIN.fullmatch(value) is not None


def _organisation(value: object) -> Organisation:
    if not _is_mapping(value):
        raise ConfigInvalid("organisations")
    assert isinstance(value, dict | MappingProxyType)  # for the type checker: exact already
    if not all(type(key) is str for key in value) or set(value) != ENTRY_KEYS:
        raise ConfigInvalid("organisations")
    login, org_id = value["login"], value["id"]
    if not login_ok(login) or not valid_id(org_id):
        raise ConfigInvalid("organisations")
    assert type(login) is str  # for the type checker: checked above
    assert type(org_id) is int
    return Organisation(login, org_id)


def _organisations(value: object) -> tuple[Organisation, ...]:
    if type(value) is not list and type(value) is not tuple:
        raise ConfigInvalid("organisations")
    assert isinstance(value, list | tuple)  # for the type checker: exact already
    if not 1 <= len(value) <= MAX_ORGANISATIONS:
        raise ConfigInvalid("organisations")
    found = tuple(_organisation(entry) for entry in value)
    if len({entry.id for entry in found}) != len(found):
        raise ConfigInvalid("organisations")
    if len({entry.login for entry in found}) != len(found):
        raise ConfigInvalid("organisations")
    return found


def _web(api: ApiBase) -> tuple[str, str]:
    """The web host and web origin of ``api`` (module docstring)."""
    if api.base == GITHUB_API:
        return GITHUB_HOST, GITHUB_WEB
    host = api.origin.removeprefix("https://").split(":", 1)[0]
    if not valid_host(host) or _LAST_LABEL_START.match(host.rsplit(".", 1)[-1]) is None:
        raise ConfigInvalid("host")
    return host, api.origin


def parse_settings(config: object) -> SyncSettings:
    """The checked settings of ``config`` (a ``Source.config``), else :class:`ConfigInvalid`."""
    if not _is_mapping(config):
        raise ConfigInvalid("settings")
    assert isinstance(config, dict | MappingProxyType)  # for the type checker: exact already
    if not all(type(key) is str and key in KEYS for key in config):
        raise ConfigInvalid("settings")
    auth_mode(config)
    api = api_base(config.get("api_url"))
    host, web_origin = _web(api)
    if "anonymous_public" not in config or type(config["anonymous_public"]) is not bool:
        raise ConfigInvalid("anonymous_public")
    anonymous_public: bool = config["anonymous_public"]
    if "organisations" not in config:
        raise ConfigInvalid("organisations")
    organisations = _organisations(config["organisations"])
    return SyncSettings(api, host, web_origin, anonymous_public, organisations)
