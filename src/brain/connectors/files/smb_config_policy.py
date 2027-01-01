"""The SMB keys of a file-share source (pure; ``docs/work/M04-20.md`` decision 7).

With ``backend = "smb"``, besides the shared ``backend``, ``base_url``, ``name``, ``page_size``
and ``principal_host``:

- ``host``: required, exactly ``str``: a lower-case DNS name (``config_policy.host_ok``) or an IP
  literal in the canonical text form ``ipaddress`` gives (IPv6 without brackets). ``Fetcher.pin``
  checks it again and gives the addresses the backend connects to;
- ``port``: optional, exactly ``int`` (never ``bool``) from 1 to 65535, default 445;
- ``share``: required, ``[A-Za-z0-9][A-Za-z0-9._-]{0,79}``; no ``$``, so no administrative or
  hidden share (``C$``, ``ADMIN$``, ``IPC$``) can be named;
- ``share_path``: optional, a ``/``-separated relative path inside the share of 1 to 64 segments,
  each one component (``smb_names_policy.component_ok``), at most 4096 bytes; default the share's
  root;
- ``username_ref``, ``password_ref``: required secret names (non-empty ``str`` of at most
  :data:`MAX_REF_BYTES`; the core checks the name when ``source.secret`` reads it), read on every
  call and never cached;
- ``domain``: optional NTLM domain, ``[A-Za-z0-9][A-Za-z0-9.-]{0,62}``;
- ``share_access``: optional, a ``list`` or ``tuple`` of 1 to 64 SIDs in canonical text form
  (``sd_calc.sid_ok``) without duplicates: the SIDs the share-level permission admits, declared by
  the operator (decision 12). Without it ``permissions`` reports no evidence.

``root`` is refused here; every key of this module is refused for ``local``
(``config_policy``).
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass

from brain.connectors.files import sd_calc, smb_names_policy
from brain.connectors.files.errors import ConfigError
from brain.core import connector_api

KEYS = frozenset(
    {
        "host",
        "port",
        "share",
        "share_path",
        "username_ref",
        "password_ref",
        "domain",
        "share_access",
    }
)
REQUIRED = frozenset({"host", "share", "username_ref", "password_ref"})
DEFAULT_PORT = 445
MAX_SEGMENTS = 64
MAX_SHARE_PATH_BYTES = 4096
MAX_SHARE_ACCESS = 64
MAX_REF_BYTES = 255
_SHARE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", re.ASCII)
_DOMAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}", re.ASCII)


@dataclass(frozen=True)
class SmbConfig:
    host: str
    port: int
    share: str
    share_path: tuple[str, ...]
    username_ref: str
    password_ref: str
    domain: str | None
    share_access: tuple[str, ...] | None


def literal_ok(value: str) -> bool:
    """True for an IP literal in the canonical text form ``ipaddress`` gives."""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return str(address) == value


def host_ok(value: object, dns_ok: bool) -> bool:
    """``dns_ok`` is ``config_policy.host_ok`` of the value (passed in to avoid a cycle)."""
    return type(value) is str and (dns_ok or literal_ok(value))


def port_ok(value: object) -> bool:
    return type(value) is int and 1 <= value <= 65535


def share_ok(value: object) -> bool:
    return type(value) is str and _SHARE.fullmatch(value) is not None


def share_path(value: object) -> tuple[str, ...] | None:
    """The segments of a valid ``share_path``, or ``None``."""
    if type(value) is not str or not connector_api.text_ok(value, MAX_SHARE_PATH_BYTES):
        return None
    segments = tuple(value.split("/"))
    if len(segments) > MAX_SEGMENTS:
        return None
    if not all(smb_names_policy.component_ok(segment) for segment in segments):
        return None
    return segments


def share_access(value: object) -> tuple[str, ...] | None:
    if type(value) is not list and type(value) is not tuple:
        return None
    entries: list[str] = []
    for entry in value if isinstance(value, list | tuple) else ():
        if type(entry) is not str or not sd_calc.sid_ok(entry) or entry in entries:
            return None
        entries.append(entry)
    if not 1 <= len(entries) <= MAX_SHARE_ACCESS:
        return None
    return tuple(entries)


def _text(value: object) -> str | None:
    return value if type(value) is str else None


def _secret_ref(value: object) -> str | None:
    text = _text(value)
    if not text or not connector_api.text_ok(text, MAX_REF_BYTES):
        return None
    return text


def _port(value: object) -> int | None:
    return value if type(value) is int and port_ok(value) else None


def _domain(value: object) -> str | None:
    text = _text(value)
    return text if text is not None and _DOMAIN.fullmatch(text) is not None else None


def parse(config: Mapping[str, object], dns_ok: bool) -> SmbConfig:
    """The SMB part of a configuration whose keys ``config_policy`` already checked, else
    :class:`ConfigError` with the setting that is missing or wrong."""
    for key in ("host", "share", "username_ref", "password_ref"):  # those of ``REQUIRED``
        if key not in config:
            raise ConfigError(key)
    host = _text(config["host"]) if host_ok(config["host"], dns_ok) else None
    if host is None:
        raise ConfigError("host")
    port = _port(config.get("port", DEFAULT_PORT))
    if port is None:
        raise ConfigError("port")
    share = _text(config["share"]) if share_ok(config["share"]) else None
    if share is None:
        raise ConfigError("share")
    path = share_path(config["share_path"]) if "share_path" in config else ()
    if path is None:
        raise ConfigError("share_path")
    username = _secret_ref(config["username_ref"])
    if username is None:
        raise ConfigError("username_ref")
    password = _secret_ref(config["password_ref"])
    if password is None:
        raise ConfigError("password_ref")
    domain = _domain(config["domain"]) if "domain" in config else None
    if "domain" in config and domain is None:
        raise ConfigError("domain")
    access = share_access(config["share_access"]) if "share_access" in config else None
    if "share_access" in config and access is None:
        raise ConfigError("share_access")
    return SmbConfig(host, port, share, path, username, password, domain, access)
