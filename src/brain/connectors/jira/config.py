"""The Jira source configuration (M06-6 decision 1).

The config is exactly a mapping with the keys ``base_url``, ``projects`` and one of two ways to
sign in: ``token_ref``, or ``username`` with ``password_ref`` (``docs/work/M06-17.md``). Both, one
of the last two alone and neither are refused.

- ``base_url``: an ``http`` or ``https`` URL with a host, an optional port and an optional context
  path; no user information, query or fragment; :func:`instance_key` must accept it; the context
  path holds only unreserved and sub-delimiter ASCII characters, ``:``, ``@`` and ``/``, and no
  ``.`` or ``..`` segment;
- ``token_ref``: the secret name of a Data Center personal access token (read later with
  ``source.secret("token_ref")``, never here);
- ``username``: 1 to 255 visible ASCII characters or spaces, no ``:``, no space first or last (a
  Basic credential carries no other); ``password_ref``: the secret name of that account's password.
  With a password the ``base_url`` is ``https`` only, whatever the operator's fetch settings allow;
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

TOKEN_KEYS = frozenset({"base_url", "token_ref", "projects"})
PASSWORD_KEYS = frozenset({"base_url", "username", "password_ref", "projects"})
KEYS = TOKEN_KEYS | PASSWORD_KEYS
# Visible ASCII and space without ``:`` (0x3A), no space at either end.
_USERNAME = re.compile(r"[!-9;-~](?:[ -9;-~]{0,253}[!-9;-~])?")
MAX_PROJECTS = 1000
PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]{0,254}", re.ASCII)
_PATH = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:@/-]*", re.ASCII)
_DEFAULT_PORTS = MappingProxyType({"http": 80, "https": 443})


@dataclass(frozen=True, repr=False)
class JiraConfig:
    """The checked config: the base URL in normal form (no trailing ``/``), its origin, the
    instance key, the configured project keys in the configured order, and the user name when the
    source signs in with a password (None: with a token)."""

    base_url: str
    origin: str
    instance: str
    projects: tuple[str, ...]
    username: str | None = None

    def __repr__(self) -> str:
        return f"<JiraConfig {len(self.projects)} projects>"


def _mapping(value: object, setting: str | None = None) -> dict[str, object]:
    if type(value) is not dict and type(value) is not MappingProxyType:
        raise JiraConfigError("config", setting)
    assert isinstance(value, dict | MappingProxyType)
    return dict(value)


def _sequence(value: object, setting: str) -> tuple[object, ...]:
    if type(value) is not list and type(value) is not tuple:
        raise JiraConfigError("config", setting)
    assert isinstance(value, list | tuple)
    return tuple(value)


def _base(value: object) -> tuple[str, str, str]:
    if type(value) is not str:
        raise JiraConfigError("config", "base_url")
    try:
        instance = instance_key(value)
    except InvalidValue:
        raise JiraConfigError("config", "base_url") from None
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    path = parts.path.rstrip("/")
    if _PATH.fullmatch(path) is None or any(s in (".", "..") for s in path.split("/")[1:]):
        raise JiraConfigError("config", "base_url")
    if "//" in path:
        raise JiraConfigError("config", "base_url")
    authority = host if port is None or port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
    origin = f"{scheme}://{authority}"
    return origin + path, origin, instance


def _projects(value: object) -> tuple[str, ...]:
    entries = _sequence(value, "projects")
    if not 1 <= len(entries) <= MAX_PROJECTS:
        raise JiraConfigError("config", "projects")
    keys: list[str] = []
    for raw in entries:
        entry = _mapping(raw, "projects")
        if set(entry) != {"key"}:
            raise JiraConfigError("config", "projects")
        key = entry["key"]
        if type(key) is not str or PROJECT_KEY.fullmatch(key) is None or key in keys:
            raise JiraConfigError("config", "projects")
        keys.append(key)
    return tuple(keys)


def _secret_name(value: object, setting: str) -> None:
    if type(value) is not str or not value:
        raise JiraConfigError("config", setting)


def parse_config(raw: object) -> JiraConfig:
    """The checked config of a Jira source; raise :class:`JiraConfigError` otherwise."""
    config = _mapping(raw)
    username: str | None = None
    if set(config) == TOKEN_KEYS:
        _secret_name(config["token_ref"], "token_ref")
    elif set(config) == PASSWORD_KEYS:
        _secret_name(config["password_ref"], "password_ref")
        given = config["username"]
        if type(given) is not str or _USERNAME.fullmatch(given) is None:
            raise JiraConfigError("config", "username")
        username = given
    else:  # a missing setting is named; an unknown key or a mixed sign-in is not
        missing = (key for key in ("base_url", "projects") if key not in config)
        raise JiraConfigError("config", next(missing, None))
    base_url, origin, instance = _base(config["base_url"])
    if username is not None and not origin.startswith("https://"):
        raise JiraConfigError("config", "base_url")
    return JiraConfig(base_url, origin, instance, _projects(config["projects"]), username)
