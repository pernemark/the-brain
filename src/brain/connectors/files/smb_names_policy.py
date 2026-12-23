"""SMB names, kinds, times and handle names (pure; ``docs/work/M04-20.md`` decision 6).

- A raw name is one component (:func:`component_ok`): a ``str`` that encodes to UTF-16LE strictly
  in 1 to 255 code units, not ``.`` or ``..``, holding no ``\\``, ``/``, ``:`` (no alternate
  data stream) and no NUL. Names from the server are decoded from UTF-16LE with ``surrogatepass``
  (:func:`decode`), so a lone surrogate reaches M04-6's escape unchanged; the library encodes a
  path strictly, so such a name is listed ``special`` and never opened.
- Kinds (:func:`kind`): a reparse point of any tag is ``symlink``; ``OFFLINE``,
  ``RECALL_ON_OPEN``, ``RECALL_ON_DATA_ACCESS`` or ``DEVICE`` is ``special``; a directory is
  ``directory``; anything else ``file``. A listed name that fails the component rule is ``special``.
- Times (:func:`filetime_ns`): FILETIME to Unix-epoch nanoseconds; before 1970 or from the year
  10000 on is ``None`` (the entry is ``special``).
- Handle names (:func:`name_matches`): the name a handle reports must be the share root's own
  reported name joined with the requested share-relative path. The components of ``share_path``
  (typed by the operator) compare case-insensitively by ordinal upper-casing; every component
  below it (listed by the server in its own case) compares exactly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # backend imports config_policy, which imports this module's users
    from brain.connectors.files.backend import Kind

MAX_UNITS = 255
FORBIDDEN = frozenset("\\/:\x00")
ATTRIBUTE_DIRECTORY = 0x0000_0010
ATTRIBUTE_DEVICE = 0x0000_0040
ATTRIBUTE_REPARSE_POINT = 0x0000_0400
ATTRIBUTE_OFFLINE = 0x0000_1000
ATTRIBUTE_RECALL_ON_OPEN = 0x0004_0000
ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x0040_0000
SPECIAL_ATTRIBUTES = (
    ATTRIBUTE_DEVICE
    | ATTRIBUTE_OFFLINE
    | ATTRIBUTE_RECALL_ON_OPEN
    | ATTRIBUTE_RECALL_ON_DATA_ACCESS
)
# 100-nanosecond intervals from 1601-01-01 to 1970-01-01, and seconds to 10000-01-01.
EPOCH_FILETIME = 116_444_736_000_000_000
YEAR_10000_S = 253_402_300_800
SEPARATOR = "\\"


def component_ok(name: object) -> bool:
    if type(name) is not str or name in ("", ".", "..") or FORBIDDEN & set(name):
        return False
    try:  # strictly: the library encodes a path without ``surrogatepass``, so a name holding a
        # lone surrogate can be listed (as ``special``) but never opened
        units = len(name.encode("utf-16-le")) // 2
    except UnicodeEncodeError:
        return False
    return 1 <= units <= MAX_UNITS


def encode(name: str) -> bytes:
    return name.encode("utf-16-le", "surrogatepass")


def decode(raw: bytes) -> str | None:
    """A name from the server, or ``None`` for an odd byte count."""
    if len(raw) % 2:
        return None
    return raw.decode("utf-16-le", "surrogatepass")


def share_relative(path: tuple[str, ...]) -> str:
    """The share-relative path of components already checked by :func:`component_ok`."""
    return SEPARATOR.join(path)


def filetime_ns(value: int) -> int | None:
    if value < EPOCH_FILETIME:
        return None
    ns = (value - EPOCH_FILETIME) * 100
    return ns if ns < YEAR_10000_S * 1_000_000_000 else None


def kind(attributes: int, name_ok: bool = True) -> Kind:
    if not name_ok:
        return "special"
    if attributes & ATTRIBUTE_REPARSE_POINT:
        return "symlink"
    if attributes & SPECIAL_ATTRIBUTES:
        return "special"
    if attributes & ATTRIBUTE_DIRECTORY:
        return "directory"
    return "file"


def _upper(text: str) -> str:
    """Ordinal upper-casing: one code point for one, never a longer mapping."""
    return "".join(c.upper() if len(c.upper()) == 1 else c for c in text)


def _below_root(reported: str, root_name: str) -> list[str] | None:
    """The components ``reported`` holds under ``root_name``, or ``None`` if it is not under it."""
    if reported == root_name:
        return []
    prefix = root_name if root_name.endswith(SEPARATOR) else root_name + SEPARATOR
    if root_name == "":
        prefix = ""
    if not reported.startswith(prefix) or reported == prefix:
        return None
    return reported[len(prefix) :].split(SEPARATOR)


def name_matches(
    reported: str, root_name: str, share_path: tuple[str, ...], below: tuple[str, ...]
) -> bool:
    """Whether a handle's reported name is the root's reported name joined with the components
    ``share_path + below`` (``share_path`` as far as the open reaches into it, case-insensitive;
    ``below`` exact)."""
    components = _below_root(reported, root_name)
    wanted = (*share_path, *below)
    if components is None or len(components) != len(wanted):
        return False
    folded = len(share_path)
    for index, (got, want) in enumerate(zip(components, wanted, strict=True)):
        same = _upper(got) == _upper(want) if index < folded else got == want
        if not same:
            return False
    return True
