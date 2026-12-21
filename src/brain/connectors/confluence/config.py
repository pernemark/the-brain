"""The Confluence source configuration (M06-2 decision 1).

The config is exactly a mapping with the keys ``base_url``, ``token_ref`` and ``spaces``:

- ``base_url``: an ``http`` or ``https`` URL with a host, an optional port and an optional context
  path; no user information, query or fragment; :func:`instance_key` must accept it; the context
  path holds only unreserved and sub-delimiter ASCII characters, ``:``, ``@`` and ``/``, and no
  empty, ``.`` or ``..`` segment;
- ``token_ref``: the secret name of a Data Center personal access token (read later with
  ``source.secret("token_ref")``, never here);
- ``spaces``: 1 to 1000 objects ``{"key": <key>}``, each key matching ``[A-Za-z0-9]{1,255}``
  (personal-space keys with ``~`` are out), no key twice.

Anything else raises :class:`ConfluenceConfigError` with fixed text, before any request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit

from brain.connectors.confluence.errors import ConfluenceConfigError
from brain.connectors.confluence.instance import instance_key
from brain.core.connector_api import InvalidValue

KEYS = frozenset({"base_url", "token_ref", "spaces"})
MAX_SPACES = 1000
SPACE_KEY = re.compile(r"[A-Za-z0-9]{1,255}", re.ASCII)
_PATH = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:@/-]*", re.ASCII)
_DEFAULT_PORTS = MappingProxyType({"http": 80, "https": 443})


@dataclass(frozen=True, repr=False)
class ConfluenceConfig:
    """The checked config: the base URL in normal form (no trailing ``/``), its origin, its
    context path (``""`` or ``/<path>``), the instance key and the configured space keys."""

    base_url: str
    origin: str
    context: str
    instance: str
    spaces: tuple[str, ...]

    def __repr__(self) -> str:
        return f"<ConfluenceConfig {len(self.spaces)} spaces>"


def _mapping(value: object) -> dict[str, object]:
    if type(value) is not dict and type(value) is not MappingProxyType:
        raise ConfluenceConfigError("config")
    assert isinstance(value, dict | MappingProxyType)
    return dict(value)


def _sequence(value: object) -> tuple[object, ...]:
    if type(value) is not list and type(value) is not tuple:
        raise ConfluenceConfigError("config")
    assert isinstance(value, list | tuple)
    return tuple(value)


def _base(value: object) -> tuple[str, str, str, str]:
    if type(value) is not str:
        raise ConfluenceConfigError("config")
    try:
        instance = instance_key(value)
    except InvalidValue:
        raise ConfluenceConfigError("config") from None
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    path = parts.path.rstrip("/")
    if _PATH.fullmatch(path) is None or any(s in ("", ".", "..") for s in path.split("/")[1:]):
        raise ConfluenceConfigError("config")
    authority = host if port is None or port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
    origin = f"{scheme}://{authority}"
    return origin + path, origin, path, instance


def _spaces(value: object) -> tuple[str, ...]:
    entries = _sequence(value)
    if not 1 <= len(entries) <= MAX_SPACES:
        raise ConfluenceConfigError("config")
    keys: list[str] = []
    for raw in entries:
        entry = _mapping(raw)
        if set(entry) != {"key"}:
            raise ConfluenceConfigError("config")
        key = entry["key"]
        if type(key) is not str or SPACE_KEY.fullmatch(key) is None or key in keys:
            raise ConfluenceConfigError("config")
        keys.append(key)
    return tuple(keys)


def parse_config(raw: object) -> ConfluenceConfig:
    """The checked config of a Confluence source; raise :class:`ConfluenceConfigError`
    otherwise."""
    config = _mapping(raw)
    if set(config) != KEYS:
        raise ConfluenceConfigError("config")
    token_ref = config["token_ref"]
    if type(token_ref) is not str or not token_ref:
        raise ConfluenceConfigError("config")
    base_url, origin, context, instance = _base(config["base_url"])
    return ConfluenceConfig(base_url, origin, context, instance, _spaces(config["spaces"]))
