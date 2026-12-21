"""The Jira source configuration (M06-6 decision 1).

The config is exactly a mapping with the keys ``base_url``, ``token_ref`` and ``projects``:

- ``base_url``: an ``http`` or ``https`` URL with a host, an optional port and an optional context
  path; no user information, query or fragment; :func:`instance_key` must accept it; the context
  path holds only unreserved and sub-delimiter ASCII characters, ``:``, ``@`` and ``/``, and no
  ``.`` or ``..`` segment;
- ``token_ref``: the secret name of a Data Center personal access token (read later with
  ``source.secret("token_ref")``, never here);
- ``projects``: 1 to 1000 objects ``{"key": <key>}``, each key matching ``[A-Z][A-Z0-9_]{0,254}``,
  no key twice.

Anything else raises :class:`JiraConfigError` with fixed text, before any request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit

from brain.connectors.jira.errors import JiraConfigError
from brain.connectors.jira.instance import instance_key
from brain.core.connector_api import InvalidValue

KEYS = frozenset({"base_url", "token_ref", "projects"})
MAX_PROJECTS = 1000
PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]{0,254}", re.ASCII)
_PATH = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:@/-]*", re.ASCII)
_DEFAULT_PORTS = MappingProxyType({"http": 80, "https": 443})


@dataclass(frozen=True, repr=False)
class JiraConfig:
    """The checked config: the base URL in normal form (no trailing ``/``), its origin, the
    instance key and the configured project keys in the configured order."""

    base_url: str
    origin: str
    instance: str
    projects: tuple[str, ...]

    def __repr__(self) -> str:
        return f"<JiraConfig {len(self.projects)} projects>"


def _mapping(value: object) -> dict[str, object]:
    if type(value) is not dict and type(value) is not MappingProxyType:
        raise JiraConfigError("config")
    assert isinstance(value, dict | MappingProxyType)
    return dict(value)


def _sequence(value: object) -> tuple[object, ...]:
    if type(value) is not list and type(value) is not tuple:
        raise JiraConfigError("config")
    assert isinstance(value, list | tuple)
    return tuple(value)


def _base(value: object) -> tuple[str, str, str]:
    if type(value) is not str:
        raise JiraConfigError("config")
    try:
        instance = instance_key(value)
    except InvalidValue:
        raise JiraConfigError("config") from None
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    path = parts.path.rstrip("/")
    if _PATH.fullmatch(path) is None or any(s in (".", "..") for s in path.split("/")[1:]):
        raise JiraConfigError("config")
    if "//" in path:
        raise JiraConfigError("config")
    authority = host if port is None or port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
    origin = f"{scheme}://{authority}"
    return origin + path, origin, instance


def _projects(value: object) -> tuple[str, ...]:
    entries = _sequence(value)
    if not 1 <= len(entries) <= MAX_PROJECTS:
        raise JiraConfigError("config")
    keys: list[str] = []
    for raw in entries:
        entry = _mapping(raw)
        if set(entry) != {"key"}:
            raise JiraConfigError("config")
        key = entry["key"]
        if type(key) is not str or PROJECT_KEY.fullmatch(key) is None or key in keys:
            raise JiraConfigError("config")
        keys.append(key)
    return tuple(keys)


def parse_config(raw: object) -> JiraConfig:
    """The checked config of a Jira source; raise :class:`JiraConfigError` otherwise."""
    config = _mapping(raw)
    if set(config) != KEYS:
        raise JiraConfigError("config")
    token_ref = config["token_ref"]
    if type(token_ref) is not str or not token_ref:
        raise JiraConfigError("config")
    base_url, origin, instance = _base(config["base_url"])
    return JiraConfig(base_url, origin, instance, _projects(config["projects"]))
