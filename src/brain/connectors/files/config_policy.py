"""The file-share source configuration (pure; ``docs/work/M04-6.md`` criterion 2, decision 12).

Read from ``source.config`` on every call, never cached. Keys (ASCII):

- ``backend``: required, exactly ``"local"`` or ``"smb"`` (``docs/work/M04-20.md`` decision 7:
  the SMB keys are ``smb_config_policy``'s; ``root`` is refused for ``smb`` and every SMB key for
  ``local``);
- ``root``: required for the local backend, refused for ``smb``: an absolute path in canonical
  form, not ``/``, without a trailing ``/``, an empty, ``.`` or ``..`` segment or a NUL, and
  neither equal to, inside nor containing a system directory (:data:`FORBIDDEN`). That no
  symbolic link lies on the way to it is checked by the local backend when it opens the share
  (``os.path.realpath`` is I/O);
- ``base_url``: required, :func:`brain.connectors.files.links_policy.base_url_ok`;
- ``name``: optional collection name, non-blank, passing ``text_ok`` at ``MAX_TITLE_BYTES``;
- ``page_size``: optional, exactly ``int`` from 1 to 1000 (default 100);
- ``principal_host``: optional (``docs/work/M04-7.md`` decision 2), the host or identity domain
  whose numeric user and group ids the share's owners and ACLs use, declared by the operator and
  never derived: exactly ``str``, a lower-case ASCII DNS name of 1 to 200 characters, labels of
  ``[a-z0-9-]`` of 1 to 63 characters not starting or ending with ``-``, joined by single ``.``.
  Without it ``permissions`` reports no evidence.

Anything else (an unknown key, a missing required key, a value of the wrong exact type or one that
fails its rule) raises :class:`~brain.connectors.files.errors.ConfigError`, whose fixed text names
no value; its ``setting`` names the key of this table that is wrong or missing, where one is.

The root must also lie under the operator's local roots (``source.local_roots``,
``BRAIN_LOCAL_ROOTS``, M04-16): ``backend.open_backend`` checks it with exactly the string parsed
here before any I/O on it, and the local backend refuses a mount point below the covering allowed
root (``docs/work/M04-10.md`` decisions 2 and 3).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from brain.connectors.files import links_policy, smb_config_policy
from brain.connectors.files.errors import ConfigError
from brain.core import connector_api

BACKENDS = ("local", "smb")
SHARED_KEYS = frozenset({"backend", "base_url", "name", "page_size", "principal_host"})
KEYS = {"local": SHARED_KEYS | {"root"}, "smb": SHARED_KEYS | smb_config_policy.KEYS}
REQUIRED = {
    "local": frozenset({"backend", "root", "base_url"}),
    "smb": frozenset({"backend", "base_url"}),
}
FORBIDDEN = ("/proc", "/sys", "/dev", "/run", "/var/run", "/etc", "/boot")
DEFAULT_NAME = "share"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
MAX_ROOT_BYTES = 4096
MAX_HOST_CHARS = 200
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*", re.ASCII)


@dataclass(frozen=True)
class ShareConfig:
    backend: str
    root: str
    base_url: str
    name: str
    page_size: int
    principal_host: str | None = None
    smb: smb_config_policy.SmbConfig | None = None


def host_ok(value: object) -> bool:
    """True for a lower-case ASCII DNS name of 1 to 200 characters (decision 2)."""
    return (
        type(value) is str
        and 1 <= len(value) <= MAX_HOST_CHARS
        and _HOST.fullmatch(value) is not None
    )


def root_ok(root: object) -> bool:
    """True for an absolute path in canonical form outside every system directory."""
    if not connector_api.text_ok(root, MAX_ROOT_BYTES) or type(root) is not str:
        return False
    if not root.startswith("/") or root == "/" or root.endswith("/"):
        return False
    if any(segment in ("", ".", "..") for segment in root[1:].split("/")):
        return False
    return not any(
        root == forbidden or root.startswith(forbidden + "/") or forbidden.startswith(root + "/")
        for forbidden in FORBIDDEN
    )


def _name(value: object) -> str | None:
    if (
        type(value) is not str
        or not value.strip()
        or not connector_api.text_ok(value, connector_api.MAX_TITLE_BYTES)
    ):
        return None
    return value


def _page_size(value: object) -> int | None:
    if type(value) is not int or not 1 <= value <= MAX_PAGE_SIZE:  # exactly int: never a bool
        return None
    return value


def _root(backend: str, config: Mapping[str, object]) -> str:
    if backend == "smb":
        return ""  # the share's root is the SMB configuration's
    root = config["root"]
    if type(root) is not str or not root_ok(root):
        raise ConfigError("root")
    return root


def _smb(backend: str, config: Mapping[str, object]) -> smb_config_policy.SmbConfig | None:
    if backend != "smb":
        return None
    return smb_config_policy.parse(config, host_ok(config.get("host")))


def _backend(config: Mapping[str, object]) -> str:
    """The backend, once the keys are those it takes and holds those it needs."""
    keys = set(config)
    if not all(type(key) is str and key.isascii() for key in keys):
        raise ConfigError
    backend = config.get("backend")
    if type(backend) is not str or backend not in BACKENDS:
        raise ConfigError("backend")
    for required in ("root", "base_url"):  # a missing setting is named
        if required in REQUIRED[backend] and required not in keys:
            raise ConfigError(required)
    if not keys <= KEYS[backend]:  # unknown, or the other backend's: which is wrong is not known
        raise ConfigError
    return backend


def parse(config: Mapping[str, object]) -> ShareConfig:
    """The validated configuration, or :class:`ConfigError` (fixed text, with the setting)."""
    keys = set(config)
    backend = _backend(config)
    root = _root(backend, config)
    smb = _smb(backend, config)
    base_url = config["base_url"]
    if type(base_url) is not str or not links_policy.base_url_ok(base_url):
        raise ConfigError("base_url")
    name = _name(config["name"]) if "name" in keys else DEFAULT_NAME
    if name is None:
        raise ConfigError("name")
    page_size = _page_size(config["page_size"]) if "page_size" in keys else DEFAULT_PAGE_SIZE
    if page_size is None:
        raise ConfigError("page_size")
    host = config["principal_host"] if "principal_host" in keys else None
    if "principal_host" in keys and not host_ok(host):
        raise ConfigError("principal_host")
    principal_host = host if type(host) is str else None
    return ShareConfig(backend, root, base_url, name, page_size, principal_host, smb)
