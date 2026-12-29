"""The Confluence Cloud source configuration (M06-15 decision 1; M06-12 decision 1).

The config is exactly a mapping with these keys and no others:

- ``base_url``: ``https://<site>``, no path, user, query or fragment (the connector adds
  ``/wiki``). The links and the instance key come from it;
- ``api_base_url``, optional: where the requests go, if not to ``base_url``; ``https``, a path
  allowed. The operator writes it; it is never taken from an answer;
- ``account``: the account the token belongs to, visible ASCII without ``:``;
- ``token_ref``: the name of the secret;
- ``spaces``: 1 to 1000 objects ``{"key": <key>}``, each key matching ``[A-Za-z0-9]{1,255}``
  (personal-space keys with ``~`` are out), no key twice.

Anything else raises :class:`ConfluenceCloudConfigError` with fixed text, before any request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit

from brain.connectors.confluencecloud.errors import ConfluenceCloudConfigError
from brain.connectors.confluencecloud.instance import instance_key
from brain.core.connector_api import InvalidValue

KEYS = frozenset({"base_url", "account", "token_ref", "spaces"})
OPTIONAL_KEY = "api_base_url"
MAX_SPACES = 1000
SPACE_KEY = re.compile(r"[A-Za-z0-9]{1,255}", re.ASCII)
_PATH = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:@/-]*", re.ASCII)
_ACCOUNT = re.compile(r"[!-9;-~](?:[ -9;-~]{0,253}[!-9;-~])?", re.ASCII)


@dataclass(frozen=True, repr=False)
class CloudConfig:
    """The checked config. ``base_url`` is the site (an origin); ``api_base`` is where the
    requests go and ``api_origin`` the one origin of the credential; ``separate`` says that
    ``api_base_url`` was given, so every call proves that the API answers for the site."""

    base_url: str
    api_base: str
    api_origin: str
    separate: bool
    account: str
    instance: str
    spaces: tuple[str, ...]

    def __repr__(self) -> str:
        return f"<CloudConfig {len(self.spaces)} spaces>"


def _refused() -> ConfluenceCloudConfigError:
    return ConfluenceCloudConfigError("config")


def _mapping(value: object) -> dict[str, object]:
    if type(value) is not dict and type(value) is not MappingProxyType:
        raise _refused()
    assert isinstance(value, dict | MappingProxyType)
    return dict(value)


def _url(value: object) -> tuple[str, str]:
    """(origin, path without its trailing ``/``) of an ``https`` URL the instance rules accept."""
    if type(value) is not str:
        raise _refused()
    try:
        instance_key(value)
    except InvalidValue:
        raise _refused() from None
    parts = urlsplit(value)
    if parts.scheme.lower() != "https":
        raise _refused()
    host = (parts.hostname or "").lower()
    port = parts.port
    path = parts.path.rstrip("/")
    if _PATH.fullmatch(path) is None or any(s in ("", ".", "..") for s in path.split("/")[1:]):
        raise _refused()
    authority = host if port is None or port == 443 else f"{host}:{port}"
    return f"https://{authority}", path


def _spaces(value: object) -> tuple[str, ...]:
    if type(value) is not list and type(value) is not tuple:
        raise _refused()
    assert isinstance(value, list | tuple)
    if not 1 <= len(value) <= MAX_SPACES:
        raise _refused()
    keys: list[str] = []
    for raw in value:
        entry = _mapping(raw)
        if set(entry) != {"key"}:
            raise _refused()
        key = entry["key"]
        if type(key) is not str or SPACE_KEY.fullmatch(key) is None or key in keys:
            raise _refused()
        keys.append(key)
    return tuple(keys)


def parse_config(raw: object) -> CloudConfig:
    """The checked config of a source; raise :class:`ConfluenceCloudConfigError` otherwise."""
    config = _mapping(raw)
    if set(config) - {OPTIONAL_KEY} != KEYS:
        raise _refused()
    for key in ("account", "token_ref"):
        if type(config[key]) is not str or not config[key]:
            raise _refused()
    account = str(config["account"])
    if _ACCOUNT.fullmatch(account) is None:
        raise _refused()
    origin, path = _url(config["base_url"])
    if urlsplit(str(config["base_url"])).path:
        raise _refused()
    api_origin, api_path = origin, path
    separate = OPTIONAL_KEY in config
    if separate:
        api_origin, api_path = _url(config[OPTIONAL_KEY])
    return CloudConfig(
        base_url=origin,
        api_base=api_origin + api_path,
        api_origin=api_origin,
        separate=separate,
        account=account,
        instance=instance_key(origin),
        spaces=_spaces(config["spaces"]),
    )
