"""The Jira Cloud source configuration (M06-12 decision 1).

The config is exactly a mapping with the keys ``base_url``, ``account``, ``token_ref`` and
``projects``, and optionally ``api_base_url``.

- ``base_url``: ``https://<site>``, with an optional port; no path, user information, query or
  fragment. Links and the instance key come from it alone;
- ``api_base_url``: where the requests go when not to ``base_url`` (a token with scopes goes to
  the vendor's gateway): ``https``, a path allowed, no user information, query or fragment. The
  operator writes it; no answer of the source is ever read for it;
- ``account``: the account the token belongs to, 1 to 255 visible ASCII characters or spaces, no
  ``:``, no space first or last (a Basic credential carries no other);
- ``token_ref``: the secret name of the account's API token (never read here);
- ``projects``: 1 to 1000 objects ``{"key": <key>}``, each key matching ``[A-Z][A-Z0-9_]{0,254}``,
  no key twice.

Anything else raises :class:`JiraCloudConfigError` with fixed text, before any request. The account
is personal data: no ``repr`` holds it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit

from brain.connectors.jiracloud.errors import JiraCloudConfigError
from brain.connectors.jiracloud.instance import instance_key
from brain.core.connector_api import InvalidValue

KEYS = frozenset({"base_url", "account", "token_ref", "projects"})
OPTIONAL = "api_base_url"
# Visible ASCII and space without ``:`` (0x3A), no space at either end.
_ACCOUNT = re.compile(r"[!-9;-~](?:[ -9;-~]{0,253}[!-9;-~])?")
MAX_PROJECTS = 1000
PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]{0,254}", re.ASCII)
_PATH = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:@/-]*", re.ASCII)


@dataclass(frozen=True, repr=False)
class JiraCloudConfig:
    """The checked config. ``site`` is the origin of ``base_url``; ``api`` the URL requests are
    built on (no trailing ``/``) and ``origin`` the one origin the credential goes to; ``gateway``
    whether ``api_base_url`` was given."""

    site: str
    api: str
    origin: str
    gateway: bool
    instance: str
    account: str
    projects: tuple[str, ...]

    def __repr__(self) -> str:
        return f"<JiraCloudConfig {len(self.projects)} projects>"


def _refused(setting: str | None = None) -> JiraCloudConfigError:
    return JiraCloudConfigError("config", setting)


def _mapping(value: object, setting: str | None = None) -> dict[str, object]:
    if type(value) is not dict and type(value) is not MappingProxyType:
        raise _refused(setting)
    assert isinstance(value, dict | MappingProxyType)
    return dict(value)


def _sequence(value: object) -> tuple[object, ...]:
    if type(value) is not list and type(value) is not tuple:
        raise _refused("projects")
    assert isinstance(value, list | tuple)
    return tuple(value)


def https_url(value: object, setting: str = "base_url") -> tuple[str, str, str]:
    """The origin, path (no trailing ``/``) and instance key of an ``https`` URL without user
    information, query or fragment; raise :class:`JiraCloudConfigError` otherwise."""
    if type(value) is not str:
        raise _refused(setting)
    try:
        instance = instance_key(value)  # refuses user info, query, fragment, blanks, odd hosts
    except InvalidValue:
        raise _refused(setting) from None
    parts = urlsplit(value)
    if parts.scheme.lower() != "https":
        raise _refused(setting)
    host = (parts.hostname or "").lower()
    port = parts.port
    authority = host if port is None or port == 443 else f"{host}:{port}"
    return f"https://{authority}", parts.path.rstrip("/"), instance


def _api_path(path: str) -> str:
    if _PATH.fullmatch(path) is None or "//" in path:
        raise _refused(OPTIONAL)
    if any(segment in (".", "..") for segment in path.split("/")):
        raise _refused(OPTIONAL)
    return path


def _projects(value: object) -> tuple[str, ...]:
    entries = _sequence(value)
    if not 1 <= len(entries) <= MAX_PROJECTS:
        raise _refused("projects")
    keys: list[str] = []
    for raw in entries:
        entry = _mapping(raw, "projects")
        if set(entry) != {"key"}:
            raise _refused("projects")
        key = entry["key"]
        if type(key) is not str or PROJECT_KEY.fullmatch(key) is None or key in keys:
            raise _refused("projects")
        keys.append(key)
    return tuple(keys)


def parse_config(raw: object) -> JiraCloudConfig:
    """The checked config of a Jira Cloud source; raise :class:`JiraCloudConfigError` else."""
    config = _mapping(raw)
    if set(config) - {OPTIONAL} != KEYS:  # a missing setting is named, an unknown key not
        required = ("base_url", "account", "token_ref", "projects")
        raise _refused(next((key for key in required if key not in config), None))
    token = config["token_ref"]
    if type(token) is not str or not token:
        raise _refused("token_ref")
    account = config["account"]
    if type(account) is not str or _ACCOUNT.fullmatch(account) is None:
        raise _refused("account")
    site, _, instance = https_url(config["base_url"])
    base = config["base_url"]
    assert type(base) is str
    if urlsplit(base).path:  # "no path": a lone "/" is one too
        raise _refused("base_url")
    api, origin = site, site
    if OPTIONAL in config:
        origin, api_path, _ = https_url(config[OPTIONAL], OPTIONAL)
        api = origin + _api_path(api_path)
    return JiraCloudConfig(
        site, api, origin, OPTIONAL in config, instance, account, _projects(config["projects"])
    )
